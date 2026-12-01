"""2026-11-30: studio presets (TMDb production companies) and franchise collections."""
from unittest.mock import MagicMock

from finmeta.config import Config, ServerConfig
from finmeta.engine.collection_presets import KNOWN_PRESETS, STUDIO_PRESETS
from finmeta.engine.plan import ItemPlan
from finmeta.engine.plan_builder import _build_api_actions


def _cfg(*ids):
    return Config(dry_run=True, server=ServerConfig(url="http://x:8096"),
                  collection_presets=list(ids))


def _item(tid, iid, media="movie"):
    return ItemPlan(item_id=iid, item_name=iid, media_type=media, tmdb_id=tid)


def _tmdb(movies, shows=None):
    t = MagicMock()
    t.movie_details.side_effect = lambda tid, language=None: movies.get(tid, {})
    t.tv_details.side_effect = lambda tid, language=None: (shows or {}).get(tid, {})
    return t


def _acts(cfg, items, tmdb):
    return {a.name: a.add_ids for a in _build_api_actions(cfg, items, tmdb=tmdb, language="en")}


def test_catalog_ids_unique_and_studios_have_companies():
    assert len(KNOWN_PRESETS) == len({p.id for p in KNOWN_PRESETS.values()})
    assert all(p.company_ids and p.kind == "studio" for p in STUDIO_PRESETS)


def test_studio_matches_movies_and_shows_by_company_id():
    items = [_item(1, "mcu_movie"), _item(2, "other_movie"), _item(1, "marvel_show", "tvshow")]
    tmdb = _tmdb({1: {"production_companies": [{"id": 420}]},
                  2: {"production_companies": [{"id": 3}]}},
                 {1: {"production_companies": [{"id": 7505}]}})
    acts = _acts(_cfg("studio_marvel", "studio_pixar"), items, tmdb)
    assert acts["Marvel"] == ["mcu_movie", "marvel_show"]
    assert acts["Pixar"] == ["other_movie"]


def test_movie_and_show_with_same_tmdb_id_do_not_share_details():
    items = [_item(7, "movie7"), _item(7, "show7", "tvshow")]
    tmdb = _tmdb({7: {"production_companies": [{"id": 3}]}}, {7: {"production_companies": []}})
    assert _acts(_cfg("studio_pixar"), items, tmdb)["Pixar"] == ["movie7"]


def test_franchise_needs_two_movies_and_uses_tmdb_name():
    saga = {"id": 90001, "name": "The Example Saga Collection"}
    solo = {"id": 5, "name": "Lonely Collection"}
    items = [_item(1, "part1"), _item(2, "part2"), _item(3, "solo"), _item(4, "none")]
    tmdb = _tmdb({1: {"belongs_to_collection": saga}, 2: {"belongs_to_collection": saga},
                  3: {"belongs_to_collection": solo}, 4: {}})
    acts = _acts(_cfg("franchises"), items, tmdb)
    assert acts == {"The Example Saga Collection": ["part1", "part2"]}


def test_presets_off_means_no_studio_or_franchise_actions():
    tmdb = _tmdb({1: {"production_companies": [{"id": 420}],
                      "belongs_to_collection": {"id": 9, "name": "X"}}})
    assert _acts(_cfg(), [_item(1, "a"), _item(1, "b")], tmdb) == {}


def test_catalog_has_the_big_studios():
    assert len(STUDIO_PRESETS) >= 50
    ids = {p.id for p in STUDIO_PRESETS}
    assert {"studio_warner_bros", "studio_universal", "studio_paramount", "studio_disney",
            "studio_20th_century", "studio_lionsgate"} <= ids
    labels = [p.label for p in STUDIO_PRESETS]
    assert len(labels) == len(set(labels))  # labels are the Jellyfin collection names


def _show(iid, status, date=None):
    return ItemPlan(item_id=iid, item_name=iid, media_type="tvshow", tmdb_id=int(iid[1:]),
                    tv_status=status, tv_status_date=date)


def _days_ago(n):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc).date() - timedelta(days=n)).isoformat()


def test_tv_status_collections_follow_the_sonarr_status():
    cfg = _cfg("tv_coming_soon", "tv_currently_airing")
    items = [_show("s1", "new_season_soon", _days_ago(-60)),
             _show("s2", "upcoming_episode", _days_ago(-6)),    # next episode in 6 days
             _show("s3", "upcoming_finale", _days_ago(-21)),    # finale in exactly 3 weeks
             _show("s4", "upcoming_episode", _days_ago(-22)),   # gap longer than 3 weeks
             _show("s5", "upcoming_episode"),                   # no date known
             _show("s6", "season_finale_aired", _days_ago(2)), _show("s7", "ended"),
             _item(9, "m9")]
    acts = _acts(cfg, items, _tmdb({}))
    assert acts == {"Coming Soon": ["s1"], "Currently Airing": ["s2", "s3"]}


def test_retired_presets_delete_their_collections():
    acts = _acts(_cfg("tv_new_show", "tv_new_season"), [_show("s1", "returning")], _tmdb({}))
    assert acts == {"New Show": [], "New Season Added": []}


def test_tv_status_date_stays_out_of_the_plan_json():
    assert "tv_status_date" not in _show("s1", None, "2026-11-01").model_dump_json()


def test_tv_status_collections_untouched_when_no_status_is_known():
    # Sonarr down or not set up: no sync action, so the collection is not emptied/deleted.
    cfg = _cfg("tv_coming_soon")
    assert _acts(cfg, [_show("s1", None), _show("s2", None)], _tmdb({})) == {}
    # ...but a known status elsewhere means "nobody is coming soon" -> synced empty
    assert _acts(cfg, [_show("s1", "returning")], _tmdb({})) == {"Coming Soon": []}


def test_network_catalog_is_kometas_list_with_unique_ids():
    from finmeta.engine.collection_presets import NETWORK_GROUPS, NETWORK_PRESETS
    names = [n for g in NETWORK_GROUPS.values() for n in g]
    assert len(names) == len(set(names)) == len(NETWORK_PRESETS) >= 270
    assert {"The CW", "NRK1", "TV 2", "Netflix", "AMC"} <= set(names)
    assert all(KNOWN_PRESETS[p.id] is p and p.group for p in NETWORK_PRESETS)


def test_network_matches_shows_by_tmdb_network_name_with_logo():
    items = [_item(1, "cw_show", "tvshow"), _item(2, "old_name_show", "tvshow"),
             _item(3, "other_show", "tvshow"), _item(1, "movie_same_id")]
    tmdb = _tmdb({1: {}}, {1: {"networks": [{"name": "The CW", "logo_path": "/cw.png"}]},
                          2: {"networks": [{"name": "Apple TV+"}]},
                          3: {"networks": [{"name": "AMC"}]}})
    tmdb.image_base = "https://image.tmdb.org/t/p"
    acts = {a.name: a for a in _build_api_actions(
        _cfg("network_the_cw", "network_apple_tv"), items, tmdb=tmdb, language="en")}
    assert acts["The CW"].add_ids == ["cw_show"]
    # 2026-12-01 (operator): Kometa's network logo, the one the Collections preview shows.
    assert acts["The CW"].poster_logo_url == ("https://raw.githubusercontent.com/Kometa-Team/"
                                              "Default-Images/master/network/logos/The%20CW.png")
    assert acts["Apple TV"].add_ids == ["old_name_show"]  # former name still matches


def test_same_named_studio_and_network_become_one_collection():
    items = [_item(1, "hbo_film"), _item(2, "hbo_show", "tvshow")]
    tmdb = _tmdb({1: {"production_companies": [{"id": 3268}]}},
                 {2: {"networks": [{"name": "HBO"}]}})
    acts = [a for a in _build_api_actions(_cfg("studio_hbo", "network_hbo"), items,
                                          tmdb=tmdb, language="en") if a.name == "HBO"]
    assert len(acts) == 1 and acts[0].add_ids == ["hbo_film", "hbo_show"]


def test_streamer_studio_joins_the_network_collection_and_old_name_is_removed():
    items = [_item(1, "amazon_film"), _item(2, "prime_show", "tvshow")]
    tmdb = _tmdb({1: {"production_companies": [{"id": 20580}]}},
                 {2: {"networks": [{"name": "Prime Video"}]}})
    acts = {a.name: a for a in _build_api_actions(
        _cfg("studio_amazon", "network_prime_video", "studio_apple"), items, tmdb=tmdb, language="en")}
    assert acts["Prime Video"].add_ids == ["amazon_film", "prime_show"]
    assert acts["Amazon Studios"].add_ids == [] and acts["Apple Studios"].add_ids == []
    assert "Apple TV" in acts


def test_shared_name_keeps_the_networks_kometa_poster():
    tmdb = _tmdb({}, {})
    cfg = Config(dry_run=True, server=ServerConfig(url="http://x:8096"), collection_posters="kometa",
                 collection_presets=["network_prime_video", "studio_amazon"])
    a = next(x for x in _build_api_actions(cfg, [], tmdb=tmdb, language="en") if x.name == "Prime Video")
    assert a.poster_kometa_url.endswith("network/color/Prime%20Video.jpg")


def test_old_streamer_studio_id_is_the_network_preset_with_studio_titles():
    from finmeta.engine.collection_presets import PRESET_ALIASES, STUDIO_PRESETS
    assert not {"studio_netflix", "studio_hbo", "studio_amazon", "studio_apple"} & {
        p.id for p in STUDIO_PRESETS}
    assert all(KNOWN_PRESETS[v].kind == "network" for v in PRESET_ALIASES.values())
    items = [_item(1, "netflix_film"), _item(2, "netflix_show", "tvshow"), _item(3, "other")]
    tmdb = _tmdb({1: {"production_companies": [{"id": 178464}]}, 3: {}},
                 {2: {"networks": [{"name": "Netflix"}]}})
    acts = _acts(_cfg("studio_netflix"), items, tmdb)  # an old config still listing the studio
    assert acts == {"Netflix": ["netflix_film", "netflix_show"]}


def test_unticked_preset_deletes_only_its_finmeta_owned_collection():
    from finmeta.engine.collection_presets import SEASONAL_CALENDAR
    holiday = SEASONAL_CALENDAR[0].label
    items = [_item(1, "pixar_movie")]
    tmdb = _tmdb({1: {"production_companies": [{"id": 3}]}})
    managed = {"Marvel", "Pixar", holiday, "My Own Picks"}
    acts = {a.name: a.add_ids for a in _build_api_actions(
        _cfg("studio_pixar"), items, tmdb=tmdb, language="en", managed_names=managed)}
    # Marvel + the holiday were unticked -> emptied (deleted); Pixar still ticked;
    # "My Own Picks" is no preset, so it is left alone.
    assert acts == {"Pixar": ["pixar_movie"], "Marvel": [], holiday: []}
    scoped = _build_api_actions(_cfg(), items, tmdb=tmdb, language="en",
                                library_name="Movies", managed_names=managed)
    assert scoped == []  # a one-library run never deletes


def test_managed_collection_names_are_the_registry_ids_in_jellyfin(tmp_path):
    from finmeta.engine import managed_collections
    from finmeta.engine.plan_builder import _managed_collection_names
    managed_collections.update(tmp_path, add=["a"])
    jf = MagicMock()
    jf.get_collections.return_value = [MagicMock(id="a", name="x"), MagicMock(id="b")]
    jf.get_collections.return_value[0].name = "Marvel"
    assert _managed_collection_names(jf, tmp_path) == {"Marvel"}
    jf.get_collections.side_effect = RuntimeError("down")
    assert _managed_collection_names(jf, tmp_path) == set()
    assert _managed_collection_names(jf, None) == set()
