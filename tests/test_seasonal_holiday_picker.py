"""2026-11-30: per-holiday picker (seasonal_disabled), new TMDb-keyword holidays,
year-wrapping New Year's window, Kometa's Halloween franchise ids."""
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from finmeta.config import Config, ServerConfig
from finmeta.engine.collection_presets import SEASONAL_CALENDAR, is_holiday_active_now
from finmeta.engine.plan import ItemPlan
from finmeta.engine.plan_builder import _build_api_actions


def _cfg(disabled=()):
    return Config(dry_run=True, server=ServerConfig(url="http://x:8096"),
                  collection_presets=["adaptive_seasonal"], seasonal_disabled=list(disabled))


def _item(tid, iid):
    return ItemPlan(item_id=iid, item_name=iid, media_type="movie", tmdb_id=tid)


def _tmdb(details, keywords=None):
    t = MagicMock()
    t.movie_details.side_effect = lambda tid, language=None: details.get(tid, {})
    t.movie_keywords.side_effect = lambda tid: (keywords or {}).get(tid, [])
    return t


def _d(m, d):
    return datetime(2026, m, d, tzinfo=timezone.utc)


def test_new_years_window_wraps_the_year():
    ny = next(h for h in SEASONAL_CALENDAR if h.id == "new_year")
    assert [is_holiday_active_now(ny, now=_d(m, d)) for m, d in
            [(12, 25), (12, 26), (12, 31), (1, 1), (1, 4), (1, 5)]] == \
        [False, True, True, True, True, False]


def test_calendar_ids_unique_and_ordered_by_start():
    ids = [h.id for h in SEASONAL_CALENDAR]
    assert len(ids) == len(set(ids))
    starts = [h.start for h in SEASONAL_CALENDAR if h.start <= h.end]
    assert starts == sorted(starts)


@patch("finmeta.engine.plan_builder.is_holiday_active_now", return_value=True)
def test_disabled_holiday_syncs_empty_so_its_collection_is_removed(_):
    items = [_item(1, "m1")]
    tmdb = _tmdb({1: {"genres": [{"name": "Horror"}]}},
                 {1: [{"name": "Easter"}]})
    on = {a.name: a.add_ids for a in _build_api_actions(_cfg(), items, tmdb=tmdb, language="en")}
    off = {a.name: a.add_ids for a in _build_api_actions(
        _cfg(["easter", "halloween"]), items, tmdb=tmdb, language="en")}
    assert on["Easter"] == ["m1"] and on["Halloween"] == ["m1"]
    assert off["Easter"] == [] and off["Halloween"] == []
    assert set(on) == set(off)  # still one sync action each


@patch("finmeta.engine.plan_builder.is_holiday_active_now",
       side_effect=lambda h: h.id == "halloween")
def test_halloween_adds_kometa_franchise_members_once(_):
    items = [_item(1, "ghost"), _item(2, "horror_in_franchise"), _item(23437, "elm2010"), _item(3, "other")]
    tmdb = _tmdb({
        1: {"genres": [{"name": "Comedy"}], "belongs_to_collection": {"id": 2980}},
        2: {"genres": [{"name": "Horror"}], "belongs_to_collection": {"id": 8581}},
        23437: {"genres": [{"name": "Drama"}]},
        3: {"genres": [{"name": "Comedy"}], "belongs_to_collection": {"id": 1}},
    })
    acts = {a.name: a.add_ids for a in _build_api_actions(_cfg(), items, tmdb=tmdb, language="en")}
    assert sorted(acts["Halloween"]) == ["elm2010", "ghost", "horror_in_franchise"]
