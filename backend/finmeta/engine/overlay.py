"""Overlaid-poster FileWrites, the overlay render cache and clean poster bases
(SPEC §8, overrides O7).

Rendering itself lives in ``engine.overlay_render``; ``overlay_file_write``
takes it as ``render_fn``.

O7: ``overlay_file_write`` always renders from the *original* poster (or the
backed-up original when a run already overwrote it), so re-running an apply
never stacks badges on top of previous badges.
"""
from __future__ import annotations

import hashlib
import io
import logging
import time
from pathlib import Path
from typing import Callable, Optional, Union

from PIL import Image

logger = logging.getLogger(__name__)

from finmeta.engine.plan import FileWrite, WritePlan

# JPEG comment on every overlaid poster Finmeta renders. A base
# image carrying it is Finmeta's own output: compositing onto it stacks two
# badge layers, so overlay_file_write never uses one as the original.
OVERLAY_MARK = b"finmeta-overlay"


class OverlaidBaseError(ValueError):
    """The only base image available already carries Finmeta's overlay."""


def overlay_mark(src: Union[bytes, Path]) -> Optional[bytes]:
    """The overlay mark of a JPEG (bytes or file), or None. Reads the header only.

    The mark is ``OVERLAY_MARK`` or ``OVERLAY_MARK:<render key>``; the key is
    a hash of every render input (see plan_builder._render_key)."""
    try:
        with Image.open(io.BytesIO(src) if isinstance(src, bytes) else src) as im:
            comment = im.info.get("comment")
    except Exception:
        return None
    return comment if isinstance(comment, bytes) and comment.startswith(OVERLAY_MARK) else None


def has_overlay_mark(data: bytes) -> bool:
    """True when ``data`` is a JPEG Finmeta rendered with overlays."""
    return overlay_mark(data) is not None


def stored_base_shas(config_dir: Path) -> set:
    """SHA-256 names of the clean bases kept under config/cache/bases."""
    try:
        return {p.name for p in (Path(config_dir) / "cache" / "bases").iterdir() if p.is_file()}
    except OSError:
        return set()
from finmeta.engine.runs import find_original_backup

def sha256(data: bytes) -> str:
    """Hex SHA-256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def _overlay_cache_path(digest: str, config_dir: Path) -> Path:
    return Path(config_dir) / "cache" / "overlay" / f"{digest}.jpg"


# Clean poster bases: the source image an overlay is drawn on,
# kept by its SHA-256 (the artwork lock's sha). Later renders read it from
# here instead of downloading it again, and it can never carry our badges.
def _base_path(sha: str, config_dir: Path) -> Path:
    return Path(config_dir) / "cache" / "bases" / sha


def read_clean_base(sha: Optional[str], *, config_dir: Optional[Path]) -> Optional[bytes]:
    """The stored clean base with this SHA-256, or None (missing, changed or marked)."""
    if not sha or config_dir is None:
        return None
    try:
        data = _base_path(sha, Path(config_dir)).read_bytes()
    except OSError:
        return None
    return data if sha256(data) == sha and not has_overlay_mark(data) else None


def _store_clean_base(data: bytes, sha: str, config_dir: Path) -> None:
    p = _base_path(sha, Path(config_dir))
    if p.is_file():
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{sha}.tmp")
        tmp.write_bytes(data)
        tmp.replace(p)
    except OSError:
        logger.warning("could not store the clean poster base %s", sha[:12], exc_info=True)


def prune_clean_bases(config_dir: Path, keep: set, min_age_days: float = 30) -> int:
    """Delete stored bases no artwork lock refers to, once older than ``min_age_days``
    (a plan that was never applied stores bases too)."""
    root = Path(config_dir) / "cache" / "bases"
    if not root.is_dir():
        return 0
    cutoff = time.time() - min_age_days * 86400
    removed = 0
    for p in root.iterdir():
        try:
            if p.name not in keep and p.stat().st_mtime < cutoff:
                p.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def read_overlay_cache(digest: str, *, config_dir: Optional[Path]) -> Optional[bytes]:
    """Previously-rendered overlay bytes for ``digest`` (its own sha256), or
    ``None`` on a miss. The executor's ``_fetch_content`` uses this so an
    applied overlaid poster is the SAME bytes the plan hashed.
    """
    if config_dir is None:
        return None
    p = _overlay_cache_path(digest, Path(config_dir))
    if p.is_file():
        return p.read_bytes()
    return None


def _write_overlay_cache(digest: str, data: bytes, *, config_dir: Path) -> None:
    p = _overlay_cache_path(digest, Path(config_dir))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def overlay_file_write(
    *,
    target_path: Path,
    candidate_bytes: bytes,
    candidate_ref: str,
    render_fn: Callable[[bytes], bytes],
    config_dir: Optional[Path] = None,
    is_override: bool = False,
    kind: str = "poster",
    clean_sha256: Optional[str] = None,
) -> FileWrite:
    """Produce the overlaid-poster ``FileWrite`` for an item (SPEC \u00a78, O7).

    ``kind`` is the FileWrite kind to emit -- ``"poster"`` for the item's own
    poster, ``"season_poster"`` for a TV season's (same rendering, same O7
    rules, different target file). Anything cached here must also be counted
    as live by ``_live_overlay_digests``.

    ``render_fn``: called with the resolved *original* poster bytes (after
    the O7 backup/override lookup below) to produce the overlaid bytes --
    ``plan_builder._overlay_poster`` passes one that renders via
    ``engine.overlay_render``'s per-element style document.

    The rendered poster is always built from the *original* poster, so
    re-runs never stack badges (O7): that original is the oldest backup of
    ``target_path`` when a prior run saved one (via ``find_original_backup``),
    otherwise the freshly resolved candidate.

    ``is_override``: the stored backup/cache is the original of whichever
    candidate was selected back then, so for a manual override made this run
    the freshly fetched ``candidate_bytes`` are the original to composite
    onto -- the backup/cache lookup is skipped.

    ``clean_sha256`` is the artwork lock's SHA-256 of the clean base the
    first apply rendered from. When given, the oldest backup is only trusted
    if it has that hash (or the candidate is the target file itself);
    otherwise the candidate is used.

    The returned ``FileWrite`` points ``source_ref`` at that original
    (never at the overlaid bytes -- O7 needs the original for the *next*
    re-render) and carries the SHA-256 of the rendered overlaid bytes.

    The overlaid bytes are cached on disk by that SHA-256 (when
    ``config_dir`` is given) so the executor can retrieve the EXACT bytes the
    plan hashed via ``read_overlay_cache``; re-fetching ``source_ref`` (the
    un-overlaid original) would never match ``content_sha256``.
    """
    original_bytes = candidate_bytes
    original_ref = candidate_ref
    if is_override:
        pass   # freshly fetched candidate_bytes already ARE the original
    elif config_dir is not None:
        bk = find_original_backup(Path(target_path), config_dir=config_dir)
        if bk is not None:
            bk_bytes = bk.read_bytes()
            # A backup that isn't the locked clean base is Finmeta's own earlier
            # output whose "create" manifest was pruned: compositing onto it
            # stacks two badge layers.
            # No lock (rotation / Re-pick cleared it) + a remote candidate: that
            # candidate is clean, the backup may be our own output.
            if (clean_sha256 is None and not candidate_ref.startswith(("http://", "https://"))
                    or clean_sha256 is not None and sha256(bk_bytes) == clean_sha256
                    or str(Path(candidate_ref)) == str(Path(target_path))) \
                    and not has_overlay_mark(bk_bytes):
                original_bytes = bk_bytes
                original_ref = str(bk)
    if has_overlay_mark(original_bytes):
        raise OverlaidBaseError(
            "the poster base already carries Finmeta's overlay; Re-pick the poster")
    original_sha = sha256(original_bytes)
    if config_dir is not None and original_ref.startswith(("http://", "https://")):
        # Only a fresh source download is known clean; a legacy backup may hold our output.
        _store_clean_base(original_bytes, original_sha, Path(config_dir))

    overlaid = render_fn(original_bytes)
    digest = sha256(overlaid)
    if config_dir is not None:
        _write_overlay_cache(digest, overlaid, config_dir=config_dir)
    return FileWrite(
        target_path=str(target_path),
        kind=kind,  # type: ignore[arg-type]
        source_ref=original_ref,
        content_sha256=digest,
        # The CLEAN (non-overlaid) base this was rendered from -- what
        # engine.executor locks on first successful apply so later runs never
        # re-query sources for this item+kind (see OverrideStore.set_lock).
        meta={"lock_ref": original_ref, "lock_sha256": original_sha},
    )


# Never prune a cache file younger than this, even if no on-disk plan
# references it: build_plan() writes the cache entry *during* plan
# construction (inside overlay_file_write), but the plan's own JSON file
# only lands on disk once the whole plan finishes building and the caller
# (cli/run_service) saves it -- without this grace window, a prune running
# concurrently with a slow plan build could delete an entry moments before
# its plan file appears, which this plan's later apply needs intact.
_CACHE_PRUNE_GRACE_SECONDS = 3600


#: FileWrite kinds whose bytes are RENDERED (and therefore cached) by
#: ``overlay_file_write`` -- the executor can only get these from the cache,
#: never by re-fetching source_ref (which is the un-overlaid original).
#: ``season_poster`` only for older saved plans -- season posters are
#: written plain now.
OVERLAID_KINDS = ("poster", "season_poster")


def _live_overlay_digests(config_dir: Path) -> set[str]:
    """content_sha256 of every overlaid ``FileWrite`` in a plan still on disk.

    A plan written by ``finmeta plan`` may not be applied for a while (the
    user reviews the dry-run diff first), so any overlay cache entry it
    references must survive until that apply happens -- see
    ``prune_overlay_cache``. A plan file that fails to parse (e.g. mid-write,
    or from an incompatible older version) is skipped rather than treated as
    an error: pruning is best-effort cleanup, never something that should
    block on a malformed leftover.
    """
    runs_dir = Path(config_dir) / "runs"
    digests: set[str] = set()
    if not runs_dir.is_dir():
        return digests
    for p in runs_dir.glob("plan-*.json"):
        try:
            plan = WritePlan.from_json(p.read_text())
        except Exception:
            logger.debug("prune_overlay_cache: couldn't parse %s, skipping", p, exc_info=True)
            continue
        for item in plan.items:
            for fw in item.files:
                if fw.kind in OVERLAID_KINDS:
                    digests.add(fw.content_sha256)
    return digests


def prune_overlay_cache(config_dir: Path) -> int:
    """Delete cached overlay renders no longer referenced by any plan on disk.

    ``read_overlay_cache`` is the only reader, and only ever looks up a
    digest that this run's OWN plan already carries (a miss there is a hard
    apply failure -- see ``_fetch_content``'s hash-mismatch check) -- so an
    entry is safe to delete once no plan file under ``runs/`` still
    references its digest, modulo ``_CACHE_PRUNE_GRACE_SECONDS``.

    Rendering is a pure function of its inputs, so wrongly pruning a
    live entry is not a correctness bug, just a wasted re-render -- the next
    thing that needs it re-renders and re-caches on the spot. Best-effort
    per file, like ``trash.sweep_to_trash``: one failure is skipped, never
    aborts the rest. Returns the number of files deleted.
    """
    cache_dir = Path(config_dir) / "cache" / "overlay"
    if not cache_dir.is_dir():
        return 0
    live = _live_overlay_digests(config_dir)
    cutoff = time.time() - _CACHE_PRUNE_GRACE_SECONDS
    deleted = 0
    for f in cache_dir.glob("*.jpg"):
        if f.stem in live:
            continue
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
                deleted += 1
        except OSError:
            continue
    return deleted


__all__ = [
    "sha256", "overlay_file_write", "read_overlay_cache", "prune_overlay_cache",
]
