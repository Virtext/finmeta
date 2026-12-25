"""2.8: health score, fixing a wrong match, before and after in a plan."""
from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest
import respx

from finmeta.engine import scan_store
from finmeta.engine.matching import match_item
from finmeta.engine.plan import FileWrite, ItemPlan, WritePlan
from finmeta.engine.scan_store import Finding
from finmeta.engine.scanner import check_metadata_fields, check_metadata_match
from finmeta.jellyfin_client.client import JellyfinClient
from test_activity_api import _client, ctx_factory  # noqa: F401 -- fixture


# -- score --------------------------------------------------------------------

def _f(item, code, severity="warning", fix="apply_item", **detail):
    return Finding(library="Movies", item_id=item, item_name=item or "", media_type="movie",
                   check_code=code, severity=severity, fix_kind=fix, detail=detail)


def _scan(db, sid, findings, *, items=10, tier=1, library=None, status="ok"):
    scan_store.start_scan(db, sid, library=library, tier=tier)
    scan_store.add_findings(db, sid, findings)
    scan_store.bump_items_scanned(db, sid, items)
    scan_store.finish_scan(db, sid, status)


def test_score_counts_each_title_once_by_its_worst_finding(tmp_path):
    db = tmp_path / "jobs.db"
    _scan(db, "s1", [_f("a", "artwork.missing.poster"), _f("a", "metadata.missing_year"),
                     _f("b", "metadata.tmdb_unmatched", "error", "external"),
                     _f("c", "media.low_resolution", "info", "none")])
    h = scan_store.scan_health(db, "s1")
    assert h["score"] == 85 and h["previous"] is None     # a: half a title, b: a whole one, c: nothing
    # a's half title is split between its two problems, so neither hides the other.
    assert [(x["check"], x["count"], x["points"], x["fixable"]) for x in h["first"]] == [
        ("metadata.tmdb_unmatched", 1, 10.0, 0),
        ("artwork.missing.poster", 1, 2.5, 1), ("metadata.missing_year", 1, 2.5, 1)]


def test_many_titles_with_two_problems_come_before_one_title_with_one(tmp_path):
    db = tmp_path / "jobs.db"
    _scan(db, "s", [_f(str(i), c) for i in range(8) for c in ("artwork.low.poster", "artwork.low.backdrop")]
          + [_f("x", "metadata.missing_year")])
    assert [x["check"] for x in scan_store.scan_health(db, "s")["first"]] == [
        "artwork.low.backdrop", "artwork.low.poster", "metadata.missing_year"]


def test_score_compares_with_the_last_scan_of_the_same_kind(tmp_path):
    db = tmp_path / "jobs.db"
    _scan(db, "s1", [_f(x, "artwork.missing.poster", "error") for x in "abc"])
    _scan(db, "s2", [], tier=2)
    _scan(db, "s3", [], library="Movies")
    _scan(db, "s4", [_f("a", "artwork.missing.poster", "error")])
    assert scan_store.scan_health(db, "s4")["previous"] == 70
    assert scan_store.scan_health(db, "s4")["score"] == 90


def test_score_edge_cases(tmp_path):
    db = tmp_path / "jobs.db"
    _scan(db, "empty", [], items=0)
    _scan(db, "failed", [], status="error")
    _scan(db, "many", [_f(str(i), "artwork.missing.poster", "info") for i in range(3)])
    _scan(db, "blind", [_f(None, "path_unmapped", "error", "external", count=25)])
    _scan(db, "almost", [_f("a", "artwork.missing.poster")], items=1000)
    assert scan_store.scan_health(db, "empty") is None
    assert scan_store.scan_health(db, "failed") is None    # only part of the library was looked at
    assert scan_store.scan_health(db, "many") == {"score": 100, "previous": None, "first": []}
    assert scan_store.scan_health(db, "blind")["score"] == 0
    assert scan_store.scan_health(db, "almost")["score"] == 99   # 100 means nothing is wrong


def test_a_check_already_submitted_is_not_first(tmp_path):
    db = tmp_path / "jobs.db"
    _scan(db, "s", [_f("a", "artwork.missing.poster"), _f("b", "metadata.missing_year")])
    rows, _ = scan_store.list_findings(db, "s", check="artwork")
    scan_store.mark_fixed(db, [r["id"] for r in rows])
    assert [x["check"] for x in scan_store.scan_health(db, "s")["first"]] == ["metadata.missing_year"]


def test_latest_scan_carries_the_score(ctx_factory):  # noqa: F811
    ctx = ctx_factory()
    with _client(ctx) as client:
        assert client.get("/api/scans/latest").json()["health"] is None
        _scan(ctx.db_path, "s1", [_f("a", "artwork.missing.poster", "error")])
        assert client.get("/api/scans/latest").json()["health"]["score"] == 90


# -- wrong match --------------------------------------------------------------

def _dto(tmdb="11", **kw):
    return {"Id": "m1", "Name": "Same Name", "Type": "Movie", "ProductionYear": 1999, "Path": "/media/x.mkv",
            "ProviderIds": {k: v for k, v in {"Tmdb": tmdb, "Imdb": "tt11"}.items() if v}, **kw}


def _jf(dto):
    respx.get("http://jf/Items/m1").mock(return_value=httpx.Response(200, json=dto))
    respx.get("http://jf/Items").mock(return_value=httpx.Response(
        200, json={"Items": [dto], "TotalRecordCount": 1}))
    return JellyfinClient("http://jf", token="t", user_id="u")


@respx.mock
def test_a_fixed_id_replaces_every_id_of_the_wrong_title():
    jf = _jf(_dto())
    jf.id_fixes = {"m1": ("11", "22")}
    for item in (jf.get_item("m1"), jf.get_items()[0]):
        assert item.provider_ids == {"Tmdb": "22"}
        m = match_item(item, MagicMock(), "movie")
        assert (m.tmdb_id, m.matched_by) == (22, "manual")


@respx.mock
@pytest.mark.parametrize("server_id", ["33", "22"])
def test_a_fix_is_ignored_once_the_server_has_another_id(server_id):
    jf = _jf(_dto(server_id))
    jf.id_fixes = {"m1": ("11", "22")}
    assert jf.get_item("m1").provider_ids == {"Tmdb": server_id, "Imdb": "tt11"}


def _match_ctx(ctx, monkeypatch, dto):
    monkeypatch.setattr(ctx._cfg.server, "url", "http://jf")
    _jf(dto)
    respx.get("http://jf/Users").mock(return_value=httpx.Response(200, json=[{"Id": "u", "Name": "u"}]))
    tmdb = MagicMock()
    tmdb.__enter__.return_value = tmdb
    tmdb.search_movies.return_value = [{"id": 22, "title": "Same Name", "release_date": "2020-05-01",
                                        "overview": "x", "poster_path": "/p.jpg"}]
    tmdb.movie_details.side_effect = lambda i, language=None: {
        "id": i, "title": "By id", "release_date": "", "overview": "", "poster_path": None}
    monkeypatch.setattr(ctx, "make_tmdb", lambda *a, **k: tmdb)
    return tmdb


@respx.mock
def test_search_and_fix_a_match(ctx_factory, monkeypatch):  # noqa: F811
    ctx = ctx_factory()
    tmdb = _match_ctx(ctx, monkeypatch, _dto())
    with _client(ctx) as client:
        body = client.get("/api/items/m1/match").json()
        assert (body["query"], body["server_id"], body["fixed_id"]) == ("Same Name", "11", None)
        assert body["results"] == [{"tmdb_id": 22, "title": "Same Name", "year": "2020", "overview": "x",
                                    "poster": "https://image.tmdb.org/t/p/original/p.jpg"}]
        # No year unless asked for: the server's year may belong to the wrong title.
        assert tmdb.search_movies.call_args.kwargs["year"] is None

        assert client.put("/api/items/m1/match", json={"tmdb_id": 22}).status_code == 200
        assert client.get("/api/items/m1/match").json()["fixed_id"] == "22"
        jf = ctx.make_jellyfin()
        assert jf.get_item("m1").tmdb_id() == "22"

        # The server's own id needs no fix.
        client.put("/api/items/m1/match", json={"tmdb_id": 11})
        assert ctx.overrides.id_fixes() == {}
        client.put("/api/items/m1/match", json={"tmdb_id": 22})
        assert client.delete("/api/items/m1/match").status_code == 200
        assert ctx.overrides.id_fixes() == {}


@respx.mock
def test_search_by_id_and_unknown_id(ctx_factory, monkeypatch):  # noqa: F811
    ctx = ctx_factory()
    tmdb = _match_ctx(ctx, monkeypatch, _dto(None))
    with _client(ctx) as client:
        got = client.get("/api/items/m1/match", params={"q": "1917"}).json()
        assert [r["tmdb_id"] for r in got["results"]] == [1917, 22] and got["server_id"] == ""
        from finmeta.sources.tmdb import TmdbError
        tmdb.movie_details.side_effect = TmdbError("404")
        assert [r["tmdb_id"] for r in client.get(
            "/api/items/m1/match", params={"q": "1917"}).json()["results"]] == [22]
        assert client.put("/api/items/m1/match", json={"tmdb_id": 5}).status_code == 502
        assert ctx.overrides.id_fixes() == {}


@respx.mock
def test_a_fixed_title_is_identified_for_the_scanner():
    jf = _jf(_dto(None, ProviderIds={}))
    codes = lambda: {f.check_code for f in check_metadata_fields(  # noqa: E731
        jf.get_items(), library="Movies")}
    assert "metadata.no_provider_id" in codes()
    jf.id_fixes = {"m1": ("", "22")}
    assert "metadata.no_provider_id" not in codes()


@respx.mock
def test_a_title_the_user_picked_is_not_reported_as_the_wrong_title():
    jf, tmdb = _jf(_dto()), MagicMock()
    tmdb.movie_details.return_value = {"id": 22, "release_date": "2020-05-01"}
    codes = lambda: [f.check_code for f in check_metadata_match(  # noqa: E731
        jf.get_items(), library="Movies", tmdb=tmdb)]
    assert codes() == ["metadata.year_mismatch"]   # 1999 on the server
    jf.id_fixes = {"m1": ("11", "22")}
    assert codes() == []


def test_fixes_survive_backup_and_restore(tmp_path):
    from finmeta.api.overrides import OverrideStore
    a, b = OverrideStore(tmp_path / "a.db"), OverrideStore(tmp_path / "b.db")
    a.set_id_fix("m1", "", "22")
    b.import_all(a.export_all())
    assert b.id_fixes() == {"m1": ("", "22")}


# -- before and after ---------------------------------------------------------

def test_plan_changes_lists_posters_that_change(ctx_factory):  # noqa: F811
    ctx = ctx_factory()

    def item(i, status, kind="poster", **meta):
        return ItemPlan(item_id=f"i{i}", item_name=f"T{i}", media_type="movie", tmdb_id=i, library="Movies",
                        files=[FileWrite(target_path=f"/m/{i}", kind=kind, source_ref=f"r{i}",
                                         content_sha256=str(i) * 64, status=status, meta=meta)])
    runs = ctx.config_dir / "runs"
    runs.mkdir(exist_ok=True)
    (runs / "plan-1700000000-aaaaaa.json").write_text(WritePlan(items=[
        item(1, "update"), item(2, "unchanged"), item(3, "update", "metadata"), item(4, "create"),
        item(5, "update")]).to_json())
    with _client(ctx) as client:
        body = client.get("/api/runs/run-1700000000-aaaaaa/posters", params={"limit": 2}).json()
        assert body == {"total": 3, "posters": [
            {"item_id": "i1", "name": "T1", "library": "Movies", "sha256": "1" * 64, "source_ref": "r1"},
            {"item_id": "i4", "name": "T4", "library": "Movies", "sha256": "4" * 64, "source_ref": "r4"}]}
        assert client.get("/api/runs/run-1700000000-bbbbbb/posters").status_code == 404
        assert client.get("/api/runs/..%2f..%2fconfig/posters").status_code in (404, 422)
