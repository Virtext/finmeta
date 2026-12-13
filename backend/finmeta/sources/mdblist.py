"""MDBList API client (S9b2).

httpx-based, with a 30-45 day TTL SQLite cache (``config/cache.db``, path
injectable) and a minimum-interval throttle. Aggregates IMDb, Rotten Tomatoes
(critic + audience), Metacritic, Trakt, TMDb and Letterboxd ratings in one call.

Endpoint: ``GET {base}/imdb/{movie|show}/{imdb_id}/?apikey=<key>``. The response is a
JSON object whose ``ratings`` key is a *list* of ``{"source", "value",
"score", ...}`` items (one per critic/audience source). See
https://api.mdblist.com/docs/.

Graceful degrade: on a 429, a network error, or any other failure the client
returns all-None and does NOT cache the result (so a later retry can succeed).
A 404 (unknown IMDb id) is cached for a day.
"""
from __future__ import annotations

import time
import zlib
from typing import Any, Callable, Dict, Optional

import httpx

from finmeta.sources.cache import SqliteCache, cache_key

DEFAULT_BASE_URL = "https://api.mdblist.com"
# Ratings move slowly. A long TTL (plus a per-title spread, see _ttl_for) lets a
# small daily quota fill the cache over a few days instead of re-fetching the
# same titles every week.
TTL = 30 * 86400  # 30 days, spread to 30-45 days per title
NOT_FOUND_TTL = 86400  # MDBList does not know this IMDb id: ask again tomorrow
_NOT_FOUND = {"not_found": True}
# Set when the daily limit is hit; expires at the next UTC midnight, so later
# runs that day skip MDBList without spending any request.
LIMIT_KEY = "mdblist:daily-limit"
DEFAULT_MIN_INTERVAL = 1.0  # seconds between real (uncached) requests
# 429s in a row before the client stops calling MDBList for its lifetime (one
# plan build). The daily limit 429s every call, and each call first waits the
# throttle, so without this a large library sleeps ~1 s per title for nothing.
LIMIT_TRIP_429S = 3

# The seven rating fields MDBList can supply (keyed as in ``field_sources``).
RATING_FIELDS: list = [
    "imdb", "rt_critic", "rt_audience", "metacritic",
    "tmdb", "trakt", "letterboxd",
]

# Normalised ``ratings[].source`` value -> rating field key. The real API sends
# lowercase ids ("tomatoes", "tomatoesaudience"/"popcorn" -- see Kometa's
# modules/mdblist.py); the longer names are kept as harmless aliases.
_SOURCE_TO_FIELD: Dict[str, str] = {
    "imdb": "imdb",
    "tomatoes": "rt_critic",
    "tomatoesaudience": "rt_audience",
    "popcorn": "rt_audience",
    "rotten tomatoes": "rt_critic",
    "rt": "rt_critic",
    "rotten tomatoes critic": "rt_critic",
    "rt critic": "rt_critic",
    "critic": "rt_critic",
    "rotten tomatoes audience": "rt_audience",
    "rt audience": "rt_audience",
    "audience": "rt_audience",
    "metacritic": "metacritic",
    "tmdb": "tmdb",
    "themoviedb": "tmdb",
    "themoviedb rating": "tmdb",
    "trakt": "trakt",
    "letterboxd": "letterboxd",
}


# MDBList reports these on 0-100; Finmeta's canonical scale for them is 0-10.
_FROM_100 = {"tmdb", "trakt"}


def _normalize_source(source: Any) -> Optional[str]:
    if source is None:
        return None
    s = str(source).strip().lower().replace("-", " ").replace("_", " ")
    s = s.replace("(", " ").replace(")", " ")
    s = " ".join(s.split())
    return s or None


def _parse_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return round(float(value), 1)
    except (ValueError, TypeError):
        return None


def _extract_ratings(data: Dict[str, Any]) -> Dict[str, Optional[float]]:
    """Pull the seven rating values from a parsed MDBList response.

    ``ratings`` is a list of ``{source, value, score, ...}`` items. Each item
    maps to at most one rating field; the first non-None value per field wins.
    """
    out: Dict[str, Optional[float]] = {k: None for k in RATING_FIELDS}
    ratings = data.get("ratings") if isinstance(data, dict) else None
    if not isinstance(ratings, list):
        return out
    for item in ratings:
        if not isinstance(item, dict):
            continue
        norm = _normalize_source(item.get("source"))
        if norm is None:
            continue
        field = _SOURCE_TO_FIELD.get(norm)
        if field is None:
            continue
        value = item.get("value")
        if value is None:
            value = item.get("score")
        v = _parse_float(value)
        if v is not None and field in _FROM_100:
            v = round(v / 10, 1)
        if v is not None and out[field] is None:
            out[field] = v
    return out


class MdblistClient:
    """Fetch aggregated ratings from the MDBList API (IMDb ID keyed)."""

    def __init__(self, api_key: str, cache_path: str = "config/cache.db",
                 base_url: str = DEFAULT_BASE_URL, min_interval: float = DEFAULT_MIN_INTERVAL,
                 cache_ttl: float = TTL,
                 sleep: Callable[[float], Any] = time.sleep,
                 now: Callable[[], float] = time.time) -> None:
        self.api_key = api_key
        self.base_url = str(base_url).rstrip("/")
        self.min_interval = float(min_interval)
        self.cache_ttl = float(cache_ttl)
        self._cache = SqliteCache(cache_path)
        self._sleep = sleep
        self._now = now
        self._last_request: float = 0.0
        self._429_streak = 0
        self.limit_reached = self._cache.get(LIMIT_KEY) is not None
        self.skipped = 0  # lookups skipped after limit_reached

    # -- internal -----------------------------------------------------------
    def _throttle(self) -> None:
        """Enforce at least ``min_interval`` seconds between real requests."""
        if self.min_interval <= 0:
            return
        now = self._now()
        wait = self._last_request + self.min_interval - now
        if wait > 0:
            self._sleep(wait)
            now = self._now()
        self._last_request = now

    def _ttl_for(self, imdb_id: str) -> float:
        """cache_ttl stretched by 0-50% per title (stable per id), so a big first
        fill does not all expire on the same day and burn the quota again."""
        return self.cache_ttl * (1 + (zlib.crc32(imdb_id.encode()) % 1000) / 2000)

    # -- public -------------------------------------------------------------
    def get_ratings(self, imdb_id: str, media_type: str = "movie") -> Dict[str, Optional[float]]:
        """Return the seven rating fields (missing values -> None).

        ``media_type`` is "movie" or "show": MDBList answers HTTP 400 to any
        other value (verified live 2026-12-13; "any" is rejected).

        A successful response is cached for ``cache_ttl`` (spread per title),
        a 404 for NOT_FOUND_TTL. A 429, a network error, or any other failure
        returns all-None and is not cached. After LIMIT_TRIP_429S 429s in a
        row (the daily limit) every further uncached lookup returns all-None at
        once, without a request, until the next UTC midnight.
        """
        if not imdb_id:
            return {k: None for k in RATING_FIELDS}
        cache_k = cache_key(f"/imdb/{media_type}/{imdb_id}")
        cached = self._cache.get(cache_k)
        if cached is not None:
            return _extract_ratings(cached)
        if self.limit_reached:
            self.skipped += 1
            return {k: None for k in RATING_FIELDS}

        self._throttle()
        try:
            r = httpx.get(
                f"{self.base_url}/imdb/{media_type}/{imdb_id}/",
                params={"apikey": self.api_key},
                timeout=10.0,
            )
        except httpx.HTTPError:
            # network failure: do not cache (a retry may succeed)
            return {k: None for k in RATING_FIELDS}

        if r.status_code == 429:
            self._429_streak += 1
            if self._429_streak >= LIMIT_TRIP_429S:
                self.limit_reached = True
                now = self._now()
                self._cache.set(LIMIT_KEY, True, 86400 - now % 86400)
        else:
            self._429_streak = 0
        if r.status_code == 404:
            self._cache.set(cache_k, _NOT_FOUND, NOT_FOUND_TTL)
        if r.status_code != 200:
            # 429 / 404 / 401 / ...: graceful degrade (only a 404 was cached, above)
            return {k: None for k in RATING_FIELDS}
        try:
            data = r.json()
        except ValueError:
            return {k: None for k in RATING_FIELDS}
        if not isinstance(data, dict):
            return {k: None for k in RATING_FIELDS}

        self._cache.set(cache_k, data, self._ttl_for(imdb_id))
        return _extract_ratings(data)

    def close(self) -> None:
        self._cache.close()

    def __enter__(self) -> "MdblistClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


__all__ = [
    "MdblistClient", "RATING_FIELDS",
    "DEFAULT_BASE_URL", "_extract_ratings",
]
