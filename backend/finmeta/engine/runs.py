"""Runs: backup, manifest, and undo (SPEC \u00a710, override O5).

A run writes files into the media tree and records exactly what it did in
``config/runs/<run_id>/manifest.json``. Any existing file that gets
overwritten is first copied to ``config/backups/<run_id>/<relpath>`` (O5).
``undo(run_id)`` restores the originals from those backups and deletes every
file the run created.

This is a library module. Every path is derived from an injectable
``config_dir`` (default: the repo ``config/`` directory), so the executor and
the tests can point it at a temp dir. ``undo`` is idempotent: a second call
restores the same bytes and deletes nothing new.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import shutil
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

from pydantic import BaseModel, Field

# Default config location for the repo checkout. Tests pass their own.
DEFAULT_CONFIG_DIR = Path("config")


class RunFile(BaseModel):
    """One file the run created or overwrote."""

    path: str                                  # absolute local path
    status: str                                # "create" | "overwrite" | "delete"
    backup_relpath: Optional[str] = None       # under backups/<run_id>/
    #: SHA-256 of the bytes THIS run actually wrote to ``path`` (audit B3).
    #: ``None`` in older manifests; ``undo`` then skips the content check.
    content_sha256: Optional[str] = None
    #: Artwork only: the FileWrite kind and the clean base it was
    #: rendered from (plan meta lock_ref/lock_sha256), so a poster that ends up
    #: with two overlay layers can be traced to the base that fed it.
    kind: Optional[str] = None
    base_ref: Optional[str] = None
    base_sha256: Optional[str] = None
    #: The media-server item that has to re-read this file after an undo. None
    #: in older manifests and for files the server is never asked to re-read.
    item_id: Optional[str] = None


# Every manifest entry of a pruned run dir is appended here first, so the
# write history (and created_by_finmeta) survives keep_runs.
HISTORY_FILE = "history.jsonl"


class Manifest(BaseModel):
    """What a run did, recorded for undo (SPEC \u00a710, override O5)."""

    run_id: str
    files: List[RunFile] = Field(default_factory=list)
    # API calls the run made (collections/playlists). What they changed, for
    # undo, is in api_effects.json (record_effects).
    api_actions: List[dict] = Field(default_factory=list)

    def to_json(self) -> str:
        return self.model_dump_json(indent=2)


@dataclass
class UndoResult:
    restored: List[str] = field(default_factory=list)
    deleted: List[str] = field(default_factory=list)
    #: Paths left untouched because their current on-disk content matches
    #: neither what this run wrote nor (for an "overwrite") the backed-up
    #: original -- something ELSE changed them since (audit B3). Pass
    #: ``force=True`` to undo() to revert these anyway.
    skipped: List[str] = field(default_factory=list)
    #: "overwrite" paths whose backup copy is gone (retention cleanup): they
    #: keep what the run wrote.
    missing: List[str] = field(default_factory=list)
    #: "<path>: <reason>" for files that could not be written or removed.
    failed: List[str] = field(default_factory=list)
    #: Manifest entries behind ``restored`` and ``deleted``.
    changed: List[RunFile] = field(default_factory=list)
    #: Set when there was no manifest and this is a best-effort reconstruction
    #: from the backup tree (audit B2): "create"d files are unrecoverable then.
    incomplete: bool = False
    unrecoverable_note: Optional[str] = None


# -- path helpers -----------------------------------------------------------

def _relpath(path: Path, config_dir: Path) -> str:
    """Filesystem-relative path from the config dir\u2019s parent to ``path``."""
    root = Path(config_dir).resolve().parent
    rel = os.path.relpath(str(Path(path).resolve()), start=str(root))
    if rel == ".." or rel.startswith(".." + os.sep):
        # Media outside the config dir's parent: "../x" would escape backups/<run_id>/.
        rel = os.path.relpath(str(Path(path).resolve()), start=os.sep)
    return rel


def _abs_from_rel(rel: str, config_dir: Path) -> Path:
    """Undo :func:`_relpath`, which counts media outside the config dir's
    parent from "/" (always the case for a further server's config dir)."""
    inside, outside = Path(config_dir).resolve().parent / rel, Path(os.sep) / rel
    return outside if outside.parent.is_dir() and not inside.parent.is_dir() else inside


def _backups_dir(run_id: str, config_dir: Path) -> Path:
    return Path(config_dir) / "backups" / run_id


def _manifest_path(run_id: str, config_dir: Path) -> Path:
    return Path(config_dir) / "runs" / run_id / "manifest.json"


#: One line per written file while a run is under way. Rewriting the whole
#: manifest after each file made 20,000 files take minutes of that alone.
JOURNAL = "files.jsonl"


def record_file(run_id: str, entry: RunFile, *, config_dir: Path = DEFAULT_CONFIG_DIR) -> None:
    """Note one written file, so an interrupted run can still be undone.
    The final :func:`record` replaces these notes."""
    journal = Path(config_dir) / "runs" / run_id / JOURNAL
    journal.parent.mkdir(parents=True, exist_ok=True)
    with journal.open("a", encoding="utf-8") as fh:
        fh.write(entry.model_dump_json() + "\n")


def _run_data(run_dir: Path) -> Optional[dict]:
    """What a run dir says the run wrote: the notes of a run that has not
    finished (or never did), else its manifest. None when there is neither."""
    try:
        lines = (run_dir / JOURNAL).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        try:
            return json.loads((run_dir / "manifest.json").read_text())
        except FileNotFoundError:
            return None
    files = []
    for line in lines:
        try:
            files.append(json.loads(line))
        except ValueError:  # the line being written when the run was cut off
            continue
    return {"run_id": run_dir.name, "files": files}


# -- public API -------------------------------------------------------------

def backup(run_id: str, path: Path, *, config_dir: Path = DEFAULT_CONFIG_DIR) -> Optional[str]:
    """Back up an existing file to ``backups/<run_id>/<relpath>`` (override O5).

    Returns the relpath (under the run\u2019s backup dir) when a copy was made,
    or ``None`` when the file did not exist \u2014 in which case the write is a
    create and there is nothing to back up.
    """
    p = Path(path)
    if not p.is_file():
        return None
    rel = _relpath(p, config_dir)
    dest = _backups_dir(run_id, config_dir) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(p, dest)
    # On disk before the caller overwrites the original: after a power cut the
    # backup is the only copy left.
    from finmeta.api.atomic import fsync_path  # lazy: finmeta.api imports the engine
    fsync_path(dest)
    return rel


def record(manifest: Manifest, *, config_dir: Path = DEFAULT_CONFIG_DIR,
           durable: bool = True) -> Path:
    """Persist ``manifest`` to ``config/runs/<run_id>/manifest.json`` (atomically:
    a torn manifest would leave undo with only the backups to go on).
    ``durable=False`` skips the fsync and keeps the notes: it is not the final one."""
    from finmeta.api.atomic import write_text_atomic  # lazy: finmeta.api imports the engine
    mp = _manifest_path(manifest.run_id, config_dir)
    write_text_atomic(mp, manifest.to_json() + "\n", fsync=durable)
    if durable:
        (mp.parent / JOURNAL).unlink(missing_ok=True)
    return mp


def load_manifest(run_id: str, *, config_dir: Path = DEFAULT_CONFIG_DIR) -> Manifest:
    mp = _manifest_path(run_id, config_dir)
    data = _run_data(mp.parent)
    if data is None:
        raise FileNotFoundError(f"no manifest for run {run_id!r}: {mp}")
    return Manifest.model_validate(data)


def _effects_path(run_id: str, config_dir: Path) -> Path:
    return Path(config_dir) / "runs" / run_id / "api_effects.json"


def record_effects(run_id: str, effects: List[dict], *,
                   config_dir: Path = DEFAULT_CONFIG_DIR) -> None:
    """What the run changed on the media server (executor._apply_api_action). A
    file of its own, so its presence alone says the run has something to undo."""
    from finmeta.api.atomic import write_text_atomic  # lazy: finmeta.api imports the engine
    write_text_atomic(_effects_path(run_id, config_dir), json.dumps(effects, indent=2) + "\n")


def has_effects(run_id: str, *, config_dir: Path = DEFAULT_CONFIG_DIR) -> bool:
    return _effects_path(run_id, config_dir).is_file()


def load_effects(run_id: str, *, config_dir: Path = DEFAULT_CONFIG_DIR) -> List[dict]:
    p = _effects_path(run_id, config_dir)
    return json.loads(p.read_text()) if p.is_file() else []


def run_epoch(run_id: str) -> float:
    """The submit-time epoch embedded in ``run-<epoch>-<hex>``.

    Used to order runs chronologically. A directory that does not follow the
    pattern (``verify-run-1`` and friends) sorts LAST, so a real run always
    wins over a hand-made one. Never the backup file's ``st_mtime``:
    ``backup()`` copies with ``shutil.copy2``, which preserves the SOURCE
    file's mtime -- so mtime says when the backed-up content was written,
    not which run saved it, and the two can disagree.

    Public (audit B1) so ``engine.trash`` and :func:`find_original_backup`
    agree on which backup is oldest.
    """
    parts = run_id.split("-")
    if len(parts) >= 3 and parts[0] == "run":
        try:
            return float(parts[1])
        except ValueError:
            pass
    return float("inf")


#: ``{resolved config_dir: (signature, {path: status})}`` -- see
#: ``_first_touch_index``. Run dirs are only ever added, so the signature is how
#: many there are, the newest one, and whether that one has finished: another
#: server may ask while it is still writing.
_FIRST_TOUCH_CACHE: dict = {}


def _first_touch_index(config_dir: Path) -> dict:
    """``{absolute path: status}`` of the EARLIEST manifest entry per path.

    Scans every ``runs/<run_id>/manifest.json`` once and remembers, for each
    path any run has ever written, what the oldest of those runs did to it
    (``"create"`` or ``"overwrite"``). Cached per config dir and rebuilt when
    a new run dir shows up -- a plan build asks this once per overlaid
    poster, and re-reading every manifest each time would be quadratic.

    Best-effort by design: a missing/malformed manifest is skipped, and an
    empty index means ``find_original_backup`` falls back to oldest-backup.
    """
    runs_dir = Path(config_dir) / "runs"
    if not runs_dir.is_dir():
        return {}
    try:
        names = sorted(d.name for d in runs_dir.iterdir() if d.is_dir())
    except OSError:
        return {}
    hist = runs_dir / HISTORY_FILE
    try:
        hist_size = hist.stat().st_size
    except OSError:
        hist_size = 0
    newest = max((n for n in names if n.startswith("run-")), default="")
    signature = (len(names), newest, (runs_dir / newest / "manifest.json").is_file(), hist_size)
    key = str(Path(config_dir).resolve())
    cached = _FIRST_TOUCH_CACHE.get(key)
    if cached is not None and cached[0] == signature:
        return cached[1]
    oldest: dict = {}

    def _note(entry: dict, epoch: float) -> None:
        path, status = entry.get("path"), entry.get("status")
        if not path or not status:
            return
        norm = str(Path(path))
        prev = oldest.get(norm)
        if prev is None or epoch < prev[0]:
            oldest[norm] = (epoch, status)

    if hist_size:
        try:
            lines = hist.read_text().splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            _note(entry, run_epoch(str(entry.get("run_id", ""))))
    for name in names:
        try:
            data = _run_data(runs_dir / name) or {}
        except Exception:
            logger.debug("couldn't parse the manifest of %s, skipping", name, exc_info=True)
            continue
        epoch = run_epoch(name)
        for entry in data.get("files") or []:
            _note(entry, epoch)
    index = {path: status for path, (_epoch, status) in oldest.items()}
    _FIRST_TOUCH_CACHE[key] = (signature, index)
    return index


def created_by_finmeta(
    target_path: Path, *, config_dir: Path = DEFAULT_CONFIG_DIR,
) -> bool:
    """True when the oldest run that ever touched this path CREATED it.

    Such a path has no pre-Finmeta original at all: ``backup()`` only copies
    a file that already exists, so the first apply saved nothing and every
    backup that exists is of Finmeta's own output. See
    ``find_original_backup``.
    """
    return _first_touch_index(config_dir).get(str(Path(target_path))) == "create"


def finmeta_ever_wrote(
    target_path: Path, *, config_dir: Path = DEFAULT_CONFIG_DIR,
) -> bool:
    """Any trace that an apply wrote ``target_path``: a run manifest entry,
    or a backup/trashed copy (both keyed by the same relpath). Best-effort --
    the oldest traces age out (runs pruning, trash retention)."""
    if str(Path(target_path)) in _first_touch_index(config_dir):
        return True
    rel = _relpath(Path(target_path), config_dir)
    for sub in ("backups", "trash"):
        base = Path(config_dir) / sub
        try:
            if base.is_dir() and any((d / rel).is_file() for d in base.iterdir()):
                return True
        except OSError:
            continue
    return False


def find_original_backup(
    target_path: Path, *, config_dir: Path = DEFAULT_CONFIG_DIR,
) -> Optional[Path]:
    """Return the OLDEST backup of ``target_path`` across all runs -- the
    pre-Finmeta original (override O7).

    Every apply that overwrites an existing file backs it up first, so after
    the first apply every later backup is Finmeta's own (overlaid) output;
    only the very first backup is the true original. Returns ``None`` when no
    run has backed this path up yet (the on-disk file, if any, IS the original).

    That only holds when the file predates Finmeta: a path Finmeta CREATED
    (e.g. ``poster.jpg`` next to Radarr's ``folder.jpg``) gets no backup on its
    first apply, so its oldest backup is already overlaid. ``created_by_finmeta``
    detects that case, and ``None`` here sends the caller back to the freshly
    resolved candidate.
    """
    base = Path(config_dir) / "backups"
    if not base.is_dir():
        return None
    if created_by_finmeta(target_path, config_dir=config_dir):
        return None
    rel = _relpath(Path(target_path), config_dir)
    found: List[tuple] = []
    for run_dir in base.iterdir():
        if not run_dir.is_dir():
            continue
        bk = run_dir / rel
        if bk.is_file():
            found.append((run_epoch(run_dir.name), bk.stat().st_mtime, bk))
    if not found:
        return None
    found.sort(key=lambda row: (row[0], row[1]))
    return found[0][2]


def _undo_from_backups_only(run_id: str, *, config_dir: Path) -> UndoResult:
    """Best-effort undo with NO manifest to read (audit B2).

    Only reached when a run crashed before its first manifest write.
    ``backup()`` only copies a file that already existed, so everything under
    ``backups/<run_id>/`` can be restored as an overwrite. Which paths the run
    *created* is unknown without the manifest: those are left in place and
    ``incomplete`` is set so the caller can say so.
    """
    bdir = _backups_dir(run_id, config_dir)
    result = UndoResult(incomplete=True)
    if not bdir.is_dir():
        result.unrecoverable_note = (
            f"no manifest and no backups found for run {run_id!r}; nothing to undo")
        return result
    for bk in bdir.rglob("*"):
        if not bk.is_file():
            continue
        rel = str(bk.relative_to(bdir))
        target = _abs_from_rel(rel, config_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bk, target)
        result.restored.append(str(target))
    result.unrecoverable_note = (
        f"run {run_id!r} had no manifest -- restored every backed-up "
        "original found on disk, but any file this run CREATED (rather "
        "than overwrote) cannot be identified without the manifest and "
        "was left in place")
    return result


def _manifest_from_history(run_id: str, config_dir: Path) -> Optional[Manifest]:
    """Rebuild a pruned run's manifest from ``runs/history.jsonl`` (None if absent)."""
    hist = Path(config_dir) / "runs" / HISTORY_FILE
    files: List[RunFile] = []
    try:
        with hist.open() as fh:
            for line in fh:
                try:
                    e = json.loads(line)
                    if e.get("run_id") == run_id:
                        files.append(RunFile.model_validate(e))
                except Exception:  # noqa: BLE001 -- one bad line must not block undo
                    logger.debug("history.jsonl: skipped a bad line", exc_info=True)
    except OSError:
        return None
    return Manifest(run_id=run_id, files=files) if files else None


def has_manifest(run_id: str, *, config_dir: Path = DEFAULT_CONFIG_DIR) -> bool:
    mp = _manifest_path(run_id, config_dir)
    return mp.is_file() or (mp.parent / JOURNAL).is_file()


def has_record(run_id: str, *, config_dir: Path = DEFAULT_CONFIG_DIR) -> bool:
    """True when ``undo`` knows what the run wrote (manifest or history), so it
    will not fall back to guessing from the backup tree."""
    return (has_manifest(run_id, config_dir=config_dir)
            or _manifest_from_history(run_id, config_dir) is not None)


def _sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@contextmanager
def write_lock(config_dir: Path):
    """One writer at a time across processes: the web app, and ``finmeta apply``
    or ``undo`` in a terminal. Waits for the other one to finish."""
    fd = os.open(config_dir, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def undo(run_id: str, *, config_dir: Path = DEFAULT_CONFIG_DIR,
         force: bool = False) -> UndoResult:
    """Undo a run: restore overwritten originals, delete created files.

    Reads the run\u2019s manifest, copies each backed-up original back to its
    path, and unlinks every file the run created. Returns what was restored
    and what was deleted. Idempotent: a second call restores the same bytes
    and deletes nothing new.

    Content-checked (audit B3): before touching a path, the current on-disk
    content is compared against ``RunFile.content_sha256`` (what this run
    wrote) and, for an "overwrite", also against the backup's own hash (so a
    repeat undo stays idempotent). A path matching neither was changed by
    someone else since; it is left alone and named in ``UndoResult.skipped``.
    Manifests with no recorded hash skip this check. ``force=True`` reverts
    unconditionally.

    Falls back to :func:`_undo_from_backups_only` (``UndoResult.incomplete
    = True``) when there is no manifest at all, instead of raising -- see
    that function's docstring (no content check there: nothing records
    what the run itself wrote without the manifest).
    """
    try:
        manifest = load_manifest(run_id, config_dir=config_dir)
    except FileNotFoundError:
        # A pruned run's entries live on in history.jsonl, content hashes included.
        manifest = _manifest_from_history(run_id, config_dir)
        if manifest is None:
            return _undo_from_backups_only(run_id, config_dir=config_dir)
    bdir = _backups_dir(run_id, config_dir)
    result = UndoResult()
    for entry in manifest.files:
        try:
            _undo_entry(entry, bdir, result, force)
        except OSError as exc:  # one read-only file must not stop the rest
            result.failed.append(f"{entry.path}: {exc.strerror or exc}")
    return result


def _undo_entry(entry: RunFile, bdir: Path, result: UndoResult, force: bool) -> None:
    from finmeta.api.atomic import write_bytes_atomic  # lazy: finmeta.api imports the engine
    target = Path(entry.path)
    if entry.status == "overwrite" and entry.backup_relpath:
        bk = bdir / entry.backup_relpath
        if not bk.is_file():
            result.missing.append(entry.path)
            return
        if not force and entry.content_sha256 and target.is_file():
            if _sha256_file(target) not in (entry.content_sha256, _sha256_file(bk)):
                result.skipped.append(entry.path)
                return
        target.parent.mkdir(parents=True, exist_ok=True)
        # Atomic: a half-written file matches neither hash, so the next undo would skip it.
        write_bytes_atomic(target, bk.read_bytes(), bk.stat().st_mode & 0o777)
        shutil.copystat(bk, target)
        result.restored.append(entry.path)
        result.changed.append(entry)
    elif entry.status == "create":
        if not target.is_file():
            return
        if not force and entry.content_sha256 and _sha256_file(target) != entry.content_sha256:
            result.skipped.append(entry.path)
            return
        target.unlink()
        result.deleted.append(entry.path)
        result.changed.append(entry)
    # "delete" (a removed placeholder) is an intentional no-op: resurrecting it
    # over real content would be wrong.


def _plan_epoch(p: Path) -> float:
    """Epoch embedded in a plan filename -- the second ``-``-separated
    token, in both ``plan-<epoch>.json`` (legacy, CLI) and
    ``plan-<epoch>-<hex>.json`` (run_service, so two runs in the same second
    can't collide). A name matching neither sorts LAST, same convention as
    :func:`run_epoch`."""
    try:
        return float(p.stem.split("-")[1])
    except (IndexError, ValueError):
        return float("inf")


def prune_runs_dir(config_dir: Path = DEFAULT_CONFIG_DIR, keep: int = 50) -> int:
    """Delete plan files and run dirs beyond the newest ``keep`` of each
    (audit C1).

    Both only ever accumulate in ``config/runs/``: ``plan-<epoch>.json`` files
    (which keep overlay-cache entries alive via
    ``engine.overlay._live_overlay_digests``) and ``run-<epoch>-<hex>/``
    manifest dirs (read by :func:`undo`). Each kind is pruned independently,
    with no trash grace period; a name not matching the real pattern sorts as
    newest (never pruned), same convention as :func:`run_epoch`.

    A pruned run dir only makes :func:`undo` fall back to
    :func:`_undo_from_backups_only`; ``config/backups/`` has its own
    retention (``engine.trash``).

    ``keep <= 0`` disables pruning for both (same convention as
    ``backup_retention_days``). Best-effort per entry, like
    ``trash.sweep_to_trash``. Returns the total number removed.
    """
    runs_dir = Path(config_dir) / "runs"
    if keep <= 0 or not runs_dir.is_dir():
        return 0
    removed = 0

    plans = sorted(
        (p for p in runs_dir.glob("plan-*.json") if p.is_file()),
        key=lambda p: (_plan_epoch(p), p.stat().st_mtime), reverse=True,
    )
    for p in plans[keep:]:
        try:
            p.unlink()
            removed += 1
        except OSError:
            continue

    run_dirs = sorted(
        (d for d in runs_dir.iterdir() if d.is_dir()),
        key=lambda d: (run_epoch(d.name), d.stat().st_mtime), reverse=True,
    )
    for d in run_dirs[keep:]:
        try:
            _archive_manifest(d, runs_dir / HISTORY_FILE)
            shutil.rmtree(d)
            removed += 1
        except OSError:
            continue

    return removed


def _archive_manifest(run_dir: Path, history: Path) -> None:
    """Append a run dir's manifest entries to the history file, one JSON line each.

    shortcut: history.jsonl is never trimmed; only written files are listed
    (unchanged ones never reach a manifest), so it grows slowly. Rotate it if
    it ever gets large.
    """
    try:
        data = _run_data(run_dir) or {}
    except Exception:
        logger.debug("couldn't parse the manifest of %s, not archived", run_dir, exc_info=True)
        return
    lines = [json.dumps({"run_id": data.get("run_id") or run_dir.name, **e}, sort_keys=True)
             for e in data.get("files") or [] if isinstance(e, dict)]
    if lines:
        with history.open("a") as fh:
            fh.write("\n".join(lines) + "\n")


__all__ = [
    "Manifest", "RunFile", "UndoResult", "write_lock",
    "backup", "record", "record_file", "load_manifest", "undo",
    "created_by_finmeta", "finmeta_ever_wrote", "find_original_backup", "run_epoch",
    "prune_runs_dir", "DEFAULT_CONFIG_DIR",
]
