"""S15 D2/D3: move ONE duplicate video to a trash next to the libraries, hand
Radarr over to the copy that stays, restore, purge. See SPEC_S15_DUPLICATES.md.

Safety is the point of this module:
- every check in :func:`preview` must pass, and its token (size, mtime and
  inode of every file involved) must still match at execute time;
- files only move with ``os.rename`` -- same disk, never a copy, never over an
  existing file -- and the manifest is on disk before the first move;
- a Radarr handover that does not end with Radarr on the kept copy is undone;
- purge unlinks only the files its manifest lists, inside that entry's folder.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from finmeta.api.atomic import write_text_atomic
from finmeta.engine.duplicates import VIDEO_EXTS, is_sample, side_files

logger = logging.getLogger(__name__)

TRASH_DIRNAME = ".finmeta-trash"
RETENTION_DAYS = 7
RUNTIME_TOLERANCE = 0.05
_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")


class DupRefused(Exception):
    """A check failed; nothing was moved (or what moved was put back)."""


# -- manifests ---------------------------------------------------------------
def confirmed(typed: str) -> bool:
    """The typed confirmation for every trash action (operator 2026-11-28: "yes", not the file name)."""
    return (typed or "").strip().lower() == "yes"


def _index_dir(config_dir: Path) -> Path:
    return Path(config_dir) / "dup-trash"


def _save(config_dir: Path, m: Dict[str, Any]) -> None:
    write_text_atomic(_index_dir(config_dir) / f"{m['id']}.json", json.dumps(m, indent=1))


def load(config_dir: Path, entry_id: str) -> Dict[str, Any]:
    if not _ID_RE.match(entry_id or ""):
        raise DupRefused(f"invalid trash id {entry_id!r}")
    p = _index_dir(config_dir) / f"{entry_id}.json"
    if not p.is_file():
        raise DupRefused(f"no trash entry {entry_id}")
    return json.loads(p.read_text())


def list_entries(config_dir: Path) -> List[Dict[str, Any]]:
    out = []
    for p in sorted(_index_dir(config_dir).glob("*.json"), reverse=True):
        try:
            m = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        m["expires_at"] = m["created"] + RETENTION_DAYS * 86400
        out.append(m)
    return out


# -- checks ------------------------------------------------------------------
def _inside(path: Path, root: Path) -> bool:
    return Path(os.path.realpath(root)) in Path(os.path.realpath(path)).parents


def _mapping_root(path: Path, roots: Sequence[str]) -> Optional[Path]:
    hits = [Path(os.path.realpath(r)) for r in roots if r and _inside(path, Path(r))]
    return max(hits, key=lambda r: len(str(r))) if hits else None


def _fingerprint(p: Path) -> List[Any]:
    st = p.stat()
    return [str(p), st.st_size, st.st_mtime_ns, st.st_ino]


def preview(cmp: Dict[str, Any], remove_path: str, roots: Sequence[str],
            dry_run: bool, include_leftovers: bool = False) -> Dict[str, Any]:
    """Every check, the exact moves, and a token for :func:`execute`.

    ``cmp`` is :func:`finmeta.engine.duplicates.compare`'s output for the group;
    ``roots`` are the ``path_mappings`` local roots. Stops at the first check a
    later check depends on.
    """
    checks: List[Dict[str, Any]] = []

    def check(name: str, ok: Any, detail: str = "") -> bool:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        return bool(ok)

    files = [f for f in cmp["files"] if f.get("path")]
    remove = next((f for f in files if f["path"] == remove_path), None)
    out: Dict[str, Any] = {"checks": checks, "moves": [], "remove": remove, "keep": None,
                           "radarr": [], "token": None, "can_execute": False,
                           "dry_run": dry_run}
    if not check("File is part of this duplicate group", remove is not None, remove_path):
        return out
    p = Path(remove_path)
    plain = p.is_file() and not p.is_symlink() and os.path.realpath(p) == os.path.abspath(p)
    if not check("File exists and is a plain file (no symlink)", plain, remove_path):
        return out
    root = _mapping_root(p, roots)
    if not check("File is inside a library path mapping", root is not None, str(root or "")):
        return out
    assert root is not None
    others = [f for f in files if f is not remove and f["exists"]]
    if not check("Exactly one other copy of this movie stays", len(others) == 1,
                 f"{len(others)} other copies"):
        return out
    keep = others[0]
    out["keep"] = keep
    kp = Path(keep["path"])
    if not check("The copy that stays is in the same library",
                 kp.is_file() and not kp.is_symlink() and _mapping_root(kp, roots) == root,
                 keep["path"]):
        return out
    same = kp.parent == p.parent

    def n_videos(d: Path) -> int:
        return sum(1 for e in d.iterdir()
                   if e.is_file() and e.suffix.lower() in VIDEO_EXTS and not is_sample(e))

    if same:
        check("No other video files in the folder", n_videos(p.parent) == 2,
              f"{n_videos(p.parent)} video files in {p.parent.name}")
    else:
        check("No other video files in either folder",
              n_videos(p.parent) == 1 and n_videos(kp.parent) == 1,
              f"{n_videos(p.parent)} in {p.parent.name}, {n_videos(kp.parent)} in {kp.parent.name}")
    check("Both files are the same movie (TMDb id)",
          remove.get("tmdb") and remove.get("tmdb") == keep.get("tmdb"),
          f"{remove.get('tmdb')} / {keep.get('tmdb')}")
    try:
        with kp.open("rb") as fh:
            readable = len(fh.read(1 << 20)) > 0
    except OSError:
        readable = False
    check("The copy that stays is readable", readable, keep["path"])
    a, b = remove.get("runtime_ticks") or 0, keep.get("runtime_ticks") or 0
    check("Runtimes match within 5 %", a and b and abs(a - b) <= RUNTIME_TOLERANCE * max(a, b),
          f"{a / 6e8:.0f} min / {b / 6e8:.0f} min")
    trash_root = root.parent / TRASH_DIRNAME
    same_disk = (os.access(root.parent, os.W_OK)
                 and os.stat(root.parent).st_dev == p.stat().st_dev)
    check("Trash is on the same disk, outside every library",
          same_disk and _mapping_root(trash_root / "x", roots) is None, str(trash_root))
    tracked = set(remove.get("radarr_tracked") or [])
    radarr = (cmp.get("radarr") or {}).get(remove.get("tmdb") or "", [])
    for r in radarr:
        out["radarr"].append({**r, "tracks_removed_file": r["instance"] in tracked})

    # Which folder stays: Radarr's (its movie path is in its own namespace, so
    # by folder name). Two folders + Radarr on the removed file's folder ->
    # the kept copy moves INTO that folder; Radarr's path never changes.
    mode = "same_folder" if same else "no_radarr" if not radarr else ""
    if not mode:
        folders = {Path(str(r.get("path") or "")).name for r in radarr}
        names = (p.parent.name, kp.parent.name)
        radarr_dir = next(iter(folders)) if len(folders) == 1 else None
        if check("Radarr uses exactly one of the two folders",
                 radarr_dir in names and names[0] != names[1],
                 f"Radarr folder: {', '.join(sorted(folders))}"):
            mode = "move_into_radarr_folder" if radarr_dir == names[0] else "keep_in_radarr_folder"
    out["mode"] = mode

    srcs = [p] + side_files(p)
    relocations: List[Tuple[Path, Path]] = []
    if mode == "move_into_radarr_folder":
        relocations = [(s, p.parent / s.name) for s in [kp] + side_files(kp)]
        leaving = {str(s) for s in srcs}
        clash = [d.name for _, d in relocations if os.path.lexists(d) and str(d) not in leaving]
        check("The kept copy's file names are free in Radarr's folder", not clash, ", ".join(clash))
    out["relocations"] = [{"src": str(s), "dst": str(d)} for s, d in relocations]

    # The folder left without a video (two folders only): its leftovers are
    # listed, and go to the trash too only when the operator ticks them.
    left_dir = None if same else (kp.parent if mode == "move_into_radarr_folder" else p.parent)
    leftovers: List[Path] = []
    if left_dir is not None:
        moving = {str(s) for s in srcs} | {str(s) for s, _ in relocations}
        for d, dirs, fnames in os.walk(left_dir):  # never follows symlinked folders
            for n in fnames + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
                e = Path(d) / n
                if str(e) not in moving:
                    leftovers.append(e)
        out["leftover_dir"] = str(left_dir)
    out["leftovers"] = [str(e) for e in sorted(leftovers)]
    if include_leftovers and leftovers:
        bad = [e.name for e in leftovers
               if e.is_symlink() or (e.suffix.lower() in VIDEO_EXTS and not is_sample(e))]
        check("Leftovers hold no video and no symlinks", not bad and left_dir != root,
              ", ".join(bad))
        srcs += sorted(leftovers)
    check("dry_run is off", not dry_run, "with dry_run on this is a preview only")
    left = {str(e) for e in leftovers} if include_leftovers else set()
    out["moves"] = [{"src": str(s), "dst": str(trash_root / "<id>" / s.relative_to(root.parent)),
                     "leftover": str(s) in left} for s in srcs]
    out["include_leftovers"] = bool(include_leftovers and leftovers)
    out["trash_root"], out["root_parent"] = str(trash_root), str(root.parent)
    if all(c["ok"] for c in checks):
        out["token"] = hashlib.sha256(json.dumps(
            [mode] + [_fingerprint(s) for s in srcs + [s for s, _ in relocations] + [kp]]
        ).encode()).hexdigest()
        out["can_execute"] = True
    return out


# -- Radarr handover -----------------------------------------------------------
def _handover(client, r: Dict[str, Any], keep_name: str, keep_size: int) -> Tuple[bool, str]:
    """Rescan; if Radarr is not on the kept copy, tell it explicitly (manual import)."""
    def on_keep() -> bool:
        return (client.movie(r["movie_id"]).get("movieFile") or {}).get("size") == keep_size

    status = client.wait_command(client.rescan_movie(r["movie_id"]))
    if status == "completed" and on_keep():
        return True, "rescan"
    cands = [c for c in client.manual_import_candidates(r["path"], r["movie_id"])
             if Path(str(c.get("path"))).name == keep_name]
    if len(cands) != 1:
        return False, f"rescan {status}, manual import found {len(cands)} matching files"
    status = client.wait_command(client.manual_import(cands[0], r["movie_id"]))
    if status == "completed" and on_keep():
        return True, "manual import"
    return False, f"manual import {status}"


# -- execute / restore / purge -------------------------------------------------
def _rename(src: str, dst: str) -> None:
    """Move without ever replacing: refuse an existing target, never copy."""
    d = Path(dst)
    d.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(d):
        raise DupRefused(f"{d} already exists -- not overwriting")
    os.rename(src, d)


def execute(cmp: Dict[str, Any], remove_path: str, roots: Sequence[str], dry_run: bool,
            token: str, confirm_name: str, config_dir: Path,
            radarr_clients: Dict[str, Any], log: Callable[[str], None] = lambda s: None,
            include_leftovers: bool = False) -> Dict[str, Any]:
    pv = preview(cmp, remove_path, roots, dry_run, include_leftovers)
    failed = [c for c in pv["checks"] if not c["ok"]]
    if failed:
        raise DupRefused(f"refused: {failed[0]['name']} ({failed[0]['detail']})")
    if not token or token != pv["token"]:
        raise DupRefused("the files changed since the preview -- preview again")
    if not confirmed(confirm_name):
        raise DupRefused("type yes to confirm")
    entry_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    parent, trash_root = Path(pv["root_parent"]), Path(pv["trash_root"])
    base = trash_root / entry_id
    keep, remove = pv["keep"], pv["remove"]
    m: Dict[str, Any] = {
        "id": entry_id, "created": time.time(), "status": "moving",
        "trash_dir": str(base),
        "moves": [{"src": mv["src"], "dst": str(base / Path(mv["src"]).relative_to(parent)),
                   "leftover": mv.get("leftover", False)} for mv in pv["moves"]],
        "relocations": pv.get("relocations") or [],
        "mode": pv.get("mode"),
        "remove": {k: remove.get(k) for k in ("path", "size", "item_id", "item_name")},
        "keep": {k: keep.get(k) for k in ("path", "size", "item_id", "item_name")},
        "radarr": pv["radarr"],
    }
    _save(config_dir, m)  # before the first move: a crash leaves a record
    moved: List[Dict[str, str]] = []
    relocated: List[Dict[str, str]] = []
    try:
        for mv in m["moves"]:
            if not mv["leftover"]:
                _rename(mv["src"], mv["dst"])
                moved.append(mv)
                log(f"moved to trash: {mv['src']}")
        for rl in m["relocations"]:
            _rename(rl["src"], rl["dst"])
            relocated.append(rl)
            log(f"moved into Radarr's folder: {rl['src']} -> {rl['dst']}")
    except BaseException:
        for rl in reversed(relocated):
            os.rename(rl["dst"], rl["src"])
        for mv in reversed(moved):
            os.rename(mv["dst"], mv["src"])
        m["status"] = "failed"
        _save(config_dir, m)
        raise
    m["status"] = "trashed"
    _save(config_dir, m)
    keep_now = Path(m["relocations"][0]["dst"]) if m["relocations"] else Path(keep["path"])
    for r in m["radarr"]:
        if not (r["tracks_removed_file"] or m["relocations"]):
            continue
        client = radarr_clients.get(r["instance"])
        ok, how = (_handover(client, r, keep_now.name, keep["size"])
                   if client else (False, "instance not configured any more"))
        r["handover"] = how
        _save(config_dir, m)
        log(f"Radarr {r['instance']}: {'took over the kept copy' if ok else 'FAILED'} ({how})")
        if not ok:
            restore(config_dir, entry_id, radarr_clients, log=log)
            raise DupRefused(f"Radarr {r['instance']} did not take over the copy that stays "
                             f"({how}) -- everything was put back")
    for mv in m["moves"]:  # leftovers last: only once the movie itself is settled
        if mv["leftover"]:
            try:
                _rename(mv["src"], mv["dst"])
                log(f"moved leftover to trash: {mv['src']}")
            except (OSError, DupRefused) as exc:
                log(f"leftover left in place: {mv['src']} ({exc})")
    if pv.get("include_leftovers"):  # the emptied movie folder goes too (restore recreates it)
        _remove_empty_dirs(Path(pv["leftover_dir"]))
    return m


def restore(config_dir: Path, entry_id: str, radarr_clients: Dict[str, Any],
            log: Callable[[str], None] = lambda s: None) -> Dict[str, Any]:
    m = load(config_dir, entry_id)
    # "moving"/"failed": a move interrupted part-way; the per-file checks below
    # handle files that never left their place.
    if m["status"] not in ("trashed", "moving", "failed"):
        raise DupRefused(f"entry is {m['status']}, not in the trash")
    # Plan everything before moving anything. A kept copy moved into Radarr's
    # folder goes back first (it may hold the removed file's name); one that is
    # gone or renamed (Radarr's import) stays where it is.
    back = [rl for rl in m.get("relocations") or []
            if Path(rl["dst"]).is_file() and not os.path.lexists(rl["src"])]
    freed = {rl["dst"] for rl in back}
    todo = []
    for mv in m["moves"]:
        in_trash = Path(mv["dst"]).is_file()
        taken = os.path.lexists(mv["src"]) and mv["src"] not in freed
        if in_trash and taken:
            raise DupRefused(f"{mv['src']} exists again -- not overwriting")
        if not in_trash and not taken and not mv.get("leftover"):
            raise DupRefused(f"{mv['dst']} is missing from the trash")
        if in_trash:
            todo.append(mv)
    for rl in m.get("relocations") or []:
        if rl not in back:
            log(f"kept copy not moved back (renamed or moved since): {rl['dst']}")
    for rl in reversed(back):
        _rename(rl["dst"], rl["src"])
        log(f"moved back: {rl['src']}")
    for mv in todo:
        _rename(mv["dst"], mv["src"])
        log(f"restored: {mv['src']}")
    _remove_empty_dirs(Path(m["trash_dir"]))
    size = (m.get("remove") or {}).get("size")
    for r in m.get("radarr") or []:
        client = radarr_clients.get(r["instance"])
        if not ((r.get("tracks_removed_file") or m.get("relocations")) and client):
            continue
        try:  # put Radarr back on the restored file -- best effort, nothing is lost either way
            client.wait_command(client.rescan_movie(r["movie_id"]))
            if (client.movie(r["movie_id"]).get("movieFile") or {}).get("size") != size:
                name = Path(m["remove"]["path"]).name
                cands = [c for c in client.manual_import_candidates(r["path"], r["movie_id"])
                         if Path(str(c.get("path"))).name == name]
                if len(cands) == 1:
                    client.wait_command(client.manual_import(cands[0], r["movie_id"]))
        except Exception as exc:  # noqa: BLE001
            log(f"Radarr {r['instance']}: rescan after restore failed: {exc}")
    m["status"], m["restored_at"] = "restored", time.time()
    _save(config_dir, m)
    return m


def _remove_empty_dirs(base: Path) -> None:
    """rmdir what is empty under ``base`` (and ``base``); never deletes a file."""
    if not base.is_dir():
        return
    for d, _dirs, _files in sorted(os.walk(base), key=lambda t: -len(t[0])):
        try:
            os.rmdir(d)
        except OSError:
            pass


def purge(config_dir: Path, entry_id: str) -> Dict[str, Any]:
    m = load(config_dir, entry_id)
    if m["status"] != "trashed":
        raise DupRefused(f"entry is {m['status']}, not in the trash")
    base = Path(m["trash_dir"])
    if base.name != entry_id or base.parent.name != TRASH_DIRNAME:
        raise DupRefused(f"unexpected trash folder {base}")
    for mv in m["moves"]:
        dst = Path(mv["dst"])
        if not _inside(dst, base) or dst.is_symlink():
            raise DupRefused(f"{dst} is not inside {base}")
    for mv in m["moves"]:
        Path(mv["dst"]).unlink(missing_ok=True)
    _remove_empty_dirs(base)
    m["status"], m["purged_at"] = "purged", time.time()
    _save(config_dir, m)
    return m


def purge_expired(config_dir: Path, days: int = RETENTION_DAYS) -> int:
    n = 0
    for m in list_entries(config_dir):
        if m["status"] == "trashed" and time.time() - m["created"] > days * 86400:
            try:
                purge(config_dir, m["id"])
                n += 1
            except (DupRefused, OSError) as exc:
                logger.warning("duplicate trash: could not purge %s: %s", m["id"], exc)
    return n


__all__ = ["DupRefused", "preview", "execute", "restore", "purge", "purge_expired",
           "list_entries", "load", "RETENTION_DAYS", "TRASH_DIRNAME"]
