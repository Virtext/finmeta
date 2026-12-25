"""GET /api/franchises: which films of a series the library lacks. Read-only."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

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
