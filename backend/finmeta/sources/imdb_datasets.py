"""IMDb bulk-dataset ratings source (S9b2).

Downloads IMDb's public ``title.ratings.tsv.gz`` (from
``https://datasets.imdbws.com``) at most once per 24h into the cache dir,
indexes it in SQLite by ``tconst``, and returns the IMDb rating + vote count.
No API key required.

``get_ratings(imdb_id)`` returns ``{"imdb": <float|None>,
"imdb_votes": <int|None>}`` — ``imdb`` feeds ``rating_imdb`` (via
``field_sources``) and ``imdb_votes`` is surfaced as an extra value.
"""
from __future__ import annotations

import gzip
import logging
import os
import sqlite3
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import httpx

DEFAULT_DATASET_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
TTL = 24 * 3600  # 24 hours
RETRY_AFTER = 900.0  # seconds to wait after a failed download

logger = logging.getLogger(__name__)


def _parse_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return round(float(value), 1)
    except (ValueError, TypeError):
        return None


def _parse_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


class ImdbDatasetsClient:
    """IMDb ratings/votes from the bulk ``title.ratings`` dataset."""

    def __init__(self, cache_dir: str = "config/cache",
                 dataset_url: str = DEFAULT_DATASET_URL,
                 ttl: float = TTL,
                 http: Optional[Callable[[str], bytes]] = None,
                 now: Callable[[], float] = time.time) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._gz_path = self.cache_dir / "title.ratings.tsv.gz"
        self._db_path = self.cache_dir / "imdb_datasets.db"
        self.dataset_url = dataset_url
        self.ttl = float(ttl)
        self._http = http
        self._now = now
        self._ensure_downloaded()
        self._ensure_indexed()

    # -- download -----------------------------------------------------------
    def _needs_download(self) -> bool:
        if not self._gz_path.exists():
            return True
        age = self._now() - self._gz_path.stat().st_mtime
        return age >= self.ttl

    def _ensure_downloaded(self) -> None:
        if not self._needs_download():
            return
        try:
            if self._http is not None:
                data = self._http(self.dataset_url)
            else:
                r = httpx.get(self.dataset_url, timeout=120.0, follow_redirects=True)
                r.raise_for_status()
                data = r.content
        except Exception as exc:
            if not self._gz_path.exists():
                raise
            logger.warning("IMDb dataset refresh failed, using the old copy: %s", exc)
            return
        tmp = self._gz_path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, self._gz_path)

    # -- index --------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self._db_path))

    def _index_row_count(self) -> int:
        if not self._db_path.exists():
            return 0
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='imdb_ratings'"
            ).fetchone()
            if not row or row[0] == 0:
                return 0
            return conn.execute("SELECT COUNT(*) FROM imdb_ratings").fetchone()[0]
        finally:
            conn.close()

    def _ensure_indexed(self) -> None:
        if not self._gz_path.exists():
            return
        rebuild = self._index_row_count() == 0
        if not rebuild and self._db_path.exists():
            if self._gz_path.stat().st_mtime > self._db_path.stat().st_mtime:
                rebuild = True
        if rebuild:
            tmp = self._db_path.with_suffix(".tmp")
            tmp.unlink(missing_ok=True)
            try:
                self._reindex(tmp)
                os.replace(tmp, self._db_path)  # readers never see a half-built index
            except (OSError, EOFError, zlib.error):
                # Not a gzip file (an error page, a cut download): drop it, or it
                # counts as fresh and blocks the next download for 24h.
                tmp.unlink(missing_ok=True)
                self._gz_path.unlink(missing_ok=True)
                raise

    def _reindex(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "CREATE TABLE imdb_ratings ("
                " tconst TEXT PRIMARY KEY, avg REAL, num_votes INTEGER)"
            )
            with gzip.open(self._gz_path, "rt", encoding="utf-8", errors="replace") as fh:
                fh.readline()   # consume the header: tconst/averageRating/numVotes
                rows = (line.rstrip("\n").split("\t") for line in fh)
                conn.executemany(  # streamed: the file has well over a million rows
                    "INSERT OR REPLACE INTO imdb_ratings (tconst, avg, num_votes) VALUES (?, ?, ?)",
                    ((p[0], _parse_float(p[1]), _parse_int(p[2])) for p in rows if len(p) >= 3),
                )
            conn.commit()
        finally:
            conn.close()

    # -- public -------------------------------------------------------------
    def get_ratings(self, imdb_id: str) -> Dict[str, Optional[float]]:
        """Return ``{"imdb": <float|None>, "imdb_votes": <int|None>}``."""
        if not imdb_id:
            return {"imdb": None, "imdb_votes": None}
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT avg, num_votes FROM imdb_ratings WHERE tconst = ?",
                (imdb_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return {"imdb": None, "imdb_votes": None}
        return {"imdb": row[0], "imdb_votes": row[1]}

    def close(self) -> None:
        pass

    def __enter__(self) -> "ImdbDatasetsClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


class ImdbRatings:
    """The dataset as a rating source: opened (and downloaded) on the first
    lookup, so building the sources never waits for the network."""

    _lock = threading.Lock()              # one download/index at a time
    _failed_at: Dict[str, float] = {}     # cache dir -> last failure, across runs

    def __init__(self, cache_dir: str) -> None:
        self.cache_dir = cache_dir
        self._client: Optional[ImdbDatasetsClient] = None

    def get_ratings(self, imdb_id: str) -> Dict[str, Optional[float]]:
        with self._lock:
            if self._client is None and (
                    time.monotonic() - self._failed_at.get(self.cache_dir, float("-inf"))
                    >= RETRY_AFTER):
                try:
                    self._client = ImdbDatasetsClient(cache_dir=self.cache_dir)
                except Exception as exc:  # noqa: BLE001
                    self._failed_at[self.cache_dir] = time.monotonic()
                    logger.warning("IMDb dataset unavailable, retrying in %d min: %s",
                                   RETRY_AFTER // 60, exc)
        if self._client is None:
            return {"imdb": None, "imdb_votes": None}
        return self._client.get_ratings(imdb_id)


__all__ = ["ImdbDatasetsClient", "ImdbRatings", "DEFAULT_DATASET_URL"]
