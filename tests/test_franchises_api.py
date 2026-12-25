"""GET /api/franchises: which films of a series the library lacks. Read-only."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import respx

from finmeta.config.models import MediaAppsConfig
from finmeta.sources.cache import SqliteCache, cache_key
from finmeta.sources.tmdb import _clean, _details_request
from test_activity_api import _client, ctx_factory  # noqa: F401 -- fixture


def _seed(ctx, tid, coll):
    path, params = _details_request("movie", tid, ctx.config.language)
    SqliteCache(ctx.config_dir / "cache.db").set(
        cache_key(path, _clean(params)), {"id": tid, "belongs_to_collection": coll}, 3600)


def test_owned_films_are_grouped_by_series_without_asking_tmdb(ctx_factory, monkeypatch):  # noqa: F811
    ctx = ctx_factory()
    saga, solo = {"id": 7, "name": "Saga"}, {"id": 8, "name": "Another"}
    for tid, c in ((1, saga), (2, saga), (3, solo), (4, None)):
        _seed(ctx, tid, c)
    jf = MagicMock()
    jf.get_library.return_value = SimpleNamespace(item_id="lib")
    jf.iter_items.return_value = [SimpleNamespace(provider_ids={"Tmdb": str(i)}) for i in (1, 2, 3, 4, 5)]
    monkeypatch.setattr(ctx, "make_jellyfin", lambda *a, **k: jf)
    monkeypatch.setattr(ctx, "make_tmdb", MagicMock(side_effect=AssertionError("asked TMDb")))
    with _client(ctx) as client:
        body = client.get("/api/franchises").json()
    assert body == {"franchises": [{"id": 7, "name": "Saga", "owned": [1, 2]},
                                   {"id": 8, "name": "Another", "owned": [3]}],
                    "unknown": 1}          # film 5: no run has looked it up yet


def test_the_last_answer_and_known_film_lists_come_in_one_request(ctx_factory, monkeypatch):  # noqa: F811
    ctx = ctx_factory()
    _seed(ctx, 1, {"id": 7, "name": "Saga"})
    SqliteCache(ctx.config_dir / "cache.db").set(
        cache_key("/collection/7", _clean({"language": ctx.config.language})),
        {"parts": [{"id": 2, "title": "Two", "release_date": "2001-01-01"}]}, 3600)
    jf = MagicMock()
    jf.get_library.return_value = SimpleNamespace(item_id="lib")
    jf.iter_items.return_value = [SimpleNamespace(provider_ids={"Tmdb": "1"})]
    monkeypatch.setattr(ctx, "make_jellyfin", lambda *a, **k: jf)
    monkeypatch.setattr(ctx, "make_tmdb", MagicMock(side_effect=AssertionError("asked TMDb")))
    with _client(ctx) as client:
        first = client.get("/api/franchises?kept=1").json()
        assert first["franchises"][0]["films"] == [
            {"id": 2, "title": "Two", "release_date": "2001-01-01", "released": True}]
        assert "kept" not in first
        jf.iter_items.return_value = []  # the library changed
        assert client.get("/api/franchises?kept=1").json() == {**first, "kept": True}
        assert client.get("/api/franchises").json() == {"franchises": [], "unknown": 0}
        assert client.get("/api/franchises?kept=1").json()["franchises"] == []


def test_the_films_of_one_series(ctx_factory, monkeypatch):  # noqa: F811
    ctx = ctx_factory()
    tmdb = MagicMock()
    tmdb.__enter__.return_value = tmdb
    tmdb.collection_details.return_value = {"parts": [
        {"id": 2, "title": "Two", "release_date": "2001-01-01"},
        {"id": 9, "title": "Next", "release_date": ""},
        {"id": 1, "title": "One", "release_date": "1999-01-01"}]}
    monkeypatch.setattr(ctx, "make_tmdb", lambda *a, **k: tmdb)
    with _client(ctx) as client:
        assert client.get("/api/franchises/7").json() == {"films": [
            {"id": 1, "title": "One", "release_date": "1999-01-01", "released": True},
            {"id": 2, "title": "Two", "release_date": "2001-01-01", "released": True},
            {"id": 9, "title": "Next", "release_date": "", "released": False}]}
        tmdb.collection_details.side_effect = RuntimeError("503")
        assert client.get("/api/franchises/7").status_code == 502


def test_playlist_users(ctx_factory, monkeypatch):  # noqa: F811
    ctx = ctx_factory()
    jf = MagicMock()
    jf.get_users.return_value = {"bob": "2", "Ann": "1"}
    monkeypatch.setattr(ctx, "make_jellyfin", lambda *a, **k: jf)
    with _client(ctx) as client:
        assert client.get("/api/playlists/users").json() == {"users": ["Ann", "bob"]}


# -- missing films -> Radarr ----------------------------------------------------

RADARR = "http://radarr/api/v3"
FILM = {"radarr": "main", "tmdb_id": 9, "quality_profile_id": 4, "folder": "/movies"}


def _with_radarr(ctx_factory, dry_run=False):
    ctx = ctx_factory(dry_run=dry_run)
    ctx.secrets.set("radarr_main", "radarr-secret-key")
    ctx.config.media_apps = MediaAppsConfig(radarr=[
        {"name": "main", "url": "http://radarr", "api_key": "radarr_main"},
        {"name": "off", "url": "http://off", "api_key": "radarr_main", "enabled": False}])
    return ctx


@respx.mock
def test_radarr_choices_for_the_form(ctx_factory):  # noqa: F811
    ctx = _with_radarr(ctx_factory)
    respx.get(RADARR + "/qualityprofile").mock(return_value=httpx.Response(200, json=[{"id": 4, "name": "HD"}]))
    respx.get(RADARR + "/rootfolder").mock(return_value=httpx.Response(200, json=[{"id": 1, "path": "/movies"}]))
    films = respx.get(RADARR + "/movie").mock(return_value=httpx.Response(200, json=[{"id": 1, "tmdbId": 2}]))
    with _client(ctx) as client:
        assert client.get("/api/franchises/radarr").json() == {"dry_run": False, "radarrs": [
            {"name": "main", "profiles": [{"id": 4, "name": "HD"}], "folders": ["/movies"],
             "tmdb_ids": [2], "error": ""}]}
        films.mock(side_effect=httpx.ConnectError("refused radarr-secret-key"))
        r = client.get("/api/franchises/radarr")
    assert r.status_code == 200 and "refused" in r.json()["radarrs"][0]["error"]
    assert "radarr-secret-key" not in r.text


@respx.mock
def test_radarrs_last_answer_is_kept_and_learns_of_added_films(ctx_factory):  # noqa: F811
    ctx = _with_radarr(ctx_factory)
    respx.get(RADARR + "/qualityprofile").mock(return_value=httpx.Response(200, json=[{"id": 4, "name": "HD"}]))
    respx.get(RADARR + "/rootfolder").mock(return_value=httpx.Response(200, json=[{"id": 1, "path": "/movies"}]))
    respx.get(RADARR + "/movie", params={"tmdbId": 9}).mock(return_value=httpx.Response(200, json=[]))
    films = respx.get(RADARR + "/movie").mock(return_value=httpx.Response(200, json=[{"id": 1, "tmdbId": 2}]))
    respx.post(RADARR + "/movie").mock(return_value=httpx.Response(201, json={"id": 5}))
    with _client(ctx) as client:
        assert "kept" not in client.get("/api/franchises/radarr?kept=1").json()  # nothing kept yet: asked
        client.post("/api/franchises/radarr", json=FILM)
        films.mock(side_effect=httpx.ConnectError("down"))
        last = client.get("/api/franchises/radarr?kept=1").json()
        assert last["kept"] and last["radarrs"][0]["tmdb_ids"] == [2, 9] and not last["radarrs"][0]["error"]
        assert client.get("/api/franchises/radarr").json()["radarrs"][0]["error"]  # asked: says it is down
        assert client.get("/api/franchises/radarr?kept=1").json() == last          # and keeps the good answer


@respx.mock
def test_one_film_is_added_and_searched_for_only_when_asked(ctx_factory):  # noqa: F811
    ctx = _with_radarr(ctx_factory)
    have = respx.get(RADARR + "/movie", params={"tmdbId": 9}).mock(return_value=httpx.Response(200, json=[]))
    add = respx.post(RADARR + "/movie").mock(return_value=httpx.Response(201, json={"id": 1}))
    with _client(ctx) as client:
        assert client.post("/api/franchises/radarr", json=FILM).json() == {"added": True}
        assert json.loads(add.calls.last.request.content) == {
            "tmdbId": 9, "qualityProfileId": 4, "rootFolderPath": "/movies", "monitored": True,
            "minimumAvailability": "released", "tags": [], "addOptions": {"searchForMovie": False}}
        client.post("/api/franchises/radarr", json={**FILM, "search": True})
        assert json.loads(add.calls.last.request.content)["addOptions"] == {"searchForMovie": True}
        add.mock(return_value=httpx.Response(400))
        assert client.post("/api/franchises/radarr", json=FILM).status_code == 502
        have.mock(return_value=httpx.Response(200, json=[{"id": 1}]))  # Radarr has it already
        sent = add.call_count
        assert client.post("/api/franchises/radarr", json=FILM).json() == {"added": False}
        assert client.post("/api/franchises/radarr", json={**FILM, "radarr": "off"}).status_code == 404
        assert client.post("/api/franchises/radarr", json={**FILM, "tmdb_id": 0}).status_code == 422
    assert add.call_count == sent


@respx.mock
def test_a_film_radarr_lacks_the_file_of_is_searched_for_when_asked(ctx_factory):  # noqa: F811
    ctx = _with_radarr(ctx_factory)
    have = respx.get(RADARR + "/movie", params={"tmdbId": 9}).mock(
        return_value=httpx.Response(200, json=[{"id": 31, "hasFile": False}]))
    add = respx.post(RADARR + "/movie")
    search = respx.post(RADARR + "/command").mock(return_value=httpx.Response(201, json={"id": 1}))
    with _client(ctx) as client:
        assert client.post("/api/franchises/radarr", json=FILM).json() == {"added": False}
        assert not search.called                                     # search was not asked for
        assert client.post("/api/franchises/radarr", json={**FILM, "search": True}).json() == {
            "added": False, "searching": True}
        assert json.loads(search.calls.last.request.content) == {"name": "MoviesSearch", "movieIds": [31]}
        search.mock(return_value=httpx.Response(500))
        r = client.post("/api/franchises/radarr", json={**FILM, "search": True})
        assert r.status_code == 502 and "did not search for it" in r.json()["detail"]
        sent = search.call_count
        have.mock(return_value=httpx.Response(200, json=[{"id": 31, "hasFile": True}]))
        assert client.post("/api/franchises/radarr", json={**FILM, "search": True}).json() == {"added": False}
    assert search.call_count == sent and not add.called


@respx.mock
def test_what_radarr_has_downloaded_is_told_in_one_line(ctx_factory):  # noqa: F811
    ctx = _with_radarr(ctx_factory)
    respx.get(RADARR + "/qualityprofile").mock(return_value=httpx.Response(200, json=[]))
    respx.get(RADARR + "/rootfolder").mock(return_value=httpx.Response(200, json=[]))
    respx.get(RADARR + "/movie").mock(return_value=httpx.Response(200, json=[
        {"id": 1, "tmdbId": 2, "hasFile": True, "movieFile": {
            "size": 13314398618, "quality": {"quality": {"name": "Bluray-1080p"}},
            "mediaInfo": {"videoCodec": "x265", "videoDynamicRangeType": "HDR10", "audioCodec": "DTS",
                          "audioChannels": 5.1}}},
        {"id": 2, "tmdbId": 3, "hasFile": True, "movieFile": {"size": 0, "quality": None, "mediaInfo": None}},
        {"id": 3, "tmdbId": 4, "hasFile": False}]))
    with _client(ctx) as client:
        row = client.get("/api/franchises/radarr").json()["radarrs"][0]
    assert row["files"] == {"2": "Bluray-1080p · x265 · HDR10 · DTS 5.1 · 12.4 GB", "3": ""}
    assert row["tmdb_ids"] == [2, 3, 4]


@respx.mock
def test_dry_run_adds_nothing(ctx_factory):  # noqa: F811
    ctx = _with_radarr(ctx_factory, dry_run=True)
    with _client(ctx) as client:
        assert client.post("/api/franchises/radarr", json=FILM).status_code == 409
    assert not respx.calls
