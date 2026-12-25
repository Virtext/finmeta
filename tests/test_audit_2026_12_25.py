"""Bugs found in the audit of 2026-12-25 (one test each; no other home)."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from finmeta.api import AppContext, create_app
from finmeta.config.models import Config
from finmeta.engine import alerts, jobs, managed_collections, nfo, runs, scan_store
from finmeta.engine.matching import match_item
from finmeta.engine.plan_builder import build_collections_plan, build_plan
from finmeta.jellyfin_client.types import Item
from finmeta.sources.tmdb import TmdbError


# ---- matching ----
def _movie(**kw) -> Item:
    return Item(**{"id": "a", "name": "Heat", "type": "Movie", **kw})


def _tmdb(results_by_year):
    return SimpleNamespace(search_movies=lambda q, year=None, language=None: results_by_year.get(year, []))


def test_the_servers_own_year_settles_an_ambiguous_title():
    old, new = {"id": 1, "release_date": "1986-01-01"}, {"id": 2, "release_date": "1995-12-15"}
    tmdb = _tmdb({None: [old, new], 1995: [new]})
    assert match_item(_movie(production_year=1995), tmdb, "movie").tmdb_id == 2
    assert match_item(_movie(), tmdb, "movie").tmdb_id is None      # still never a guess


def test_a_tmdb_error_is_not_reported_as_no_match():
    def broken(*a, **k):
        raise TmdbError("HTTP 503")
    m = match_item(_movie(), SimpleNamespace(search_movies=broken), "movie")
    assert (m.tmdb_id, m.failed) == (None, True) and "503" in m.reason


# ---- libraries the server does not have / films sharing a folder ----
class _Jf:
    capabilities = {"collections", "playlists"}

    def __init__(self, libraries):
        self.libraries = libraries            # {name: [Item]}

    def get_library(self, name):
        return SimpleNamespace(name=name, item_id=name, locations=["/media"]) if name in self.libraries else None

    def get_libraries(self):
        return [self.get_library(n) for n in self.libraries]

    def iter_items(self, *, parent_id=None, **kw):
        return iter(self.libraries[parent_id])

    def get_item(self, item_id):
        return next(i for items in self.libraries.values() for i in items if i.id == item_id)

    def get_collections(self):
        return []


def _cfg(tmp_path, *names, **kw) -> Config:
    return Config(
        server={"url": "http://x"}, path_mappings=[{"jellyfin": "/media", "local": str(tmp_path)}],
        libraries={n: {"type": "movies", "enabled": True, "metadata": {"enabled": True},
                       "artwork": {"poster": False, "backdrop": False}} for n in names}, **kw)


def _details(tmdb_id, language=None):
    return {"id": tmdb_id, "title": f"Film {tmdb_id}", "release_date": "2001-01-01", "vote_average": 8.0}


@pytest.mark.parametrize("build", ["collections", "full"])
def test_a_library_missing_on_the_server_empties_no_collection(tmp_path, build):
    cfg = _cfg(tmp_path, "Movies", "Old name", collection_presets=["highest_rated_movies"],
               collections=[{"name": "Favs", "type": "list", "library": "Old name", "tmdb_ids": [1]}])
    jf = _Jf({"Movies": [_movie(name="Film 2", provider_ids={"Tmdb": "2"})]})
    tmdb = MagicMock(movie_details=_details)
    plan = (build_collections_plan(cfg, jf, tmdb, config_dir=tmp_path) if build == "collections"
            else build_plan(cfg, jf, tmdb, {}, config_dir=tmp_path))
    assert plan.api_actions == []
    assert ["Old name" in w.error for w in plan.provider_warnings] == [True]

    jf.libraries["Old name"] = [_movie(id="b", name="Film 1", provider_ids={"Tmdb": "1"})]
    plan = (build_collections_plan(cfg, jf, tmdb, config_dir=tmp_path) if build == "collections"
            else build_plan(cfg, jf, tmdb, {}, config_dir=tmp_path))
    assert ("Favs", "sync", ["b"]) in [(a.name, a.action, a.add_ids) for a in plan.api_actions]


@pytest.mark.parametrize("item_id", [None, "a"])
def test_two_films_in_one_folder_never_write_the_same_file(tmp_path, item_id):
    for name in ("Film 1.mkv", "Film 2.mkv", "Film 3/Film 3.mkv", "Film 3/Film 3 - 4K.mkv"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(b"x")
    jf = _Jf({"Movies": [
        _movie(id="a", name="Film 1", path="/media/Film 1.mkv", parent_id="Movies", provider_ids={"Tmdb": "1"}),
        _movie(id="b", name="Film 2", path="/media/Film 2.mkv", parent_id="Movies", provider_ids={"Tmdb": "2"}),
        _movie(id="c", name="Film 3", path="/media/Film 3/Film 3.mkv", provider_ids={"Tmdb": "3"}),
        _movie(id="d", name="Film 3", path="/media/Film 3/Film 3 - 4K.mkv", provider_ids={"Tmdb": "3"}),
    ]})
    plan = build_plan(_cfg(tmp_path, "Movies"), jf, MagicMock(movie_details=_details), {},
                      item_id=item_id, config_dir=tmp_path / "config")
    written = {ip.item_id: len(ip.files) for ip in plan.items}
    # Versions of one film share a folder on purpose.
    assert written == ({"a": 0} if item_id else {"a": 0, "b": 0, "c": 1, "d": 1})
    [warning] = plan.provider_warnings
    assert (warning.provider, warning.count) == ("folders", 2)


# ---- runs, undo and settings ----
@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("FINMETA_AUTH", "off")
    d = tmp_path / "config"
    d.mkdir()
    (d / "config.yml").write_text("dry_run: true\nserver:\n  url: http://fake\n")
    return AppContext(str(d / "config.yml"))


def test_a_run_cut_off_by_a_restart_can_be_retried(ctx):
    jobs.init_db(ctx.db_path)
    jobs.start_run(ctx.db_path, "run-1-a", action="scan", scope="lib:Movies")
    scan_store.start_scan(ctx.db_path, "run-1-a", library="Movies")
    with TestClient(create_app(ctx)) as c:
        [row] = c.get("/api/activity").json()["runs"]
        assert (row["status"], row["errors"]) == ("error", 1)
        assert scan_store.latest_scan(ctx.db_path)["status"] == "error"
        assert c.post("/api/activity/run-1-a/retry").status_code != 409


def test_a_partly_failed_run_rings_the_bell(ctx):
    jobs.init_db(ctx.db_path)
    jobs.start_run(ctx.db_path, "run-1-a", action="apply", scope="all")
    jobs.finish_run(ctx.db_path, "run-1-a", "partial", files_written=1)
    assert [a["title"] for a in alerts.listing(ctx.db_path)["items"]] == ["Run finished with errors"]


def _file(path, status="create"):
    return runs.RunFile(path=str(path), status=status)


def test_the_file_list_of_a_running_apply_is_not_final(tmp_path):
    """Another server asks while a run is still writing: it must see the rest later."""
    runs.record_file("run-1-a", _file("/m/a.jpg"), config_dir=tmp_path)
    assert set(runs._first_touch_index(tmp_path)) == {"/m/a.jpg"}
    runs.record_file("run-1-a", _file("/m/b.jpg"), config_dir=tmp_path)
    runs.record(runs.Manifest(run_id="run-1-a", files=[_file("/m/a.jpg"), _file("/m/b.jpg")]),
                config_dir=tmp_path, durable=False)
    assert set(runs._first_touch_index(tmp_path)) == {"/m/a.jpg", "/m/b.jpg"}


def test_an_interrupted_run_can_be_undone_from_its_notes(tmp_path):
    new = tmp_path / "poster.jpg"
    new.write_bytes(b"x")
    runs.record_file("run-1-a", _file(new), config_dir=tmp_path / "config")
    notes = tmp_path / "config" / "runs" / "run-1-a" / runs.JOURNAL
    with notes.open("a") as fh:
        fh.write('{"path": "/m/cut')             # the power went here
    assert runs.has_manifest("run-1-a", config_dir=tmp_path / "config")
    assert runs.undo("run-1-a", config_dir=tmp_path / "config").deleted == [str(new)]
    runs.record(runs.Manifest(run_id="run-1-a"), config_dir=tmp_path / "config")
    assert not notes.exists()


def test_backups_of_a_further_server_go_back_where_they_came_from(tmp_path):
    config_dir, poster = tmp_path / "config" / "servers" / "emby", tmp_path / "media" / "poster.jpg"
    for d in (config_dir, poster.parent):
        d.mkdir(parents=True)
    poster.write_bytes(b"original")
    runs.backup("run-1-a", poster, config_dir=config_dir)
    poster.write_bytes(b"ours")
    assert runs.undo("run-1-a", config_dir=config_dir).restored == [str(poster)]
    assert poster.read_bytes() == b"original"


def test_two_processes_never_write_at_once(tmp_path):
    fd = os.open(tmp_path, os.O_RDONLY)
    with runs.write_lock(tmp_path), pytest.raises(BlockingIOError):
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.close(fd)


def test_settings_that_could_not_be_saved_are_not_used(ctx, monkeypatch):
    from finmeta.api import state
    real = state.write_text_atomic

    def full_disk(path, text, **kw):
        if Path(path).name == "config.yml":
            raise OSError("No space left on device")
        return real(path, text, **kw)
    monkeypatch.setattr(state, "write_text_atomic", full_disk)
    with pytest.raises(OSError):
        ctx.put_config("dry_run: false\nserver:\n  url: http://fake\n")
    assert ctx.config.dry_run is True


@pytest.mark.parametrize("text", ["", "{half", "[]", '{"ids": 1}'])
def test_a_damaged_list_of_managed_collections_stops_nothing(tmp_path, text):
    (tmp_path / managed_collections.FILENAME).write_text(text)
    assert managed_collections.load(tmp_path) == set()
    assert managed_collections.update(tmp_path, add=["a"]) == {"a"}
    assert json.loads((tmp_path / managed_collections.FILENAME).read_text()) == {"ids": ["a"]}


def test_characters_xml_forbids_are_left_out_of_the_nfo():
    assert nfo._text("Line one\x0b\x00\ud800\nÆ 日本 😀") == "Line one\nÆ 日本 😀"


def test_nothing_uses_pillows_imagemath():
    """The reason CI's pip-audit may skip CVE-2026-137940 (see tests.yml)."""
    backend = Path(__file__).resolve().parents[1] / "backend"
    assert not [str(f) for f in backend.rglob("*.py") if "ImageMath" in f.read_text(encoding="utf-8")]
