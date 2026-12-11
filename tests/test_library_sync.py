"""2.5.2: the server's movie and TV libraries are added to config on their own.

A fresh install had `libraries: {}` and no way in the UI to add one, so the
Library page stayed empty. POST /api/libraries/sync adds every movie/TV
library the server has and config lacks, switched OFF, so nothing is written
until the user turns a library on. Same code path for Jellyfin, Emby and Silo
(all three report CollectionType movies/tvshows).
"""
from __future__ import annotations

import yaml
from fastapi.testclient import TestClient

from finmeta.api import create_app
from tests.test_s9d1_libraries_profiles_batch import FakeJf, _api_context


def _libs():
    return [
        {"Name": "Movies", "ItemId": "a", "CollectionType": "movies"},
        {"Name": "Films 4K", "ItemId": "b", "CollectionType": "movies"},
        {"Name": "Shows", "ItemId": "c", "CollectionType": "tvshows"},
        {"Name": "Music", "ItemId": "d", "CollectionType": "music"},
        {"Name": "Collections", "ItemId": "e", "CollectionType": "boxsets"},
        {"Name": "Playlists", "ItemId": "f", "CollectionType": "playlists"},
        {"Name": "Mixed", "ItemId": "g", "CollectionType": ""},
    ]


def test_sync_adds_new_movie_and_tv_libraries_switched_off(tmp_path, monkeypatch):
    ctx = _api_context(tmp_path, monkeypatch, FakeJf(_libs()))
    with TestClient(create_app(ctx)) as client:
        r = client.post("/api/libraries/sync")
        assert r.status_code == 200
        assert sorted(r.json()["added"]) == ["Films 4K", "Shows"]
        libs = {l["name"]: l for l in client.get("/api/libraries").json()["libraries"]}
    assert libs["Films 4K"]["type"] == "movies" and libs["Films 4K"]["enabled"] is False
    assert libs["Shows"]["type"] == "tvshows" and libs["Shows"]["enabled"] is False
    # Already configured: left exactly as it was.
    assert libs["Movies"]["enabled"] is True
    assert libs["Anime"]["enabled"] is False
    # Music, collections, playlists, mixed: never added.
    assert not {"Music", "Collections", "Playlists", "Mixed"} & set(libs)
    on_disk = yaml.safe_load((tmp_path / "config" / "config.yml").read_text())
    assert on_disk["libraries"]["Shows"] == {"type": "tvshows", "enabled": False}


def test_sync_twice_adds_nothing_and_does_not_rewrite(tmp_path, monkeypatch):
    ctx = _api_context(tmp_path, monkeypatch, FakeJf(_libs()))
    with TestClient(create_app(ctx)) as client:
        client.post("/api/libraries/sync")
        gen = ctx.gen
        r = client.post("/api/libraries/sync")
    assert r.json()["added"] == []
    assert ctx.gen == gen


def test_sync_keeps_a_library_the_user_switched_off(tmp_path, monkeypatch):
    ctx = _api_context(tmp_path, monkeypatch, FakeJf(_libs()))
    with TestClient(create_app(ctx)) as client:
        client.post("/api/libraries/sync")
        assert ctx.config.libraries["Anime"].enabled is False
        client.post("/api/libraries/sync")
    assert ctx.config.libraries["Anime"].enabled is False


class _Down(FakeJf):
    def get_libraries(self):
        raise ConnectionError("server unreachable")


def test_sync_with_server_down_is_not_an_error(tmp_path, monkeypatch):
    """Fresh install: no server set up yet. The page must still load."""
    ctx = _api_context(tmp_path, monkeypatch, _Down([]))
    with TestClient(create_app(ctx)) as client:
        r = client.post("/api/libraries/sync")
    assert r.status_code == 200
    assert r.json()["added"] == [] and r.json()["error"]
