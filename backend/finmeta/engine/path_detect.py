"""Path-mapping auto-detect (2.4, Settings "Detect" button).

The server API only gives paths as the server's container sees them. Finmeta
cannot know where its own container mounted the same share, so it looks: one
sample file per server library is searched for under Finmeta's own mounts
(``/proc/self/mountinfo``, two directory levels deep) and checked by size.
A hit becomes a SUGGESTED ``path_mappings`` entry that the user confirms; this
module only stats files and never writes. path_mappings stay explicit because
their local roots are also the allowed read/write roots
(``candidate_ref.default_allowed_roots``).
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Container system dirs: never a media share. "/" itself is skipped too.
_SYSTEM = ("/proc", "/sys", "/dev", "/etc", "/run", "/usr", "/bin", "/sbin", "/lib",
           "/lib64", "/boot", "/var", "/root", "/tmp")  # noqa: S108 -- skipped, never used
MAX_DIRS_PER_MOUNT = 500
DEPTH = 2
TIMEOUT_S = 10.0


def _under(path: str, roots: Sequence[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def finmeta_mounts(mountinfo: str = "/proc/self/mountinfo",
                   exclude: Sequence[str] = ()) -> List[str]:
    """Mount points of Finmeta's own container that could hold media."""
    try:
        lines = open(mountinfo).read().splitlines()
    except OSError:
        return []
    out = set()
    for line in lines:
        parts = line.split()
        if len(parts) < 5:
            continue
        mp = parts[4].replace("\\040", " ")  # mountinfo octal-escapes spaces
        if mp == "/" or _under(mp, _SYSTEM) or _under(mp, exclude):
            continue
        out.add(mp)
    return sorted(out)


def _candidate_dirs(mount: str, exclude: Sequence[str]) -> List[str]:
    """``mount`` plus its subdirectories up to DEPTH levels (capped, no dot-dirs)."""
    out, level = [mount], [mount]
    for _ in range(DEPTH):
        nxt: List[str] = []
        for d in level:
            try:
                entries = sorted(os.scandir(d), key=lambda e: e.name)
            except OSError:
                continue
            for e in entries:
                if (e.name.startswith(".") or not e.is_dir(follow_symlinks=False)
                        or _under(e.path, exclude)):
                    continue
                nxt.append(e.path)
                if len(out) + len(nxt) >= MAX_DIRS_PER_MOUNT:
                    return out + nxt
        out += nxt
        level = nxt
    return out


def _same_file(path: str, size: Optional[int]) -> bool:
    try:
        st = os.stat(path)
    except OSError:
        return False
    return os.path.isfile(path) and (size is None or st.st_size == size)


def find_mapping(server_path: str, size: Optional[int], mounts: Sequence[str],
                 exclude: Sequence[str] = (),
                 deadline: Optional[float] = None) -> Optional[Tuple[str, str]]:
    """``(server_prefix, local_prefix)`` that maps ``server_path`` to a file of
    ``size`` under one of ``mounts``, or None. The shortest server prefix wins
    (broadest mapping); at least the parent folder + file name must match."""
    parts = [p for p in server_path.split("/") if p]
    if ".." in parts or len(parts) < 3:
        return None
    for mount in mounts:
        if _under(mount, exclude):
            continue
        for d in _candidate_dirs(mount, exclude):
            for k in range(1, len(parts) - 1):  # k server components become the prefix
                if _same_file(os.path.join(d, *parts[k:]), size):
                    return "/" + "/".join(parts[:k]), d
            if deadline is not None and time.monotonic() > deadline:
                return None
    return None


def _server_size(server: Any, item_id: str) -> Optional[int]:
    try:
        raw = server.get_items_media_sources([item_id])
        size = (raw[0].get("MediaSources") or [{}])[0].get("Size")
        return int(size) if size else None
    except Exception:  # noqa: BLE001 -- size is only a cross-check
        return None


def detect(server: Any, mapper: Any, *, mounts: Sequence[str],
           exclude: Sequence[str] = (), timeout: float = TIMEOUT_S) -> List[Dict[str, Any]]:
    """One row per server library: status ``mapped`` (the current mapping finds
    the file), ``found`` (with ``suggestion``), ``not_found``, ``no_items`` or
    ``error``."""
    deadline = time.monotonic() + timeout
    rows: List[Dict[str, Any]] = []
    for lib in server.get_libraries():
        # Collections and playlists hold no media files of their own (Emby's
        # playlists are .m3u files in the server's config dir): nothing to map.
        if (lib.collection_type or "").lower() in ("boxsets", "playlists"):
            continue
        row: Dict[str, Any] = {"library": lib.name, "server_path": None,
                               "status": "no_items", "suggestion": None,
                               "size_checked": False}
        rows.append(row)
        try:
            page = server.get_items_page(
                parent_id=lib.item_id, recursive=True,
                include_item_types=["Movie", "Episode"],
                # Silo finds a movie's real path by its provider ids; without them: no path.
                fields="Path,ProviderIds", limit=1)
        except Exception:  # noqa: BLE001 -- one library must not stop the others
            row["status"] = "error"
            continue
        item = next((i for i in page.items if i.path), None)
        if item is None:
            continue
        row["server_path"] = item.path
        local = mapper.translate(item.path)
        if local and os.path.isfile(local):
            row["status"] = "mapped"
            continue
        size = _server_size(server, item.id)
        row["size_checked"] = size is not None
        hit = find_mapping(item.path, size, mounts, exclude, deadline)
        if hit:
            row["status"] = "found"
            row["suggestion"] = {"jellyfin": hit[0], "local": hit[1]}
        else:
            row["status"] = "not_found"
    return rows
