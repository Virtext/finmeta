"""Per-item state keyed by TMDb id, not by the media server's item id.

Live 2026-12-04: Silo handed the same movie a new item id between two runs
(5839 of 8268 artwork files kept their path but changed item id), and the
switch from Jellyfin to Silo the day before changed every id. Artwork locks,
overrides, skips, field locks and reshuffle counters were keyed by that id,
so each new id lost its lock: the image was picked again, often differently,
and rewritten on every run.

``OverrideStore.register(item_id, media_type, tmdb_id)`` maps a server id to
the stable key ``tmdb:<media_type>:<id>``; every other store call resolves
through it, so callers keep passing whatever id the server gave them.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from finmeta.api.overrides import OverrideStore, register_from_plans
from finmeta.engine.plan_builder import _build_movie_plan

from tests.test_s9d5_artwork_lock import _fixture

SHA_A = "a" * 64
SHA_B = "b" * 64


def _store(tmp_path: Path) -> OverrideStore:
    return OverrideStore(tmp_path / "overrides.db")


class TestRegister:
    def test_unregistered_id_behaves_as_before(self, tmp_path):
        s = _store(tmp_path)
        s.set_lock("raw1", "poster", "u1", SHA_A)
        assert s.get_lock("raw1", "poster")["ref"] == "u1"

    def test_new_id_for_same_title_sees_the_lock(self, tmp_path):
        s = _store(tmp_path)
        s.register("old", "movie", 603)
        s.set_lock("old", "poster", "u1", SHA_A)
        s.register("new", "movie", 603)
        assert s.get_lock("new", "poster")["ref"] == "u1"
        assert s.key_for("new") == "tmdb:movie:603"

    def test_register_moves_every_kind_of_raw_state(self, tmp_path):
        s = _store(tmp_path)
        s.set_lock("old", "poster", "u1", SHA_A)
        s.set("old", "backdrop", "u2", "tmdb")
        s.set_skip("old", "logo")
        s.set_field_lock("old", "title", "T")
        s.increment_reshuffle("old", "poster")
        s.set_mismatch("old", "poster", SHA_B, 1.0)
        s.register("old", "movie", 603)
        s.register("new", "movie", 603)
        assert s.get_lock("new", "poster")["ref"] == "u1"
        assert s.get("new", "backdrop")["ref"] == "u2"
        assert s.skipped_kinds("new") == ["logo"]
        assert s.field_locks("new") == {"title": "T"}
        assert s.reshuffle_counts("new") == {"poster": 1}
        assert s.get_mismatch("new", "poster") == (SHA_B, 1.0)

    def test_merging_two_ids_keeps_the_newest_lock(self, tmp_path):
        s = _store(tmp_path)
        s.set_lock("a", "poster", "older", SHA_A)
        s.set_lock("b", "poster", "newer", SHA_B)  # written later = what is on disk
        s.register("a", "movie", 603)
        s.register("b", "movie", 603)
        assert s.get_lock("a", "poster")["ref"] == "newer"
        # and the other order gives the same answer
        s2 = OverrideStore(tmp_path / "o2.db")
        s2.set_lock("a", "poster", "older", SHA_A)
        s2.set_lock("b", "poster", "newer", SHA_B)
        s2.register("b", "movie", 603)
        s2.register("a", "movie", 603)
        assert s2.get_lock("b", "poster")["ref"] == "newer"

    def test_movie_and_show_with_same_tmdb_number_stay_apart(self, tmp_path):
        s = _store(tmp_path)
        s.register("m", "movie", 100)
        s.register("t", "tvshow", 100)
        s.set_lock("m", "poster", "movie", SHA_A)
        assert s.get_lock("t", "poster") is None

    def test_reused_id_follows_its_new_title(self, tmp_path):
        s = _store(tmp_path)
        s.register("x", "movie", 1)
        s.set_lock("x", "poster", "title-1", SHA_A)
        s.register("x", "movie", 2)  # the server gave id x to another title
        assert s.get_lock("x", "poster") is None
        s.register("y", "movie", 1)
        assert s.get_lock("y", "poster")["ref"] == "title-1"

    def test_batch_reads_are_keyed_by_the_callers_ids(self, tmp_path):
        s = _store(tmp_path)
        s.register("a", "movie", 603)
        s.set("a", "poster", "u1")
        s.set_skip("a", "overlay")
        s.register("b", "movie", 603)
        assert s.all_by_item(["b"]) == {"b": [{"item_id": "b", "kind": "poster",
                                               "ref": "u1", "source": None}]}
        assert s.skipped_by_item(["b"]) == {"b": ["overlay"]}
        assert s.locks_for_item("b") == {}

    def test_clear_poster_locks_resolves_ids(self, tmp_path):
        s = _store(tmp_path)
        s.register("a", "movie", 603)
        s.set_lock("a", "poster", "/config/x.jpg", SHA_A)
        s.register("b", "movie", 603)
        assert s.clear_poster_locks(["b"]) == 1
        assert s.get_lock("a", "poster") is None

    def test_no_tmdb_id_is_a_noop(self, tmp_path):
        s = _store(tmp_path)
        s.set_lock("a", "poster", "u", SHA_A)
        s.register("a", "movie", None)
        assert s.key_for("a") == "a"
        assert s.get_lock("a", "poster")["ref"] == "u"


def _write_plan(runs: Path, name: str, items):
    runs.mkdir(parents=True, exist_ok=True)
    (runs / f"plan-{name}.json").write_text(json.dumps({"items": [
        {"item_id": i, "media_type": mt, "tmdb_id": t, "files": []} for i, mt, t in items]}))


class TestRegisterFromPlans:
    def test_old_server_ids_are_moved_to_tmdb_keys(self, tmp_path):
        s = _store(tmp_path)
        s.set_lock("jf-old", "poster", "u1", SHA_A)
        s.set_lock("unknown", "poster", "u2", SHA_A)
        _write_plan(tmp_path / "runs", "1000-aa", [("jf-old", "movie", 603)])
        assert register_from_plans(tmp_path) == 1
        s.register("silo-new", "movie", 603)
        assert s.get_lock("silo-new", "poster")["ref"] == "u1"
        assert s.get_lock("unknown", "poster")["ref"] == "u2"  # untouched, still raw

    def test_latest_plan_decides_what_an_id_meant(self, tmp_path):
        s = _store(tmp_path)
        s.set_lock("x", "poster", "u1", SHA_A)
        _write_plan(tmp_path / "runs", "1000-aa", [("x", "movie", 1)])
        _write_plan(tmp_path / "runs", "2000-bb", [("x", "movie", 2)])
        register_from_plans(tmp_path)
        assert s.key_for("x") == "tmdb:movie:2"

    def test_runs_once(self, tmp_path):
        s = _store(tmp_path)
        s.set_lock("x", "poster", "u1", SHA_A)
        _write_plan(tmp_path / "runs", "1000-aa", [("x", "movie", 1)])
        assert register_from_plans(tmp_path) == 1
        s.set_lock("y", "poster", "u2", SHA_A)
        _write_plan(tmp_path / "runs", "2000-bb", [("y", "movie", 2)])
        assert register_from_plans(tmp_path) == 0
        assert s.key_for("y") == "y"

    def test_broken_plan_file_is_skipped(self, tmp_path):
        s = _store(tmp_path)
        s.set_lock("x", "poster", "u1", SHA_A)
        (tmp_path / "runs").mkdir()
        (tmp_path / "runs" / "plan-0500-zz.json").write_text("{not json")
        _write_plan(tmp_path / "runs", "1000-aa", [("x", "movie", 1)])
        assert register_from_plans(tmp_path) == 1


class TestPlanBuilderUsesStableKey:
    def test_lock_made_under_old_id_holds_for_new_id(self, tmp_path):
        """The live bug: same movie, new server id -> the poster lock still applies."""
        config_dir = tmp_path / "config"
        cfg, lib, mapper, item, match, sources, counting = _fixture(tmp_path)
        locked = str(tmp_path / "assets" / "155" / "poster.jpg")
        store = OverrideStore(config_dir / "overrides.db")
        store.register("jf-old-id", "movie", 155)
        store.set_lock("jf-old-id", "poster", locked, "x" * 64)
        assert item.id != "jf-old-id"
        plan_item = _build_movie_plan(
            item, match, cfg, lib, mapper, tmdb=None, jf=MagicMock(),
            sources=sources, language="en", lang_fallback=[None], config_dir=config_dir)
        queried = {k for call in counting.calls for k in call}
        assert "poster" not in queried
        assert {f.kind: f for f in plan_item.files}["poster"].source_ref == locked
        assert store.key_for(item.id) == "tmdb:movie:155"


class TestAudit20261205:
    def test_state_written_under_a_new_id_before_register_wins(self, tmp_path):
        # #10: Silo hands out a new id; the user re-picks / rotation bumps the
        # counter before the next plan registers it. That newer intent must win.
        s = _store(tmp_path)
        s.register("old", "movie", 603)
        s.set("old", "poster", "first-pick", "tmdb")
        s.set("new", "poster", "fresh-pick", "tmdb")
        s.increment_reshuffle("new", "poster")
        s.register("new", "movie", 603)
        assert s.get("new", "poster")["ref"] == "fresh-pick"
        assert s.reshuffle_counts("new") == {"poster": 1}

    def test_merge_import_of_pre_stable_key_rows_reaches_the_key(self, tmp_path):
        # #11: a bundle from before 2.4.3 keys rows by raw server ids that
        # item_keys already maps; the merge must move them onto the key.
        s = _store(tmp_path)
        s.register("srv1", "movie", 603)
        s.import_all({"overrides": [{"item_id": "srv1", "kind": "poster", "ref": "u9", "source": "tmdb"}]})
        assert s.get("srv1", "poster")["ref"] == "u9"
        assert s.get("srv-new", "poster") is None
        s.register("srv-new", "movie", 603)
        assert s.get("srv-new", "poster")["ref"] == "u9"

    def test_merge_import_keeps_a_newer_key_row(self, tmp_path):
        s = _store(tmp_path)
        s.register("srv1", "movie", 603)
        s.set("srv1", "poster", "made-after-backup", "tmdb")
        s.import_all({"overrides": [{"item_id": "srv1", "kind": "poster", "ref": "old", "source": "tmdb"}]})
        assert s.get("srv1", "poster")["ref"] == "made-after-backup"
