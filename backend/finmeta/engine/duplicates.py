"""S15 D1: compare the files of a duplicate group (read-only).

See SPEC_S15_DUPLICATES.md. One column per FILE (a Jellyfin media source), one
row per property, ``differs`` when the files disagree. Nothing here writes.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

VIDEO_EXTS = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".ts", ".m2ts",
              ".mpg", ".mpeg", ".webm", ".iso", ".flv", ".vob"}
SUB_EXTS = {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".sup", ".smi"}
KODI_SUFFIXES = ("-thumb.jpg", "-poster.jpg", "-fanart.jpg", "-landscape.jpg",
                 "-banner.jpg", "-clearlogo.png", "-logo.png", "-disc.png")
FOLDER_ART = {"poster": ("poster.jpg", "poster.png", "folder.jpg", "cover.jpg"),
              "nfo": ("movie.nfo",), "fanart": ("fanart.jpg", "backdrop.jpg"),
              "logo": ("logo.png", "clearlogo.png")}
_SAMPLE_RE = re.compile(r"(^|[ ._-])sample$", re.I)
SAMPLE_MAX_BYTES = 500 * 1024 * 1024


def is_sample(p: Path) -> bool:
    """A release's ``Sample.mkv`` / ``Movie-sample.mkv``: small, and ignored by
    Radarr and Jellyfin alike, so it is not a second copy of the movie."""
    try:
        return (p.suffix.lower() in VIDEO_EXTS and bool(_SAMPLE_RE.search(p.stem))
                and p.stat().st_size < SAMPLE_MAX_BYTES)
    except OSError:
        return False


_EDITION_RE = re.compile(
    r"\{edition-([^}]+)\}|\b(extended|director'?s[ ._-]cut|unrated|theatrical|remastered"
    r"|imax|uncut|special[ ._-]edition|final[ ._-]cut|ultimate[ ._-]edition)\b", re.I)

ROWS: Tuple[Tuple[str, str], ...] = (
    ("folder", "Folder"), ("file", "File"), ("size", "Size"), ("runtime", "Runtime"),
    ("container", "Container"), ("resolution", "Resolution"), ("video", "Video"),
    ("video_bitrate", "Video bitrate"), ("audio", "Audio"), ("subtitles", "Subtitles"),
    ("edition", "Edition"), ("folder_art", "Folder artwork"),
    ("side_files", "Same-name files"), ("radarr", "Radarr"),
)


def side_files(video: Path) -> List[Path]:
    """Files that belong to ``video`` alone (moved with it in step 2).

    Narrow on purpose (SPEC D1). A name that also fits a LONGER stem of another
    video in the folder belongs to that video ("Movie.Part2.en.srt" is never
    "Movie.mkv"'s).
    """
    try:
        entries = sorted(p for p in video.parent.iterdir() if p.is_file())
    except OSError:
        return []
    stem = video.stem
    longer = [p.stem for p in entries
              if p.suffix.lower() in VIDEO_EXTS and p != video and len(p.stem) > len(stem)]
    out = []
    for p in entries:
        n = p.name
        if p == video or p.suffix.lower() in VIDEO_EXTS:
            continue
        if any(n.startswith(o + ".") or n.startswith(o + "-") for o in longer):
            continue
        if (n == stem + ".nfo" or n in {stem + s for s in KODI_SUFFIXES}
                or (n.startswith(stem + ".") and p.suffix.lower() in SUB_EXTS)):
            out.append(p)
    return out


def edition_of(name: str) -> Optional[str]:
    m = _EDITION_RE.search(name)
    if not m:
        return None
    return (m.group(1) or m.group(2)).replace(".", " ").replace("_", " ")


def _size(n: Optional[int]) -> str:
    return f"{n / 1e9:.2f} GB" if n else "—"


def _runtime(ticks: Optional[int]) -> str:
    if not ticks:
        return "—"
    m = round(ticks / 1e7 / 60)
    return f"{m // 60}h {m % 60:02d}m"


def _mbps(bps: Optional[int]) -> str:
    return f"{bps / 1e6:.1f} Mb/s" if bps else "—"


def _streams(src: Dict[str, Any], kind: str) -> List[Dict[str, Any]]:
    return [s for s in src.get("MediaStreams") or [] if s.get("Type") == kind]


def _column(item: Dict[str, Any], src: Dict[str, Any], mapper,
            movies: Sequence[Tuple[str, Dict[str, Any]]]) -> Dict[str, Any]:
    jf_path = src.get("Path") or item.get("Path") or ""
    local = mapper.translate(jf_path)
    p = Path(local) if local else None
    exists = bool(p and p.is_file())
    st = p.stat() if exists else None
    size = st.st_size if st else src.get("Size")
    video = (_streams(src, "Video") or [{}])[0]
    rng = video.get("VideoRangeType") or video.get("VideoRange") or ""
    audio = [" ".join(str(x) for x in (a.get("Codec", "").upper(),
                                       a.get("ChannelLayout") or a.get("Channels"),
                                       a.get("Language")) if x)
             for a in _streams(src, "Audio")]
    subs = [f"{s.get('Language') or 'und'}{' (file)' if s.get('IsExternal') else ''}"
            f"{' forced' if s.get('IsForced') else ''}" for s in _streams(src, "Subtitle")]
    folder = p.parent if p else None
    art = [k for k, names in FOLDER_ART.items()
           if folder and any((folder / n).is_file() for n in names)]
    if p and "nfo" not in art and (folder / (p.stem + ".nfo")).is_file():
        art.append("nfo")
    sides = [s.name for s in side_files(p)] if exists else []
    name = p.name if p else Path(jf_path).name
    tracked = []
    for inst, movie in movies:
        mf = movie.get("movieFile") or {}
        mf_name = Path(str(mf.get("path") or mf.get("relativePath") or "")).name
        if mf_name and mf_name == name and mf.get("size") == size:
            tracked.append(inst)
    radarr = (", ".join(f"{i}: this file" for i in tracked) if tracked
              else ", ".join(f"{i}: other file" for i, _ in movies) or "not in Radarr")
    values = {
        "folder": folder.name if folder else Path(jf_path).parent.name,
        "file": name + ("" if exists else " (missing on disk)"),
        "size": _size(size),
        "runtime": _runtime(src.get("RunTimeTicks") or item.get("RunTimeTicks")),
        "container": (src.get("Container") or "—").upper(),
        "resolution": (f"{video['Width']}x{video['Height']}"
                       if video.get("Width") and video.get("Height") else "—"),
        "video": " ".join(x for x in ((video.get("Codec") or "").upper(),
                                      rng or "SDR") if x),
        "video_bitrate": _mbps(video.get("BitRate")),
        "audio": "; ".join(audio) or "none",
        "subtitles": ", ".join(subs) or "none",
        "edition": edition_of(name) or "—",
        "folder_art": ", ".join(art) or "none",
        "side_files": ", ".join(sides) or "none",
        "radarr": radarr,
    }
    return {
        "item_id": item.get("Id"), "item_name": item.get("Name"),
        "tmdb": (item.get("ProviderIds") or {}).get("Tmdb"),
        "path": local, "exists": exists, "size": size,
        "mtime": st.st_mtime if st else None,
        "runtime_ticks": src.get("RunTimeTicks") or item.get("RunTimeTicks"),
        "radarr_tracked": tracked, "values": values,
    }


def compare(jf, mapper, radarrs: Sequence[Tuple[str, Any]],
            item_ids: Sequence[str]) -> Dict[str, Any]:
    """Columns + rows for the comparison table. ``radarrs`` = [(name, RadarrClient)]."""
    warnings: List[str] = []
    by_tmdb: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
    columns = []
    for item in jf.get_items_media_sources(item_ids):
        tmdb = (item.get("ProviderIds") or {}).get("Tmdb")
        if tmdb and tmdb not in by_tmdb:
            by_tmdb[tmdb] = []
            for name, client in radarrs:
                try:
                    movie = client.movie_by_tmdb(int(tmdb))
                except Exception as exc:  # noqa: BLE001 -- one instance down must not hide the table
                    warnings.append(f"Radarr {name}: {exc}")
                    continue
                if movie:
                    by_tmdb[tmdb].append((name, movie))
        for src in item.get("MediaSources") or []:
            columns.append(_column(item, src, mapper, by_tmdb.get(tmdb, []) if tmdb else []))
    rows = []
    for key, label in ROWS:
        values = [c["values"][key] for c in columns]
        rows.append({"key": key, "label": label, "values": values,
                     "differs": len(set(values)) > 1})
    for c in columns:
        del c["values"]
    radarr = {tmdb: [{"instance": name, "movie_id": m.get("id"), "path": m.get("path")}
                     for name, m in movies] for tmdb, movies in by_tmdb.items()}
    return {"files": columns, "rows": rows, "warnings": warnings, "radarr": radarr}
