"""2026-12-01: award collections (Oscars + Palme d'Or) from Wikidata winners."""
from unittest.mock import MagicMock, patch

import httpx
import pytest

from finmeta.config import Config, ServerConfig
from finmeta.engine.collection_presets import AWARD_PRESETS, KNOWN_PRESETS
from finmeta.engine.plan import ItemPlan
from finmeta.engine.plan_builder import _build_api_actions
from finmeta.sources.cache import SqliteCache
from finmeta.sources.wikidata_awards import award_winner_tmdb_ids


def _sparql_client(tmdb_ids, calls):
    def handler(req: httpx.Request):
        calls.append(req)
        rows = [{"tmdb": {"type": "literal", "value": v}} for v in tmdb_ids]
        return httpx.Response(200, json={"results": {"bindings": rows}})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_parses_ids_sends_neutral_agent_and_caches(tmp_path):
    calls = []
    cache = SqliteCache(tmp_path / "c.db")
    client = _sparql_client(["120", "13", "not-a-number"], calls)
    assert award_winner_tmdb_ids("Q102427", cache=cache, http_client=client) == {120, 13}
    assert award_winner_tmdb_ids("Q102427", cache=cache, http_client=client) == {120, 13}
    assert len(calls) == 1  # second call served from the cache
    req = calls[0]
    assert "wd:Q102427" in req.url.params["query"]
    assert "pq:P1686" in req.url.params["query"]  # person-held awards count for the film
    assert "finmeta" not in req.headers["user-agent"].lower()


def test_fetch_rejects_non_qid_and_raises_on_http_error():
    with pytest.raises(ValueError):
        award_winner_tmdb_ids("Q1 } ; DROP")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(httpx.HTTPStatusError):
        award_winner_tmdb_ids("Q179808", http_client=client)


def test_empty_answer_is_not_cached(tmp_path):
    cache = SqliteCache(tmp_path / "c.db")
    calls = []
    award_winner_tmdb_ids("Q179808", cache=cache, http_client=_sparql_client([], calls))
    award_winner_tmdb_ids("Q179808", cache=cache, http_client=_sparql_client([], calls))
    assert len(calls) == 2


def test_catalog_is_oscars_and_palme_dor():
    assert {p.id for p in AWARD_PRESETS} == {
        "award_oscar_picture", "award_oscar_director", "award_oscar_actor",
        "award_oscar_actress", "award_palme_dor"}
    assert all(p.award_qid and p.kind == "award" and KNOWN_PRESETS[p.id] is p for p in AWARD_PRESETS)


def _items():
    return [ItemPlan(item_id="winner", item_name="w", media_type="movie", tmdb_id=1),
            ItemPlan(item_id="other", item_name="o", media_type="movie", tmdb_id=2),
            ItemPlan(item_id="show", item_name="s", media_type="tvshow", tmdb_id=1)]


def _acts(*preset_ids, winners=None, error=None):
    cfg = Config(dry_run=True, server=ServerConfig(url="http://x:8096"),
                 collection_presets=list(preset_ids))
    fake = MagicMock(return_value=winners or set(), side_effect=error)
    with patch("finmeta.engine.plan_builder.award_winner_tmdb_ids", fake):
        acts = _build_api_actions(cfg, _items(), tmdb=MagicMock(), language="en")
    return {a.name: (a.action, a.add_ids) for a in acts}, fake


def test_award_preset_syncs_only_winning_movies():
    acts, fake = _acts("award_oscar_picture", winners={1})
    assert acts == {"Oscar Best Picture Winners": ("sync", ["winner"])}
    assert fake.call_args.args[0] == "Q102427"


def test_award_fetch_failure_leaves_collection_alone():
    acts, _ = _acts("award_palme_dor", error=httpx.ConnectError("down"))
    assert acts == {}


def test_awards_off_means_no_fetch():
    acts, fake = _acts()
    assert acts == {} and not fake.called
