"""Tests for overlay values and plan integration (SPEC §8, O7).

Covers: badge values and the "no stacking" guarantee that an overlaid poster
is always rendered from the original poster.
"""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

from _overlay_helpers import text_render
from finmeta.engine.badges import format_rating, overlay_values
from finmeta.engine.overlay import overlay_file_write


def make_poster(width: int = 500, height: int = 750,
                color=(40, 50, 90)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    ImageDraw_box(img)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def ImageDraw_box(img):
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, img.width, 120], fill=(110, 120, 160))
    return d


class TestOverlayValues:
    def test_rating(self):
        assert format_rating(7.83) == "\u2605 7.8"
        assert format_rating(None) is None

    def test_overlay_values_full(self):
        streams = [
            {"Type": "Video", "Width": 3840, "Height": 2160,
             "VideoRange": "PQ", "VideoRangeType": "HDR10"},
            {"Type": "Audio", "Codec": "truehd", "Channels": 8},
        ]
        v = overlay_values(streams, 8.1)
        assert v == {"resolution": "4K", "hdr": "HDR10", "audio": "TrueHD", "rating": "\u2605 8.1",
                     "status": None, "trending_rank": None, "network": None}

    def test_overlay_values_status_passthrough(self):
        """S9g1: status_label passes straight through (already-formatted by
        engine.tv_status.compute_tv_status)."""
        v = overlay_values([], None, status_label="NEW SEASON 12.11")
        assert v["status"] == "NEW SEASON 12.11"

    def test_overlay_values_trending_rank_formatted(self):
        """S9g2: trending_rank is formatted as "#<rank>"; 0/None -> no badge."""
        assert overlay_values([], None, trending_rank=3)["trending_rank"] == "#3"
        assert overlay_values([], None, trending_rank=None)["trending_rank"] is None

    def test_overlay_values_network_passthrough(self):
        """2026-10-23: network passes straight through (TMDb's own networks
        field, extracted by plan_builder._overlay_poster)."""
        assert overlay_values([], None, network="Netflix")["network"] == "Netflix"
        assert overlay_values([], None)["network"] is None


class TestOverlayFileWriteNoStack:
    """O7: an overlaid poster FileWrite is rendered from the original, so
    running twice does not stack badges."""

    def _build_fw(self, tmp_path: Path, config_dir: Path, candidate: bytes, ref: str):
        target = tmp_path / "media" / "Movies" / "M" / "poster.jpg"
        return overlay_file_write(
            target_path=target, candidate_bytes=candidate, candidate_ref=ref,
            render_fn=text_render("1080p 7.8"), config_dir=config_dir,
        )

    def test_first_run_uses_candidate(self, tmp_path: Path):
        cfg_dir = tmp_path / "config"
        candidate = make_poster()
        ref = str(tmp_path / "candidate.jpg")
        fw = self._build_fw(tmp_path, cfg_dir, candidate, ref)
        assert fw.source_ref == ref
        assert fw.content_sha256

    def test_rerun_uses_backup_no_stack(self, tmp_path: Path):
        from finmeta.engine.runs import backup
        cfg_dir = tmp_path / "config"
        candidate = make_poster()
        target = tmp_path / "media" / "Movies" / "M" / "poster.jpg"
        target.parent.mkdir(parents=True)
        target.write_bytes(candidate)
        # First render from candidate (no backup yet).
        fw1 = overlay_file_write(
            target_path=target, candidate_bytes=candidate,
            candidate_ref=str(tmp_path / "c.jpg"),
            render_fn=text_render("1080p"), config_dir=cfg_dir,
        )
        # A run backs up the on-disk original.
        backup("r1", target, config_dir=cfg_dir)
        # Re-render: must use the backup, giving an identical hash.
        fw2 = overlay_file_write(
            target_path=target, candidate_bytes=candidate,
            candidate_ref=str(tmp_path / "c.jpg"),
            render_fn=text_render("1080p"), config_dir=cfg_dir,
        )
        assert fw2.source_ref != fw1.source_ref
        assert fw2.content_sha256 == fw1.content_sha256


class TestPlanIntegration:
    """The plan builder emits an overlaid-poster FileWrite whose input is the
    original (backup if present, else the candidate) and that does not stack."""

    def _fixture(self, tmp_path: Path):
        from finmeta.config.models import (
            Config, LocalSource, ServerConfig, MovieLibrary, MovieArtwork, Metadata,
            OverlaysConfig, OverlayStyle, SourcesConfig,
        )
        from finmeta.engine.matching import MatchResult
        from finmeta.jellyfin_client.mappings import PathMapper
        from finmeta.jellyfin_client.types import Item

        media_root = tmp_path / "media"
        movie_dir = media_root / "Movies" / "Test Movie"
        movie_dir.mkdir(parents=True)
        (movie_dir / "m.mkv").write_bytes(b"video")

        assets = tmp_path / "assets"
        ad = assets / "155"
        ad.mkdir(parents=True)
        (ad / "poster.jpg").write_bytes(make_poster())
        candidate_bytes = (ad / "poster.jpg").read_bytes()

        class FakeJf:
            pass  # streams come from get_item_media_streams_raw; absent here -> none

        cfg = Config(
            dry_run=True,
            server=ServerConfig(url="http://x:8096"),
            # Matches the real `assets` dir LocalAssetSource(assets) reads from
            # above -- audit 2026-11-11 "A1"/"B5": candidate_ref.default_allowed_roots
            # checks a local candidate ref against cfg.sources.local.path.
            sources=SourcesConfig(local=LocalSource(enabled=True, path=str(assets))),
            libraries={"Movies": MovieLibrary(
                type="movies",
                metadata=Metadata(enabled=False),
                artwork=MovieArtwork(poster=True),
                overlays=["resolution", "hdr", "audio", "rating"],
                overlay_profile="default",
            )},
            overlays=OverlaysConfig(
                style=OverlayStyle(position="top_left", margin=20, font_size=30),
                profiles={"default": {"elements": ["resolution", "hdr", "audio", "rating"]}},
            ),
        )
        mapper = PathMapper.from_config([
            {"jellyfin": str(media_root), "local": str(media_root)},
        ])
        item = Item(id="mov155", name="Test Movie (2020)", type="Movie",
                    path=str(movie_dir / "m.mkv"), provider_ids={"Tmdb": "155"})
        match = MatchResult(item=item, tmdb_id=155, matched_by="provider_id")
        return cfg, mapper, item, match, FakeJf(), assets, candidate_bytes, movie_dir

    def test_overlaid_poster_filewrite(self, tmp_path: Path):
        from finmeta.engine.plan_builder import _build_movie_plan
        cfg, mapper, item, match, jf, assets, candidate, movie_dir = self._fixture(tmp_path)
        from finmeta.sources.local import LocalAssetSource
        sources = {"local": LocalAssetSource(assets)}
        lib = cfg.libraries["Movies"]
        plan = _build_movie_plan(item, match, cfg, lib, mapper, tmdb=None, jf=jf,
                                 sources=sources, language="en", lang_fallback=[None],
                                 config_dir=tmp_path / "config")
        poster = [f for f in plan.files if f.kind == "poster"]
        assert len(poster) == 1
        fw = poster[0]
        # Input is the chosen candidate (no backup yet); sha is of the overlaid bytes.
        assert fw.source_ref.endswith("155/poster.jpg")
        assert fw.content_sha256 != __import__("hashlib").sha256(candidate).hexdigest()
        assert fw.target_path == str(movie_dir / "poster.jpg")

    def test_no_stack_after_backup(self, tmp_path: Path):
        from finmeta.engine.plan_builder import _build_movie_plan
        from finmeta.engine.runs import backup
        from finmeta.sources.local import LocalAssetSource
        cfg, mapper, item, match, jf, assets, candidate, movie_dir = self._fixture(tmp_path)
        sources = {"local": LocalAssetSource(assets)}
        lib = cfg.libraries["Movies"]
        cfg_dir = tmp_path / "config"

        plan1 = _build_movie_plan(item, match, cfg, lib, mapper, tmdb=None, jf=jf,
                                  sources=sources, language="en", lang_fallback=[None],
                                  config_dir=cfg_dir)
        sha1 = [f for f in plan1.files if f.kind == "poster"][0].content_sha256

        # A prior run backed up the on-disk original poster.
        target = movie_dir / "poster.jpg"
        target.write_bytes(candidate)
        backup("r1", target, config_dir=cfg_dir)

        plan2 = _build_movie_plan(item, match, cfg, lib, mapper, tmdb=None, jf=jf,
                                  sources=sources, language="en", lang_fallback=[None],
                                  config_dir=cfg_dir)
        fw2 = [f for f in plan2.files if f.kind == "poster"][0]
        assert fw2.source_ref.startswith(str(cfg_dir))
        assert fw2.content_sha256 == sha1
