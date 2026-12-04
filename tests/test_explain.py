"""2.4 "explain this title": the plan records why each image won and what the
overlay was drawn with (FileWrite.meta["why"] / ["overlay"])."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from finmeta.api.overrides import OverrideStore
from finmeta.config.models import (
    Config, LocalSource, Metadata, MovieArtwork, MovieLibrary, OverlaysConfig, OverlayStyle,
    ServerConfig, SourcesConfig,
)
from finmeta.engine.plan_builder import _build_movie_plan, _why
from finmeta.sources.candidate import Candidate
from tests.test_s9d5_artwork_lock import _fixture


class _FakeJfStreams:
    """Raw MediaStreams for one 1080p video stream."""

    def get_item_media_streams_raw(self, item_id):
        return [{"Index": 0, "Type": "Video", "Width": 1920, "Height": 1080, "Codec": "h264"}]


def _build(tmp_path, cfg, lib, mapper, item, match, sources, jf=None):
    return _build_movie_plan(item, match, cfg, lib, mapper, tmdb=None, jf=jf or MagicMock(),
                             sources=sources, language="en", lang_fallback=[None],
                             config_dir=tmp_path / "config")


def test_why_merges_candidate_and_reason():
    c = Candidate(kind="poster", source="tmdb", ref="http://x/p.jpg", lang="en",
                  width=1000, height=1500, score=7.5)
    assert _why(c, {"reason": "best_rated", "rank": 2, "of": 9}) == {
        "source": "tmdb", "lang": "en", "width": 1000, "height": 1500, "score": 7.5,
        "reason": "best_rated", "rank": 2, "of": 9}


def test_selected_images_say_preset_and_rank(tmp_path: Path):
    cfg, lib, mapper, item, match, sources, _ = _fixture(tmp_path)
    plan = _build(tmp_path, cfg, lib, mapper, item, match, sources)
    why = {f.kind: f.meta["why"] for f in plan.files}
    assert why["poster"]["source"] == "local"
    assert why["poster"]["reason"] == "best_rated"
    assert why["poster"]["rank"] == 1 and why["poster"]["of"] >= 1
    assert why["backdrop"]["reason"] == "best_rated"


def test_locked_and_overridden_images_say_so(tmp_path: Path):
    cfg, lib, mapper, item, match, sources, _ = _fixture(tmp_path)
    store = OverrideStore(tmp_path / "config" / "overrides.db")
    poster = str(tmp_path / "assets" / "155" / "poster.jpg")
    store.set_lock("mov155", "poster", poster, "x" * 64)
    store.set("mov155", "backdrop", str(tmp_path / "assets" / "155" / "backdrop.jpg"), "local")
    plan = _build(tmp_path, cfg, lib, mapper, item, match, sources)
    why = {f.kind: f.meta["why"] for f in plan.files}
    assert why["poster"]["reason"] == "locked"
    assert why["backdrop"]["reason"] == "override"


def test_overlaid_poster_records_elements_and_detected_values(tmp_path: Path):
    _, _, mapper, item, match, sources, _ = _fixture(tmp_path)
    cfg = Config(
        dry_run=True, server=ServerConfig(url="http://x:8096"),
        sources=SourcesConfig(local=LocalSource(enabled=True, path=str(tmp_path / "assets"))),
        libraries={"Movies": MovieLibrary(
            type="movies", metadata=Metadata(enabled=False),
            artwork=MovieArtwork(poster=True), overlays=["resolution"],
            overlay_profile="default")},
        overlays=OverlaysConfig(style=OverlayStyle(), profiles={"default": {"elements": ["resolution"]}}),
    )
    plan = _build(tmp_path, cfg, cfg.libraries["Movies"], mapper, item, match, sources,
                  jf=_FakeJfStreams())
    (poster,) = [f for f in plan.files if f.kind == "poster"]
    assert poster.meta["why"]["reason"] == "best_rated"
    ov = poster.meta["overlay"]
    assert ov["elements"] == ["resolution"]
    assert ov["detected"].get("resolution")          # 1920x1080 stream -> a resolution key
    assert all(isinstance(v, str) for v in ov["values"].values())
