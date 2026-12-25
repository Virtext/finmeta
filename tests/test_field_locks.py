"""2.4: metadata field locks, Finmeta-side only.

A locked field keeps the value the server showed when it was locked; Finmeta's
own NFO writes that value instead of TMDb's. Jellyfin's LockData/LockedFields
are never touched (a whole-item lock broke new episodes on 2026-11-21).
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from finmeta.api.overrides import OverrideStore, field_locks_for
from finmeta.engine import executor, plan_builder
from finmeta.engine.nfo import movie_nfo, tvshow_nfo
from finmeta.engine.plan import ItemPlan
from finmeta.jellyfin_client.types import Item
from tests.test_api import _new_context

TMDB_MOVIE = {"title": "Source Title", "original_title": "Source Original",
              "release_date": "2001-02-03", "overview": "Source plot.",
              "genres": [{"name": "Drama"}], "runtime": 101,
              "release_dates": {"results": [{"iso_3166_1": "US",
                                             "release_dates": [{"certification": "R"}]}]}}
FIELDS = ["title", "originaltitle", "sorttitle", "year", "premiered", "plot",
          "runtime", "mpaa", "genres"]


def _tags(nfo: bytes):
    root = ET.fromstring(nfo)
    return {c.tag: [e.text for e in root.findall(c.tag)] for c in root}


def test_unlocked_nfo_is_unchanged():
    assert movie_nfo(TMDB_MOVIE, 7, FIELDS) == movie_nfo(TMDB_MOVIE, 7, FIELDS, locked={})


def test_locked_fields_replace_source_values():
    locked = {"title": "My Title", "genres": ["Comedy", "Family"], "premiered": "1999-12-31",
              "plot": "My plot.", "mpaa": "GB-12", "originaltitle": "Mon Titre"}
    t = _tags(movie_nfo(TMDB_MOVIE, 7, FIELDS, locked=locked))
    assert t["title"] == ["My Title"] and t["sorttitle"] == ["My Title"]
    assert t["originaltitle"] == ["Mon Titre"]
    assert t["genre"] == ["Comedy", "Family"]
    assert t["premiered"] == ["1999-12-31"] and t["year"] == ["1999"]
    assert t["plot"] == ["My plot."] and t["mpaa"] == ["GB-12"]
    assert t["runtime"] == ["101"]              # not lockable: still from the source
    assert t["lockdata"] == ["true"]            # movie.nfo unchanged otherwise (operator choice B)


def test_partial_lock_keeps_other_fields_from_source():
    t = _tags(movie_nfo(TMDB_MOVIE, 7, FIELDS, locked={"plot": "Kept."}))
    assert t["plot"] == ["Kept."] and t["title"] == ["Source Title"] and t["mpaa"] == ["R"]


def test_tvshow_lock_and_no_lockdata_added():
    nfo = tvshow_nfo({"name": "Src", "first_air_date": "2010-01-01"}, 9,
                     ["title", "premiered"], locked={"title": "Mine"})
    t = _tags(nfo)
    assert t["title"] == ["Mine"] and t["premiered"] == ["2010-01-01"]
    assert "lockdata" not in t


def test_store_roundtrip_and_backup_export(tmp_path):
    store = OverrideStore(tmp_path / "overrides.db")
    store.set_field_lock("i1", "genres", ["A", "B"])
    store.set_field_lock("i1", "title", "T")
    assert store.field_locks("i1") == {"genres": ["A", "B"], "title": "T"}
    assert {r["field"] for r in store.export_all()["field_locks"]} == {"genres", "title"}
    assert store.clear_field_lock("i1", "title") is True
    assert store.clear_field_lock("i1", "title") is False
    assert field_locks_for(tmp_path, "i1") == {"genres": ["A", "B"]}
    assert field_locks_for(tmp_path / "missing", "i1") == {}


def test_plan_and_apply_read_the_same_locks(tmp_path, tmp_config):
    """The planned NFO hash and the written NFO must agree, or every apply
    refuses the NFO as a hash mismatch."""
    OverrideStore(tmp_path / "overrides.db").set_field_lock("m1", "title", "Locked")
    assert plan_builder._field_locks("m1", tmp_path) == {"title": "Locked"}
    ctx = _new_context(tmp_config)
    tmdb = SimpleNamespace(movie_details=lambda tid, language=None: dict(TMDB_MOVIE))
    item = ItemPlan(item_id="m1", item_name="x", media_type="movie", tmdb_id=7)
    written = executor._nfo_bytes(item, ctx.config, tmdb, config_dir=tmp_path)
    assert _tags(written)["title"] == ["Locked"]


# --- API --------------------------------------------------------------------

class FakeJf:
    def __init__(self, **fields):
        self.item = Item(id="m1", name="Shown Title", type="Movie", **fields)

    def get_item(self, item_id):
        return self.item

    def close(self):
        pass


@pytest.fixture
def client(tmp_config):
    from fastapi.testclient import TestClient
    from finmeta.api.app import create_app
    ctx = _new_context(tmp_config)
    with TestClient(create_app(ctx)) as c:
        c.ctx = ctx
        yield c


def test_lock_route_freezes_current_server_value(client, monkeypatch):
    jf = FakeJf(genres=["Drama"], premiere_date="2001-02-03T00:00:00.0000000Z")
    monkeypatch.setattr(client.ctx, "make_jellyfin", lambda cfg=None: jf)
    calls = []
    monkeypatch.setattr(client.ctx, "invalidate_plans", lambda: calls.append(1))
    r = client.get("/api/items/m1/field-locks").json()
    assert r["current"]["title"] == "Shown Title" and r["current"]["premiered"] == "2001-02-03"
    assert r["locked"] == {}
    r = client.put("/api/items/m1/field-locks/premiered").json()
    assert r["locked"] == {"premiered": "2001-02-03"}
    client.put("/api/items/m1/field-locks/genres")
    jf.item.genres = ["Changed"]  # a later server change does not move the lock
    assert client.get("/api/items/m1/field-locks").json()["locked"]["genres"] == ["Drama"]
    r = client.delete("/api/items/m1/field-locks/premiered").json()
    assert r["locked"] == {"genres": ["Drama"]}
    assert len(calls) == 3  # every lock change drops the cached plans


def test_lock_route_refuses_unknown_and_empty(client, monkeypatch):
    monkeypatch.setattr(client.ctx, "make_jellyfin", lambda cfg=None: FakeJf())
    assert client.put("/api/items/m1/field-locks/runtime").status_code == 404
    r = client.put("/api/items/m1/field-locks/plot")
    assert r.status_code == 409 and "empty" in r.json()["detail"]


def test_lock_never_touches_the_server(client, monkeypatch):
    jf = FakeJf(overview="Text")
    jf.unlock_item = jf.refresh_item = lambda *a, **k: pytest.fail("server write")
    monkeypatch.setattr(client.ctx, "make_jellyfin", lambda cfg=None: jf)
    assert client.put("/api/items/m1/field-locks/plot").status_code == 200


def test_lock_with_a_value_of_your_own(client, monkeypatch):
    """The user (or the assistant's proposal the user accepted) corrects a field."""
    monkeypatch.setattr(client.ctx, "make_jellyfin", lambda cfg=None: FakeJf(official_rating="G"))
    put = lambda field, value: client.put(f"/api/items/m1/field-locks/{field}", json={"value": value})  # noqa: E731
    assert put("mpaa", " PG-13 ").json()["locked"] == {"mpaa": "PG-13"}
    assert put("genres", ["Drama", " Drama ", "Mystery"]).json()["locked"]["genres"] == ["Drama", "Mystery"]
    assert put("plot", "Was empty.").status_code == 200   # an empty field can be filled in


@pytest.mark.parametrize("field,value", [
    ("mpaa", ""), ("mpaa", ["G"]), ("genres", "Drama"), ("genres", []), ("genres", ["", "x"]),
    ("premiered", "1968"), ("premiered", "1968-13-01"), ("title", "a\x00b"), ("title", "x" * 5001)])
def test_a_value_the_nfo_cannot_hold_is_refused(client, monkeypatch, field, value):
    monkeypatch.setattr(client.ctx, "make_jellyfin", lambda cfg=None: FakeJf())
    assert client.put(f"/api/items/m1/field-locks/{field}", json={"value": value}).status_code == 422
    assert client.ctx.overrides.field_locks("m1") == {}
