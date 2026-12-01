"""2026-11-30: collections-only run (no artwork/NFO work) + its schedule action."""
from unittest.mock import MagicMock, patch

from finmeta.api import run_service
from finmeta.api.scheduler import _build_jobs
from finmeta.config.models import (
    Config, Metadata, MovieArtwork, MovieLibrary, Schedule, ServerConfig,
)
from finmeta.engine import plan_builder
from finmeta.jellyfin_client.types import Item, Library


def _lib(enabled=True):
    return MovieLibrary(type="movies", enabled=enabled,
                        metadata=Metadata(enabled=False), artwork=MovieArtwork())


def _cfg(**kw):
    return Config(dry_run=False, server=ServerConfig(url="http://x:8096"),
                  libraries={"Movies": _lib(), "Off": _lib(enabled=False)},
                  collection_presets=["studio_pixar"], **kw)


def _jf():
    jf = MagicMock()
    jf.get_library.side_effect = lambda name: Library(item_id=f"lib-{name}", name=name, collection_type="movies")
    jf.iter_items.side_effect = lambda parent_id, **kw: {
        "lib-Movies": [Item(id="m1", name="A", type="Movie", provider_ids={"Tmdb": "1"}),
                       Item(id="m2", name="B", type="Movie", provider_ids={"Tmdb": "2"})],
        "lib-Off": [Item(id="m3", name="C", type="Movie", provider_ids={"Tmdb": "1"})],
    }[parent_id]
    return jf


def _tmdb():
    t = MagicMock(image_base="https://image.tmdb.org/t/p")
    t.movie_details.side_effect = lambda tid, language=None: (
        {"production_companies": [{"id": 3}]} if tid == 1 else {})
    t.company_details.return_value = {}
    return t


def test_collections_plan_has_only_collection_actions_and_skips_disabled_libraries():
    with patch.object(plan_builder, "match_item", side_effect=lambda it, *a, **k: MagicMock(
            tmdb_id=int(it.provider_ids["Tmdb"]), matched_by="provider_id")):
        plan = plan_builder.build_collections_plan(_cfg(), _jf(), _tmdb())
    assert plan.items == []  # nothing to write to disk
    (pixar,) = [a for a in plan.api_actions if a.name == "Pixar"]
    assert pixar.action == "sync" and pixar.add_ids == ["m1"]


def test_collections_plan_skips_sonarr_unless_a_status_collection_is_on():
    with patch.object(plan_builder, "build_sonarr_index") as idx:
        jf = _jf()
        jf.iter_items.side_effect = lambda parent_id, **kw: [Item(id="s1", name="S", type="Series")]
        plan_builder.build_collections_plan(_cfg(), jf, _tmdb())
    idx.assert_not_called()


def test_do_collections_applies_the_collections_plan(tmp_path):
    ctx = MagicMock(db_path=str(tmp_path / "jobs.db"), config_dir=tmp_path)
    ctx.redact.side_effect = lambda s: s
    cfg = _cfg()
    with patch.object(run_service, "build_collections_plan") as build, \
            patch.object(run_service, "apply_plan") as apply, \
            patch.object(run_service, "_write_plan_json", return_value=tmp_path / "p.json"):
        build.return_value = plan_builder.WritePlan(items=[], api_actions=[], unmatched=[])
        run_service._do_collections(ctx, "run-1", cfg)
    apply.assert_called_once()
    assert apply.call_args.args[0] is build.return_value


def test_collections_schedule_is_always_all_libraries():
    cfg = Config(dry_run=True, server=ServerConfig(url="http://x:8096"),
                 libraries={"Movies": _lib()},
                 schedules=[Schedule(cron="0 3 * * *", action="collections", libraries=["Movies"])])
    ctx = MagicMock(config=cfg)
    sched = MagicMock()
    _build_jobs(ctx, sched)
    _, kw = sched.add_job.call_args
    assert kw["args"][1:3] == ["collections", None]
    assert kw["id"] == "sched-0-all"
