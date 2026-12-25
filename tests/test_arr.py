"""Read-only Sonarr/Radarr client tests on respx-mocked HTTP (S9f1a).

All requests are mocked — no test ever talks to a real Sonarr/Radarr. The
mocking style mirrors tests/test_tmdb.py (respx + httpx.Response).
"""
from __future__ import annotations

import inspect
import json

import pytest
import respx
import httpx

from finmeta.arr import ArrClient, ArrError
from finmeta.arr.sonarr import SonarrClient
from finmeta.arr.radarr import RadarrClient

SONARR = "http://sonarr.example.com"
RADARR = "http://radarr.example.com"


def _sonarr(**kw):
    kw.setdefault("api_key", "SONARRKEY")
    return SonarrClient(SONARR, **kw)


def _radarr(**kw):
    kw.setdefault("api_key", "RADARRKEY")
    return RadarrClient(RADARR, **kw)


# ---------------------------------------------------------------------------
# read-only API surface (no method may send POST/PUT/DELETE)
# ---------------------------------------------------------------------------

def test_clients_expose_no_write_methods():
    """Neither client class exposes anything beyond the GET-based base API."""
    for cls in (SonarrClient, RadarrClient):
        methods = [n for n, v in vars(cls).items() if callable(v)]
        # public + protected methods defined on the subclass itself
        # S9g3: root_folders() added (GET /api/v3/rootfolder) for the Coming
        # Soon folder-overlap safety check. S15: movie_by_tmdb() (GET
        # /api/v3/movie?tmdbId=) for the duplicate comparison; movie(),
        # wait_command() (GET) and the two approved S15 handover writes
        # rescan_movie()/manual_import(), pinned below by test_writes_are_pinned.
        assert set(methods) <= {"series", "calendar", "episodes", "root_folders"} | {
            "movies", "movie_by_tmdb", "movie", "wait_command", "manual_import_candidates",
            "rescan_movie", "manual_import",
            # Missing films -> Radarr, approved by the operator 2026-12-25
            "quality_profiles", "add_movie", "search_movie"}, \
            f"{cls.__name__} defines {methods}"
        base_methods = [n for n, v in vars(ArrClient).items() if callable(v)]
        # the only request primitive is _get; no post/put/delete anywhere
        assert not any(m.lower() in {"post", "put", "delete"}
                       for m in methods + base_methods), \
            f"{cls.__name__} exposes a write method"


# ---------------------------------------------------------------------------
# system_status (shared)
# ---------------------------------------------------------------------------

@respx.mock
def test_sonarr_system_status():
    respx.get(SONARR + "/api/v3/system/status").mock(
        return_value=httpx.Response(200, json={
            "version": "4.0.14.1875", "name": "Sonarr",
            "uptime": "1d 2h", "state": "running"}))
    with _sonarr() as c:
        st = c.system_status()
    assert st["version"] == "4.0.14.1875"
    assert st["name"] == "Sonarr"


@respx.mock
def test_radarr_system_status():
    respx.get(RADARR + "/api/v3/system/status").mock(
        return_value=httpx.Response(200, json={
            "version": "5.17.0.9456", "name": "Radarr",
            "uptime": "3h", "state": "running"}))
    with _radarr() as c:
        st = c.system_status()
    assert st["version"] == "5.17.0.9456"


# ---------------------------------------------------------------------------
# series / movies field mapping
# ---------------------------------------------------------------------------

@respx.mock
def test_sonarr_series_mapping():
    respx.get(SONARR + "/api/v3/series").mock(
        return_value=httpx.Response(200, json=[{
            "id": 1, "title": "Breaking Bad", "status": "ended",
            "titleSlug": "breaking-bad",
            "tvdbId": 81158, "tmdbId": 1396, "imdbId": "tt0903747",
            "nextAiring": None, "previousAiring": "2013-09-15T20:00:00Z",
            "monitored": True, "somethingElse": 42}]))
    with _sonarr() as c:
        rows = c.series()
    assert rows == [{
        "id": 1, "title": "Breaking Bad", "status": "ended",
        "titleSlug": "breaking-bad",
        "tvdbId": 81158, "tmdbId": 1396, "imdbId": "tt0903747",
        "nextAiring": None, "previousAiring": "2013-09-15T20:00:00Z",
        "monitored": True}]


@respx.mock
def test_radarr_movies_mapping():
    respx.get(RADARR + "/api/v3/movie").mock(
        return_value=httpx.Response(200, json=[{
            "id": 7, "title": "Dune: Part Two", "status": "released",
            "tmdbId": 693134, "imdbId": "tt15239678", "hasFile": True,
            "monitored": False, "inCinemas": "2024-03-05",
            "digitalRelease": "2024-05-14", "physicalRelease": "2024-04-16",
            "noise": 1}]))
    with _radarr() as c:
        rows = c.movies()
    assert rows == [{
        "id": 7, "title": "Dune: Part Two", "status": "released",
        "tmdbId": 693134, "imdbId": "tt15239678", "hasFile": True,
        "monitored": False, "inCinemas": "2024-03-05",
        "digitalRelease": "2024-05-14", "physicalRelease": "2024-04-16"}]


# ---------------------------------------------------------------------------
# calendar (start/end params)
# ---------------------------------------------------------------------------

@respx.mock
def test_sonarr_calendar_params():
    route = respx.get(SONARR + "/api/v3/calendar").mock(
        return_value=httpx.Response(200, json=[{"seriesTitle": "X"}]))
    with _sonarr() as c:
        rows = c.calendar("2025-01-01", "2025-12-31")
    assert rows == [{"seriesTitle": "X"}]
    assert route.calls.last.request.url.params["start"] == "2025-01-01"
    assert route.calls.last.request.url.params["end"] == "2025-12-31"


@respx.mock
def test_radarr_calendar_params():
    route = respx.get(RADARR + "/api/v3/calendar").mock(
        return_value=httpx.Response(200, json=[{"movieTitle": "Y"}]))
    with _radarr() as c:
        rows = c.calendar("2025-06-01")
    assert rows == [{"movieTitle": "Y"}]
    assert route.calls.last.request.url.params["start"] == "2025-06-01"
    assert "end" not in route.calls.last.request.url.params


# ---------------------------------------------------------------------------
# root_folders (S9g3: Coming Soon folder-overlap safety check)
# ---------------------------------------------------------------------------

@respx.mock
def test_sonarr_root_folders():
    respx.get(SONARR + "/api/v3/rootfolder").mock(
        return_value=httpx.Response(200, json=[{"id": 1, "path": "/tv"}]))
    with _sonarr() as c:
        rows = c.root_folders()
    assert rows == [{"id": 1, "path": "/tv"}]


@respx.mock
def test_radarr_root_folders():
    respx.get(RADARR + "/api/v3/rootfolder").mock(
        return_value=httpx.Response(200, json=[{"id": 1, "path": "/movies"}]))
    with _radarr() as c:
        rows = c.root_folders()
    assert rows == [{"id": 1, "path": "/movies"}]


# ---------------------------------------------------------------------------
# auth header + error handling
# ---------------------------------------------------------------------------

@respx.mock
def test_api_key_header_sent():
    route = respx.get(SONARR + "/api/v3/system/status").mock(
        return_value=httpx.Response(200, json={}))
    with _sonarr() as c:
        c.system_status()
    assert route.calls.last.request.headers["X-Api-Key"] == "SONARRKEY"


@respx.mock
def test_non_2xx_raises_arr_error():
    respx.get(RADARR + "/api/v3/movie").mock(
        return_value=httpx.Response(401, text="unauthorized"))
    with _radarr() as c:
        with pytest.raises(ArrError) as ei:
            c.movies()
    assert "401" in str(ei.value)


@respx.mock
def test_timeout_and_verify_ssl_applied():
    respx.get(SONARR + "/api/v3/series").mock(
        return_value=httpx.Response(200, json=[]))
    with _sonarr(timeout=7.5, verify_ssl=False) as c:
        assert c.series() == []


# ---------------------------------------------------------------------------
# metadata image writing -- the ONE write (operator-approved 2026-11-28)
# ---------------------------------------------------------------------------

def test_writes_are_pinned():
    """The approved writes and nothing else: _put only in set_image_writing,
    _post only in RadarrClient.rescan_movie / manual_import (S15) and add_movie /
    search_movie (Missing films, 2026-12-25), no other verb."""
    import finmeta.arr.base as base
    import finmeta.arr.radarr as radarr
    import finmeta.arr.sonarr as sonarr

    def callers(prim):
        return {(cls.__name__, n) for cls in (ArrClient, SonarrClient, RadarrClient)
                for n, v in vars(cls).items()
                if callable(v) and n != prim and f"self.{prim}(" in inspect.getsource(v)}

    assert callers("_put") == {("ArrClient", "set_image_writing")}
    assert callers("_post") == {("RadarrClient", "rescan_movie"),
                                ("RadarrClient", "manual_import"),
                                ("RadarrClient", "add_movie"),
                                ("RadarrClient", "search_movie")}
    for m in (base, sonarr, radarr):
        src = inspect.getsource(m)
        assert '"DELETE"' not in src and '"PATCH"' not in src
        assert src.count('request("PUT"') + src.count('request("POST"') == (2 if m is base else 0)


def _consumer(cid, enable, **values):
    return {"id": cid, "name": f"c{cid}", "enable": enable,
            "fields": [{"name": k, "value": v} for k, v in values.items()]}


@respx.mock
def test_sonarr_image_writing_off_touches_only_image_fields_of_enabled_consumers():
    kodi = _consumer(1, True, seriesMetadata=True, seriesImages=True,
                     seasonImages=False, episodeImages=True)
    off = _consumer(2, False, seriesImages=True)
    state = [kodi, off]
    respx.get(SONARR + "/api/v3/metadata").mock(
        side_effect=lambda req: httpx.Response(200, json=state))
    def _store(req):  # Sonarr keeps what it is sent
        state[0] = json.loads(req.content)
        return httpx.Response(202)
    put = respx.put(SONARR + "/api/v3/metadata/1").mock(side_effect=_store)
    with _sonarr() as c:
        assert c.image_writing() == {"enabled": True, "consumers": ["c1"]}
        out = c.set_image_writing(False)
    assert put.call_count == 1
    sent = {f["name"]: f["value"] for f in json.loads(put.calls[0].request.content)["fields"]}
    assert sent == {"seriesMetadata": True, "seriesImages": False,
                    "seasonImages": False, "episodeImages": False}
    assert out["enabled"] is False
    assert off["fields"][0]["value"] is True  # disabled consumer left alone


@respx.mock
def test_radarr_image_writing_no_put_when_already_off():
    respx.get(RADARR + "/api/v3/metadata").mock(return_value=httpx.Response(
        200, json=[_consumer(3, True, movieMetadata=True, movieImages=False)]))
    put = respx.put(RADARR + "/api/v3/metadata/3").mock(return_value=httpx.Response(202))
    with _radarr() as c:
        assert c.set_image_writing(False)["enabled"] is False
    assert put.call_count == 0
