"""Media-tree locations for one Jellyfin item (SPEC §10, override O6).

Shared by plan_builder and the health scanner so the scanner locates artwork
in exactly the place an apply writes it -- a second copy of these rules would
drift, and the dotted show-folder case below shows they are not obvious.

Every function returns ``None`` for an item whose Jellyfin path has no
``path_mappings`` entry: an unmapped path is skipped, never guessed.
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple

from finmeta.jellyfin_client.mappings import PathMapper
from finmeta.jellyfin_client.types import Item


def movie_dir(item: Item, mapper: PathMapper) -> Optional[Path]:
    """Local directory containing the movie video file.

    A disc-folder movie (BDMV/VIDEO_TS) has the movie FOLDER as its Jellyfin
    path; its parent is the library root, where every such movie would
    write the same poster.jpg/movie.nfo.
    """
    local = mapper.translate(item.path)
    if not local:
        return None
    p = Path(local)
    return p if p.is_dir() else p.parent


def show_dir(item: Item, mapper: PathMapper) -> Optional[Path]:
    """Local directory for a TV series (the show folder)."""
    local = mapper.translate(item.path)
    if not local:
        return None
    p = Path(local)
    # A real existing directory IS the show folder -- trust it outright.
    # Must come before the suffix heuristic below: a show folder NAME can
    # itself contain a '.' (e.g. "A.B. Example Files", "S.H.I.E.L.D.") and
    # Path.suffix has no concept of "this is a directory, not a file" --
    # it just looks for the last '.' in the final path component. Checking
    # suffix first would climb two levels and write into the top of the
    # media share.
    if p.is_dir():
        return p
    # If path points to a file (first episode), use its parent's parent
    if p.is_file() or p.suffix:
        # /media/Shows/Show/Season 01/ep.mkv -> /media/Shows/Show
        return p.parent.parent
    return p


# Basenames Jellyfin itself reads per kind (Sonarr/Radarr/Kodi write these), so artwork
# already in the folder counts as present. Backdrops may be numbered (fanart2.jpg).
ARTWORK_ALIASES: Dict[str, Tuple[str, ...]] = {
    "poster": ("poster", "folder", "cover", "default"),
    "backdrop": ("backdrop", "fanart", "background", "art"),
    "logo": ("logo", "clearlogo"),
    "landscape": ("landscape", "thumb"),
}
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")


# shortcut: ignores "<video-stem>-poster.jpg" style names, add if a library uses them.
def existing_artwork(base: Path, kind: str) -> List[Path]:
    """Image files in ``base`` that Jellyfin would use for ``kind``, sorted by name."""
    names = ARTWORK_ALIASES.get(kind)
    if not names:
        return []
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return []
    out: List[Path] = []
    for f in entries:
        if f.suffix.lower() not in _IMAGE_EXTS:
            continue
        stem = f.stem.lower()
        if kind == "backdrop":
            stem = stem.rstrip("0123456789-")
        if stem in names and f.is_file():
            out.append(f)
    return out


__all__ = ["movie_dir", "show_dir",
           "ARTWORK_ALIASES", "existing_artwork"]
