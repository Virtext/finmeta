"""Radarr v3 client (S9f1a).

``X-Api-Key`` header. The few writes are listed in :mod:`finmeta.arr.base`.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from finmeta.arr.base import ArrClient


def _file_text(f: Dict[str, Any]) -> str:
    """A movie file in one line: ``Bluray-1080p · x265 · HDR10 · DTS 5.1 · 12.4 GB``."""
    info = f.get("mediaInfo") or {}
    audio = [info.get("audioCodec"), info.get("audioChannels")]
    parts = [((f.get("quality") or {}).get("quality") or {}).get("name"), info.get("videoCodec"),
             info.get("videoDynamicRangeType"), " ".join(str(a) for a in audio if a),
             f"{f['size'] / 1024 ** 3:.1f} GB" if f.get("size") else ""]
    return " · ".join(p for p in parts if p)


def _movie_view(m: Dict[str, Any]) -> Dict[str, Any]:
    return {
        **({"file": _file_text(m["movieFile"])} if m.get("movieFile") else {}),
        "id": m.get("id"),
        "title": m.get("title"),
        "status": m.get("status"),  # tba | announced | inCinemas | released
        "tmdbId": m.get("tmdbId"),
        "imdbId": m.get("imdbId"),
        "hasFile": m.get("hasFile"),
        "monitored": m.get("monitored"),
        "inCinemas": m.get("inCinemas"),
        "digitalRelease": m.get("digitalRelease"),
        "physicalRelease": m.get("physicalRelease"),
    }


class RadarrClient(ArrClient):
    app = "radarr"
    image_fields = ("movieImages",)

    def movies(self) -> List[Dict[str, Any]]:
        """``GET /api/v3/movie`` — one row per movie."""
        data = self._get("/api/v3/movie") or []
        return [_movie_view(m) for m in data]

    def movie_by_tmdb(self, tmdb_id: int) -> Optional[Dict[str, Any]]:
        """``GET /api/v3/movie?tmdbId=`` -- the raw movie (with ``path`` and
        ``movieFile``) or None. Raw on purpose: S15 needs movieFile's name+size."""
        data = self._get("/api/v3/movie", params={"tmdbId": tmdb_id}) or []
        return data[0] if data else None

    def movie(self, movie_id: int) -> Dict[str, Any]:
        """``GET /api/v3/movie/{id}`` -- raw, with ``movieFile``."""
        return self._get(f"/api/v3/movie/{movie_id}") or {}

    def quality_profiles(self) -> List[Dict[str, Any]]:
        """``GET /api/v3/qualityprofile``."""
        return [{"id": p["id"], "name": p.get("name") or ""}
                for p in self._get("/api/v3/qualityprofile") or []]

    def add_movie(self, tmdb_id: int, *, quality_profile_id: int, root_folder: str,
                  search: bool) -> None:
        """Add one film, monitored. Radarr looks up the title itself, and does not
        search for a film before it is released."""
        self._post("/api/v3/movie", {
            "tmdbId": tmdb_id, "qualityProfileId": quality_profile_id, "rootFolderPath": root_folder,
            "monitored": True, "minimumAvailability": "released", "tags": [],
            "addOptions": {"searchForMovie": search}})

    def search_movie(self, movie_id: int) -> None:
        """Search for a film Radarr has in its list, and download what it finds."""
        self._post("/api/v3/command", {"name": "MoviesSearch", "movieIds": [movie_id]})

    # -- S15 duplicate handover ---------------------------------------------
    def rescan_movie(self, movie_id: int) -> Dict[str, Any]:
        return self._post("/api/v3/command", {"name": "RescanMovie", "movieId": movie_id}) or {}

    def manual_import_candidates(self, folder: str, movie_id: int) -> List[Dict[str, Any]]:
        """``GET /api/v3/manualimport`` -- what Radarr would import from ``folder``
        (a path in Radarr's own namespace) for this movie."""
        return self._get("/api/v3/manualimport", params={
            "folder": folder, "movieId": movie_id, "filterExistingFiles": False}) or []

    def manual_import(self, candidate: Dict[str, Any], movie_id: int) -> Dict[str, Any]:
        """Tell Radarr explicitly: this file is the movie's file."""
        return self._post("/api/v3/command", {
            "name": "ManualImport", "importMode": "auto",
            "files": [{"path": candidate["path"], "movieId": movie_id,
                       "quality": candidate.get("quality"),
                       "languages": candidate.get("languages") or [],
                       "releaseGroup": candidate.get("releaseGroup"),
                       "indexerFlags": candidate.get("indexerFlags", 0)}]}) or {}

    def wait_command(self, command: Dict[str, Any], timeout: float = 120.0,
                     interval: float = 2.0) -> str:
        """Poll ``GET /api/v3/command/{id}`` until it ends; returns its status
        (``completed`` | ``failed`` | ``aborted`` | ``timeout``)."""
        import time
        deadline = time.monotonic() + timeout
        while True:
            status = (self._get(f"/api/v3/command/{command.get('id')}") or {}).get("status")
            if status in ("completed", "failed", "aborted", "cancelled"):
                return status
            if time.monotonic() >= deadline:
                return "timeout"
            time.sleep(interval)

    def calendar(self, start: Optional[str] = None,
                 end: Optional[str] = None) -> List[Dict[str, Any]]:
        """``GET /api/v3/calendar`` — upcoming releases in [start, end].

        ``start``/``end`` are ISO-8601 strings (e.g. ``2025-01-01``); both may
        be omitted for the default window. Returns raw calendar entries.
        """
        params: Dict[str, Any] = {}
        if start is not None:
            params["start"] = start
        if end is not None:
            params["end"] = end
        return self._get("/api/v3/calendar", params=params or None) or []

    def root_folders(self) -> List[Dict[str, Any]]:
        """``GET /api/v3/rootfolder`` — this instance's configured root
        folders (S9g3: used to refuse a Coming Soon folder that overlaps one)."""
        return self._get("/api/v3/rootfolder") or []
