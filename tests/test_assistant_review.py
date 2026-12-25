"""3.0: the assistant judges Health findings. It returns a list to approve and changes nothing itself."""
from __future__ import annotations

import json

import httpx
import pytest
import respx

from finmeta.engine import scan_store
from finmeta.engine.scan_store import Finding
from test_activity_api import _client, ctx_factory  # noqa: F401 -- fixture
from test_assistant import _answers, assistant, matcher, space  # noqa: F401 -- fixtures


def _scan(ctx, *findings):
    """The ids of the findings of a finished scan."""
    db = ctx.db_path
    scan_store.start_scan(db, "s", library=None, tier=1)
    scan_store.add_findings(db, "s", [Finding(**{
        "library": "Movies", "item_id": "m1", "item_name": "Space Film", "media_type": "movie",
        "severity": "warning", **f}) for f in findings])
    scan_store.finish_scan(db, "s", "ok")
    rows, _ = scan_store.list_findings(db, "s")
    by_code = {r["check_code"]: r["id"] for r in rows}
    return [by_code[f["check_code"]] for f in findings]


def _review(ctx, ids, scan="s"):
    with _client(ctx) as client:
        return client.post(f"/api/assistant/review/{scan}", json={"finding_ids": ids})


LOW = {"check_code": "artwork_quality.low_resolution.poster", "fix_kind": "candidate_picker",
       "detail": {"kind": "poster", "width": 900, "height": 1350, "floor": 1000, "file": "/tmp/secret/poster.jpg"}}
MISMATCH = {"check_code": "media.format_mismatch", "fix_kind": "none",
            "detail": {"aspect": "resolution", "claimed": "2160p", "detected": "1080p", "path": "/media/private/x.mkv"}}
YEAR = {"check_code": "metadata.year_mismatch", "fix_kind": "external",
        "detail": {"jellyfin_year": 1968, "tmdb_year": 2005, "tmdb_id": 62, "matched_by": "provider_id",
                   "note": "almost always means wrong"}}


@respx.mock
def test_each_finding_gets_a_judgement_and_nothing_is_changed(space):  # noqa: F811
    ids = _scan(space, LOW, MISMATCH)
    route = _answers({"findings": [{"nr": 1, "do": "ignore", "why": "Barely below.", "sure": True},
                                   {"nr": 2, "do": "advice", "why": "Get a better copy.", "sure": False}],
                      "wrong_match": None})
    r = _review(space, ids)
    assert r.status_code == 200, r.text
    got = r.json()["decisions"]
    assert [(d["finding_ids"], d["do"], d["why"], d["sure"]) for d in got] == [
        ([ids[0]], "ignore", "Barely below.", True), ([ids[1]], "advice", "Get a better copy.", False)]
    assert scan_store.count_ignores(space.db_path) == 0
    assert {c.request.method for c in respx.calls if c.request.url.host == "jf"} == {"GET"}
    sent = route.calls.last.request.content.decode()
    assert "2160p" in sent and "Space Film (1968)" in sent
    assert "/media" not in sent and "/tmp" not in sent and "private" not in sent and "secret" not in sent


@respx.mock
@pytest.mark.parametrize("bad", [
    [{"nr": 1, "do": "delete", "why": "x"}], [{"nr": 1, "do": "fix", "why": "x"}],       # no such action; no fix exists
    [{"nr": 7, "do": "ignore", "why": "x"}], [], "ignore all"])
def test_a_judgement_finmeta_does_not_allow_goes_back_and_then_fails(space, bad):  # noqa: F811
    ids = _scan(space, MISMATCH)
    route = _answers({"findings": bad}, {"findings": bad})
    assert _review(space, ids).status_code == 502 and route.call_count == 2


@respx.mock
def test_fix_is_allowed_where_finmeta_has_one(space):  # noqa: F811
    ids = _scan(space, LOW)
    _answers({"findings": [{"nr": 1, "do": "fix", "why": "Try another.", "sure": True}]})
    assert _review(space, ids).json()["decisions"][0]["do"] == "fix"


@respx.mock
def test_a_wrong_match_becomes_the_right_title(space):  # noqa: F811
    ids = _scan(space, YEAR)
    _answers({"titles": ["Right Film"]}, {"tmdb_id": 22, "why": "Same name as the folder."})
    [d] = _review(space, ids).json()["decisions"]
    assert (d["do"], d["item_id"], d["match"]["tmdb_id"], d["finding_ids"]) == ("match", "m1", 22, ids)
    assert space.overrides.id_fixes() == {}


@respx.mock
def test_a_match_that_is_right_after_all_is_a_finding_to_hide(space):  # noqa: F811
    ids = _scan(space, YEAR)
    _answers({"titles": ["Right Film"]}, {"tmdb_id": 62, "why": "It is the restored version."})
    [d] = _review(space, ids).json()["decisions"]
    assert d["do"] == "ignore" and "restored" in d["why"] and d["match"] is None


@respx.mock
def test_no_clear_title_is_left_to_the_user(space):  # noqa: F811
    ids = _scan(space, YEAR)
    _answers({"titles": ["Right Film"]}, {"tmdb_id": None, "why": "None fits."})
    [d] = _review(space, ids).json()["decisions"]
    assert d["do"] == "advice" and "Fix match" in d["why"]


@respx.mock
def test_two_films_with_one_id_where_one_is_matched_wrong(space):  # noqa: F811
    other = {**space.space_dto, "Id": "m2", "Name": "Space Film", "Path": "/media/private/Rgt Flm (1999)/r.mkv"}
    respx.get("http://jf/Items/m2").mock(return_value=httpx.Response(200, json=other))
    ids = _scan(space, {"check_code": "duplicates.same_provider_id", "fix_kind": "none", "detail": {
        "provider": "Tmdb", "provider_id": "62", "count": 2, "members": [
            {"item_id": "m1", "name": "Space Film", "path": "/media/private/a.mkv"},
            {"item_id": "m2", "name": "Space Film", "path": "/media/private/b.mkv"}]}})
    route = _answers({"findings": [{"nr": 1, "do": "advice", "why": "Two films."}], "wrong_match": 2},
                     {"titles": ["Right Film"]}, {"tmdb_id": 22, "why": "The folder says so."})
    [d] = _review(space, ids).json()["decisions"]
    assert (d["do"], d["item_id"], d["match"]["tmdb_id"]) == ("match", "m2", 22)
    assert "Rgt Flm (1999)" in route.calls[0].request.content.decode()


@respx.mock
@pytest.mark.parametrize("picked", [None, 62])
def test_a_wrong_match_without_a_clear_title_is_never_hidden(space, picked):  # noqa: F811
    other = {**space.space_dto, "Id": "m2"}
    respx.get("http://jf/Items/m2").mock(return_value=httpx.Response(200, json=other))
    ids = _scan(space, {"check_code": "duplicates.same_provider_id", "fix_kind": "none", "detail": {
        "count": 2, "members": [{"item_id": "m1"}, {"item_id": "m2"}]}})
    _answers({"findings": [{"nr": 1, "do": "ignore", "why": "Two films."}], "wrong_match": 2},
             {"titles": ["Right Film"]}, {"tmdb_id": picked, "why": "Hard to say."})
    [d] = _review(space, ids).json()["decisions"]
    assert (d["do"], d["item_id"], d["finding_ids"]) == ("advice", "m2", ids)


@respx.mock
def test_a_wrong_match_is_only_looked_for_among_duplicates(space):  # noqa: F811
    ids = _scan(space, MISMATCH)
    _answers({"findings": [{"nr": 1, "do": "advice", "why": "Get a better copy."}], "wrong_match": 1})
    [d] = _review(space, ids).json()["decisions"]
    assert (d["do"], d["finding_ids"]) == ("advice", ids)


@respx.mock
def test_a_review_is_about_one_title_of_that_scan(space):  # noqa: F811
    ids = _scan(space, LOW, {**MISMATCH, "item_id": "m2"})
    assert _review(space, ids).status_code == 422
    assert _review(space, [999]).status_code == 404
    assert _review(space, ids[:1], scan="nope").status_code == 404
    assert _review(space, []).status_code == 422


@respx.mock
def test_the_review_needs_the_same_switch_as_other_titles(assistant):  # noqa: F811
    ids = _scan(assistant, LOW)
    r = _review(assistant, ids)
    assert r.status_code == 409 and "match suggestions" in r.text


def test_the_facts_about_a_finding_never_hold_a_path():
    from finmeta.engine.assistant import finding_facts
    facts = finding_facts({"check_code": "x.y", "severity": "info", "fix_kind": "none", "detail": {
        "path": "/a", "file": "/b", "folder": "/c", "samples": ["/d"], "sonarr": "http://10.0.0.1/e",
        "reread_nfo": "/f", "members": [{"path": "/g"}], "something_new": "/h", "count": 3}}, 1)
    assert "/" not in json.dumps(facts) and facts["count"] == 3
