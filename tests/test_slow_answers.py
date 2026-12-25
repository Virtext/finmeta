"""One slow answer must not end a whole run (a nightly apply died on "The read operation timed out")."""
from __future__ import annotations

import httpx
import pytest
import respx

from finmeta import retry
from finmeta.api.run_service import _do_apply
from finmeta.jellyfin_client.client import JellyfinClient
from finmeta.jellyfin_client.silo import SiloClient
from finmeta.sources import fanart
from finmeta.sources.cache import cache_key
from finmeta.sources.tmdb import TmdbClient
from test_activity_api import ctx_factory  # noqa: F401 -- fixture

SLOW = httpx.ReadTimeout("The read operation timed out")


@pytest.fixture(autouse=True)
def waited(monkeypatch):
    out = []
    monkeypatch.setattr(retry.time, "sleep", out.append)
    return out


@respx.mock
def test_the_media_server_is_asked_again(waited):
    route = respx.get("http://jf/Users").mock(side_effect=[
        SLOW, httpx.RemoteProtocolError("closed"), httpx.Response(200, json=[{"Id": "u"}])])
    assert JellyfinClient("http://jf", token="t")._request("GET", "/Users") == [{"Id": "u"}]
    assert route.call_count == 3 and waited == list(retry.WAITS)


@respx.mock
def test_it_gives_up_in_the_end(waited):
    route = respx.get("http://jf/Users").mock(side_effect=SLOW)
    with pytest.raises(httpx.ReadTimeout):
        JellyfinClient("http://jf", token="t")._request("GET", "/Users")
    assert route.call_count == 3


@respx.mock
def test_a_write_is_never_sent_twice(waited):
    jf = respx.post("http://jf/Collections").mock(side_effect=SLOW)
    v2 = respx.post("http://silo/api/v2/admin/collections").mock(side_effect=SLOW)
    with pytest.raises(httpx.ReadTimeout):
        JellyfinClient("http://jf", token="t")._request("POST", "/Collections")
    with pytest.raises(httpx.ReadTimeout):
        SiloClient("http://jf", api_url="http://silo", token="t")._v2_send("POST", "/admin/collections")
    assert (jf.call_count, v2.call_count, waited) == (1, 1, [])


@respx.mock
def test_a_server_that_is_off_is_reported_at_once(waited):
    route = respx.get("http://jf/Users").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(httpx.ConnectError):
        JellyfinClient("http://jf", token="t")._request("GET", "/Users")
    assert route.call_count == 1 and waited == []


@respx.mock
def test_silos_own_api_is_asked_again(waited):
    respx.get("http://silo/api/v2/admin/collections").mock(side_effect=[SLOW, httpx.Response(200, json={"items": []})])
    silo = SiloClient("http://jf", api_url="http://silo", token="t")
    assert silo._v2_send("GET", "/admin/collections").status_code == 200


@respx.mock
def test_tmdb_is_asked_again_and_gets_more_than_five_seconds(waited):
    route = respx.get("https://api.themoviedb.org/3/movie/1").mock(side_effect=[SLOW, httpx.Response(200, json={"id": 1})])
    assert TmdbClient("k", min_interval=0).movie_details(1) == {"id": 1}
    assert route.calls.last.request.extensions["timeout"]["read"] == 30.0


FANART = "https://webservice.fanart.tv/v3/movies/"
POSTER = {"movieposter": [{"url": "https://fanart.tv/p.jpg", "lang": "en"}]}


@pytest.fixture
def art(tmp_path):
    with fanart.FanartSource(api_key="k", cache_path=str(tmp_path / "c.db"), min_interval=0) as src:
        yield src


def _posters(art, nr, warnings=None):
    from finmeta.engine.resolution import collect_candidates
    found = collect_candidates({"fanart": art}, ["fanart"], "movie", nr, ["poster", "backdrop"], warnings=warnings)
    return [c.ref for c in found["poster"]]


@respx.mock
def test_fanart_is_asked_again(waited, art):
    route = respx.get(FANART + "1").mock(side_effect=[SLOW, httpx.Response(200, json=POSTER)])
    assert _posters(art, 1) == ["https://fanart.tv/p.jpg"]
    assert route.calls.last.request.extensions["timeout"]["read"] == 30.0


@respx.mock
@pytest.mark.parametrize("error, tries", [(SLOW, 3), (httpx.ConnectError("refused"), 1)])
def test_a_fanart_that_is_down_costs_the_wait_once_and_the_run_goes_on(waited, art, error, tries):
    first, second = respx.get(FANART + "1").mock(side_effect=error), respx.get(FANART + "2").mock(side_effect=error)
    warnings = []
    assert _posters(art, 1, warnings) == _posters(art, 2, warnings) == []
    assert (first.call_count, second.call_count) == (tries, 0)
    assert [w["provider"] for w in warnings] == ["fanart"]


@respx.mock
def test_fanart_is_tried_again_after_the_pause(waited, art, monkeypatch):
    respx.get(FANART + "1").mock(side_effect=[httpx.ConnectError("refused"), httpx.Response(200, json=POSTER)])
    now = [1000.0]
    monkeypatch.setattr(fanart.time, "monotonic", lambda: now[0])
    assert _posters(art, 1) == []
    now[0] += fanart.PAUSE + 1
    assert _posters(art, 1) == ["https://fanart.tv/p.jpg"]


@respx.mock
def test_the_last_answer_is_used_while_fanart_is_down_so_no_poster_changes(waited, art):
    art._cache.set(cache_key("/fanart/movie/1"), POSTER, -1)     # expired
    respx.get(FANART + "1").mock(side_effect=SLOW)
    warnings = []
    assert _posters(art, 1, warnings) == _posters(art, 1) == ["https://fanart.tv/p.jpg"] and warnings == []


def test_the_run_log_names_who_did_not_answer(ctx_factory, monkeypatch):  # noqa: F811
    from finmeta.engine.jobs import get_job_log
    ctx = ctx_factory(dry_run=False)
    monkeypatch.setenv("TMDB_KEY", "k")

    def slow(**kw):
        raise httpx.ReadTimeout("The read operation timed out", request=httpx.Request(
            "GET", "https://api.themoviedb.org/3/find/tt1?api_key=hush"))
    monkeypatch.setattr(ctx, "get_plan", slow)
    _do_apply(ctx, "r1", ctx.config, "Movies", None)
    [line] = [r["message"] for r in get_job_log(ctx.db_path, "r1") if r["level"] == "error"]
    assert line == "apply failed: api.themoviedb.org: The read operation timed out (GET /3/find/tt1)"


@respx.mock
def test_a_title_fanart_does_not_know_is_asked_once(tmp_path):
    route = respx.get(url__startswith="https://webservice.fanart.tv/").mock(return_value=httpx.Response(404))
    with fanart.FanartSource(api_key="k", cache_path=str(tmp_path / "c.db"), min_interval=0) as src:
        assert src.candidates_for("movie", 1, ["poster"]) == src.candidates_for("movie", 1, ["logo"]) == []
    assert route.call_count == 1
