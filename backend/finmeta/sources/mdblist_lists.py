"""MDBList "list items" client (S9g2/K7b, SPEC_KOMETA.md).

Fetches the items of a public MDBList list (e.g. a Trakt-trending mirror)
by its web URL, for the trending-collections feature.

Row format checked 2026-12-03 against real data -- the public, keyless
``https://mdblist.com/lists/k0meta/christmas-extravaganza/json`` (641 rows of
``{"id", "rank", "adult", "title", "tvdbid", "imdb_id", "mediatype",
"release_year"}``) -- and Kometa's ``modules/mdblist.py``, which reads the API's
``/lists/<user>/<slug>/items`` as ``{"movies": [...], "shows": [...]}`` (or
``"items"``), the TMDb id from ``id``/``tmdbid``, and pages with ``offset`` until
the ``X-Has-More`` header is false. ``rank`` counts in steps of 1000 (1000,
2000, ...), so the rank used here is the row's position in rank order per media
type. The key goes in ``?apikey=``: ``Authorization: Bearer`` is for MDBList
OAuth tokens only and answers "Invalid OAuth token" to an API key (measured
2026-12-03 with a real key).
Field names are still read defensively (several variants per value).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx

DEFAULT_BASE_URL = "https://api.mdblist.com"

_LIST_URL_RE = re.compile(r"mdblist\.com/lists/([^/?#]+)/([^/?#]+)")


class MdblistListError(RuntimeError):
    """Raised for an unparseable list URL or a non-2xx MDBList response."""


@dataclass(frozen=True)
class MdblistListItem:
    rank: int
    title: Optional[str]
    imdb_id: Optional[str]
    tmdb_id: Optional[int]
    media_type: Optional[str]  # "movie" | "show", best-effort normalised


def parse_list_url(url: str) -> Optional[tuple]:
    """``(username, slug)`` from a public MDBList list URL, or ``None``."""
    m = _LIST_URL_RE.search(url)
    if not m:
        return None
    return m.group(1), m.group(2)


def _first(d: Dict[str, Any], *keys: str) -> Any:
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return v
    return None


def _as_int(v: Any) -> Optional[int]:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _media_type(v: Any) -> Optional[str]:
    s = str(v or "").strip().lower()
    if s in ("movie", "movies"):
        return "movie"
    if s in ("show", "shows", "tv", "series"):
        return "show"
    return None


#: Rows per request. shortcut: Kometa notes pages hold up to 1000; not measured with a key.
PAGE_SIZE = 1000


def _rows_from_response(data: Any) -> List[Dict[str, Any]]:
    """Tolerate a few plausible top-level response shapes: a bare list, or
    an object with an "items" list, or separate "movies"/"shows" lists."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if isinstance(data.get("items"), list):
            return data["items"]
        rows: List[Dict[str, Any]] = []
        for key in ("movies", "shows"):
            if isinstance(data.get(key), list):
                rows.extend(data[key])
        return rows
    return []


def fetch_list_items(
    url: str, api_key: str, *, limit: int = 0,
    base_url: str = DEFAULT_BASE_URL, timeout: float = 30.0,
) -> List[MdblistListItem]:
    """Fetch a public MDBList list's items by its web URL.

    Raises :class:`MdblistListError` on an unparseable URL or a non-2xx
    response. ``limit`` (0 = no limit) caps how many rows are fetched in all.
    """
    parsed = parse_list_url(url)
    if parsed is None:
        raise MdblistListError(f"not a recognisable MDBList list URL: {url!r}")
    username, slug = parsed
    rows: List[Dict[str, Any]] = []
    while not limit or len(rows) < limit:
        params = {"apikey": api_key, "offset": len(rows),
                  "limit": min(limit - len(rows), PAGE_SIZE) if limit else PAGE_SIZE}
        resp = httpx.get(f"{base_url}/lists/{username}/{slug}/items", params=params,
                         timeout=timeout)
        if resp.status_code >= 400:
            raise MdblistListError(
                f"GET {resp.request.url.path}: HTTP {resp.status_code}: {resp.text[:300]}")
        page = [r for r in _rows_from_response(resp.json()) if isinstance(r, dict)]
        rows += page
        if not page or resp.headers.get("X-Has-More", "false").lower() != "true":
            break
    rows = rows[:limit] if limit else rows
    # Rank order (rank field, else list order), then position per media type.
    order = sorted(range(len(rows)),
                   key=lambda i: (_as_int(_first(rows[i], "rank", "position")) or 0, i))
    seen: Dict[Optional[str], int] = {}
    out: List[MdblistListItem] = []
    for i in order:
        row = rows[i]
        media_type = _media_type(_first(row, "mediatype", "media_type", "type"))
        seen[media_type] = seen.get(media_type, 0) + 1
        out.append(MdblistListItem(
            rank=seen[media_type],
            title=_first(row, "title", "name"),
            imdb_id=_first(row, "imdb_id", "imdbid", "imdb"),
            tmdb_id=_as_int(_first(row, "tmdb_id", "tmdbid", "tmdb")
                            or (row.get("ids") or {}).get("tmdb") or row.get("id")),
            media_type=media_type,
        ))
    return out


__all__ = ["MdblistListItem", "MdblistListError", "parse_list_url", "fetch_list_items"]
