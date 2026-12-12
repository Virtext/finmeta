"""artwork.season_badges: badges on the current season's poster of a still-airing show.

2026-12-12 operator request: "Recently added" shows a new episode with its
SEASON's poster (Jellyfin preferParentPoster, Emby, Silo season_poster_url), so
it showed no badges. Opt-in, only the newest season, and the badges come off
an older season again when the show moves on.
"""
from __future__ import annotations

from pathlib import Path

from finmeta.engine.overlay import overlay_mark
from finmeta.engine.plan import WritePlan
from finmeta.engine.diff import annotate_status
from finmeta.engine.executor import apply_plan
from finmeta.engine.matching import MatchResult
from finmeta.engine.plan_builder import _build_tvshow_plan
from finmeta.sources.candidate import Candidate
from unittest.mock import MagicMock

from tests.test_season_posters import Show, _FakeJf, _poster_bytes


class _FakeTmdb:
    def __init__(self, assets: Path, status="Returning Series"):
        self.status = status
        self.season_file = assets / "220" / "tmdb-season.jpg"
        self.season_file.write_bytes(_poster_bytes((90, 90, 200)))

    def tv_details(self, tmdb_id, language=None):
        return {"status": self.status, "in_production": self.status == "Returning Series"}

    def season_images(self, tmdb_id, number, **kw):
        return [Candidate(kind="poster", source="tmdb", ref=str(self.season_file), lang=None,
                          score=1.0)]


class BadgedShow(Show):
    def __init__(self, tmp_path: Path, *, badges=True, status="Returning Series", **kw):
        super().__init__(tmp_path, **kw)
        self.cfg.libraries["Shows"].artwork.season_badges = badges
        self.tmdb = _FakeTmdb(tmp_path / "assets", status)

    def build(self):
        plan = WritePlan(items=[_build_tvshow_plan(
            self.item, MatchResult(item=self.item, tmdb_id=220, matched_by="provider_id"),
            self.cfg, self.cfg.libraries["Shows"], self.mapper, tmdb=self.tmdb, jf=self.jf,
            sources=self.sources, language="en", lang_fallback=[None],
            config_dir=self.config_dir, sonarr_index={})])
        return annotate_status(plan)

    def apply(self, run_id):
        jf = MagicMock()
        result = apply_plan(self.build(), run_id, self.cfg, jf, MagicMock(),
                            config_dir=self.config_dir, db_path=self.config_dir / "jobs.db",
                            poll_timeout=0.1)
        assert result.errors == []
        return [c.args[0] for c in jf.refresh_item.call_args_list]


def test_only_the_newest_season_of_an_airing_show_is_badged(tmp_path: Path):
    show = BadgedShow(tmp_path)
    [fw] = show.season_files(show.build())
    assert Path(fw.target_path) == show.dir / "season02-poster.jpg"
    assert fw.meta["badge_season"] == 2 and "season" not in fw.meta
    assert fw.meta["refresh_item_id"] == "s2"
    assert fw.source_ref == str(show.dir / "season02-poster.jpg")  # its own file is the base


def test_off_or_ended_writes_no_season_badge(tmp_path: Path):
    assert BadgedShow(tmp_path / "a", badges=False).season_files(
        BadgedShow(tmp_path / "a2", badges=False).build()) == []
    show = BadgedShow(tmp_path / "b", status="Ended")
    assert show.season_files(show.build()) == []


def test_season_without_a_file_gets_tmdbs_season_poster(tmp_path: Path):
    show = BadgedShow(tmp_path, season_files=())
    [fw] = show.season_files(show.build())
    assert fw.status == "create"
    assert fw.source_ref == str(show.tmdb.season_file)


def test_apply_badges_once_and_a_rerun_changes_nothing(tmp_path: Path):
    show = BadgedShow(tmp_path)
    target = show.dir / "season02-poster.jpg"
    refreshed = show.apply("run-100-aaaaaa")
    assert overlay_mark(target) is not None
    assert "s2" in refreshed
    [fw] = show.season_files(show.build())
    assert fw.status == "unchanged", "the badges must not stack on a re-run"


def test_next_season_moves_the_badge_and_restores_the_old_one(tmp_path: Path):
    show = BadgedShow(tmp_path)
    old = show.dir / "season02-poster.jpg"
    original = old.read_bytes()
    show.apply("run-100-aaaaaa")
    assert overlay_mark(old) is not None

    show.jf = _FakeJf(seasons=(0, 1, 2, 3))
    files = show.season_files(show.build())
    assert sorted(Path(f.target_path).name for f in files) == [
        "season02-poster.jpg", "season03-poster.jpg"]
    refreshed = show.apply("run-200-bbbbbb")
    assert old.read_bytes() == original
    assert overlay_mark(show.dir / "season03-poster.jpg") is not None
    assert {"s2", "s3"} <= set(refreshed)
    assert [f.status for f in show.season_files(show.build())] == ["unchanged"]


def test_a_file_finmeta_created_gets_its_clean_base_when_the_show_ends(tmp_path: Path):
    show = BadgedShow(tmp_path, season_files=())
    target = show.dir / "season02-poster.jpg"
    show.apply("run-100-aaaaaa")
    assert overlay_mark(target) is not None

    show.tmdb.status = "Ended"
    show.apply("run-200-bbbbbb")
    assert target.read_bytes() == show.tmdb.season_file.read_bytes()
    assert show.season_files(show.build()) == [], "nothing left to undo"


def test_turning_it_off_restores_the_original(tmp_path: Path):
    show = BadgedShow(tmp_path)
    target = show.dir / "season02-poster.jpg"
    original = target.read_bytes()
    show.apply("run-100-aaaaaa")
    show.cfg.libraries["Shows"].artwork.season_badges = False
    show.apply("run-200-bbbbbb")
    assert target.read_bytes() == original


def test_a_pick_for_the_current_season_is_badged_instead_of_written_plain(tmp_path: Path):
    show = BadgedShow(tmp_path)
    show.pick(2)
    [fw] = show.season_files(show.build())
    assert fw.meta["badge_season"] == 2
    assert fw.source_ref == str(show.pick_file)
