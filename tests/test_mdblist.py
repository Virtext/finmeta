"""Tests for the MDBList client (S9b2) — respx-mocked, fake host, no network/sleeps."""

import httpx
import pytest
import respx

from finmeta.sources.mdblist import MdblistClient, RATING_FIELDS, _extract_ratings

FAKE = "http://mdblist.test"


@pytest.fixture
def cache_path(tmp_path):
    return str(tmp_path / "cache.db")


def _mdblist_response(ratings, **extra):
    base = {"id": 1, "imdb_id": "tt0111161", "title": "Test", "year": 1994,
            "type": "movie", "score": 9.0, "ratings": ratings}
    base.update(extra)
    return base


# ---------------------------------------------------------------------------
# _extract_ratings
# ---------------------------------------------------------------------------

def test_extract_ratings_all_fields():
    # Real MDBList shape: lowercase source ids; tmdb/trakt values are 0-100.
    data = _mdblist_response([
        {"source": "imdb", "value": 9.3, "score": 93, "votes": 1000},
        {"source": "tomatoes", "value": 98, "score": 98},
        {"source": "tomatoesaudience", "value": 99, "score": 99},
        {"source": "metacritic", "value": 82, "score": 82},
        {"source": "tmdb", "value": 85, "score": 85},
        {"source": "trakt", "value": 90, "score": 90},
        {"source": "letterboxd", "value": 4.2, "score": 84},
    ])
    r = _extract_ratings(data)
    assert r["imdb"] == 9.3
    assert r["rt_critic"] == 98.0
    assert r["rt_audience"] == 99.0
    assert r["metacritic"] == 82.0
    assert r["tmdb"] == 8.5
    assert r["trakt"] == 9.0
    assert r["letterboxd"] == 4.2


def test_extract_ratings_score_fallback_when_value_missing():
    data = _mdblist_response([{"source": "IMDb", "score": 8.0}])
    r = _extract_ratings(data)
    assert r["imdb"] == 8.0


def test_extract_ratings_unknown_source_ignored():
    data = _mdblist_response([{"source": "Roger Ebert", "value": 4.0}])
    r = _extract_ratings(data)
    assert r == {k: None for k in RATING_FIELDS}


def test_extract_ratings_empty_or_missing():
    assert _extract_ratings({}) == {k: None for k in RATING_FIELDS}
    assert _extract_ratings(_mdblist_response([])) == {k: None for k in RATING_FIELDS}


def test_extract_ratings_first_wins_per_field():
    # duplicate IMDb entries: first non-None wins
    data = _mdblist_response([
        {"source": "IMDb", "value": 8.0},
        {"source": "IMDb", "value": 9.5},
    ])
    r = _extract_ratings(data)
    assert r["imdb"] == 8.0


# ---------------------------------------------------------------------------
# get_ratings — respx on a fake host
# ---------------------------------------------------------------------------

@respx.mock
def test_get_ratings_success(cache_path):
    route = respx.get(f"{FAKE}/imdb/movie/tt0111161/").mock(
        return_value=httpx.Response(200, json=_mdblist_response([
            {"source": "imdb", "value": 9.3},
            {"source": "tomatoes", "value": 98},
        ])))
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                       min_interval=0.0) as client:
        r = client.get_ratings("tt0111161")
    assert route.called
    assert r["imdb"] == 9.3
    assert r["rt_critic"] == 98.0
    assert r["metacritic"] is None


def test_apikey_sent_as_query_param(cache_path):
    seen = {}
    @respx.mock
    def _run():
        respx.get(f"{FAKE}/imdb/movie/tt0111161/").mock(
            return_value=httpx.Response(200, json=_mdblist_response([])))
        def _capture(request, **_):
            seen["apikey"] = request.url.params.get("apikey")
            return httpx.Response(200, json=_mdblist_response([]))
        respx.get(f"{FAKE}/imdb/movie/tt0111161/").mock(side_effect=_capture)
        with MdblistClient(api_key="secret-key", cache_path=cache_path,
                           base_url=FAKE, min_interval=0.0) as client:
            client.get_ratings("tt0111161")
    _run()
    assert seen["apikey"] == "secret-key"


@respx.mock
def test_get_ratings_uses_cache(cache_path):
    route = respx.get(f"{FAKE}/imdb/movie/tt0133093/").mock(
        return_value=httpx.Response(200, json=_mdblist_response(
            [{"source": "IMDb", "value": 8.7}])))
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                       min_interval=0.0) as client:
        r1 = client.get_ratings("tt0133093")
        r2 = client.get_ratings("tt0133093")  # from cache
    assert r1 == r2
    assert r1["imdb"] == 8.7
    assert route.call_count == 1


@respx.mock
def test_get_ratings_429_returns_none_not_cached(cache_path):
    route = respx.get(f"{FAKE}/imdb/movie/tt1/").mock(
        return_value=httpx.Response(429, text="rate limited"))
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                       min_interval=0.0) as client:
        r = client.get_ratings("tt1")
    assert r == {k: None for k in RATING_FIELDS}
    assert route.call_count == 1
    # a retry must hit the network again (not served from cache)
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                       min_interval=0.0) as client:
        client.get_ratings("tt1")
    assert route.call_count == 2


@respx.mock
def test_get_ratings_404_returns_none_not_cached(cache_path):
    respx.get(f"{FAKE}/imdb/movie/tt1/").mock(return_value=httpx.Response(404, text="nf"))
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                       min_interval=0.0) as client:
        r = client.get_ratings("tt1")
    assert r == {k: None for k in RATING_FIELDS}


def test_get_ratings_connection_error_returns_none(cache_path):
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{FAKE}/imdb/movie/tt1/").mock(
            side_effect=httpx.ConnectError("conn refused"))
        with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                           min_interval=0.0) as client:
            r = client.get_ratings("tt1")
    assert r == {k: None for k in RATING_FIELDS}


def test_empty_imdb_id_returns_none_no_network(cache_path):
    with respx.mock(assert_all_called=False):
        with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                           min_interval=0.0) as client:
            r = client.get_ratings("")
    assert r == {k: None for k in RATING_FIELDS}


# ---------------------------------------------------------------------------
# throttle — injectable sleep/now (no real sleeps)
# ---------------------------------------------------------------------------

def _clock(start=100.0):
    state = {"t": start}

    def now():
        return state["t"]

    def sleep(seconds):
        state["t"] += seconds
        return seconds

    return now, sleep


@respx.mock
def test_throttle_enforces_min_interval(cache_path):
    now, sleep = _clock(100.0)
    calls = []
    real_sleep = sleep
    def recording_sleep(seconds):
        calls.append(round(seconds, 4))
        return real_sleep(seconds)
    respx.get(f"{FAKE}/imdb/movie/tt1/").mock(
        return_value=httpx.Response(200, json=_mdblist_response([])))
    respx.get(f"{FAKE}/imdb/movie/tt2/").mock(
        return_value=httpx.Response(200, json=_mdblist_response([])))
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                       min_interval=1.0, sleep=recording_sleep, now=now) as client:
        client.get_ratings("tt1")   # first: clock far past t0 -> no sleep
        client.get_ratings("tt2")   # second: must wait min_interval
    # only the second request waits, for exactly min_interval
    assert calls == [1.0]


@respx.mock
def test_cache_hit_does_not_throttle(cache_path):
    now, sleep = _clock(100.0)
    calls = []
    def recording_sleep(seconds):
        calls.append(round(seconds, 4))
        return sleep(seconds)
    route = respx.get(f"{FAKE}/imdb/movie/tt1/").mock(
        return_value=httpx.Response(200, json=_mdblist_response([])))
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                       min_interval=1.0, sleep=recording_sleep, now=now) as client:
        client.get_ratings("tt1")
        client.get_ratings("tt1")   # cache hit: no network, no throttle
    assert route.call_count == 1
    assert calls == []


@respx.mock
def test_daily_limit_stops_calls_and_throttle_after_three_429s(cache_path):
    # 2026-12-12: an exhausted daily limit made every title wait the 1 s
    # throttle for a 429 that was never cached (~77% of an apply's time).
    now, sleep = _clock(100.0)
    waits = []
    def recording_sleep(seconds):
        waits.append(seconds)
        return sleep(seconds)
    route = respx.get(url__regex=rf"{FAKE}/imdb/movie/tt\d+/").mock(
        return_value=httpx.Response(429, json={"error": "Daily API limit exceeded!"}))
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                       min_interval=1.0, sleep=recording_sleep, now=now) as client:
        results = [client.get_ratings(f"tt{i}") for i in range(10)]
        assert client.limit_reached is True
        assert client.skipped == 7
    assert route.call_count == 3
    assert len(waits) == 2          # only between the three real requests
    assert all(r == {k: None for k in RATING_FIELDS} for r in results)


@respx.mock
def test_limit_breaker_still_serves_cache_hits(cache_path):
    respx.get(f"{FAKE}/imdb/movie/tt0/").mock(
        return_value=httpx.Response(200, json=_mdblist_response([
            {"source": "imdb", "value": 7.5}])))
    respx.get(url__regex=rf"{FAKE}/imdb/movie/tt[1-9]/").mock(
        return_value=httpx.Response(429, text="limit"))
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                       min_interval=0.0) as client:
        client.get_ratings("tt0")                      # cached
        for i in range(1, 4):
            client.get_ratings(f"tt{i}")
        assert client.limit_reached is True
        assert client.get_ratings("tt0")["imdb"] == 7.5


@respx.mock
def test_a_success_resets_the_429_streak(cache_path):
    seq = [429, 429, 200, 429, 429]
    respx.get(url__regex=rf"{FAKE}/imdb/movie/tt\d+/").mock(side_effect=[
        httpx.Response(s, json=_mdblist_response([]) if s == 200 else {"error": "x"})
        for s in seq])
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                       min_interval=0.0) as client:
        for i in range(len(seq)):
            client.get_ratings(f"tt{i}")
        assert client.limit_reached is False


def test_build_plan_reports_mdblist_limit_as_provider_warning():
    """The breaker must be visible in the run log, never silent."""
    from finmeta.engine.plan_builder import build_plan
    from finmeta.jellyfin_client.types import Library
    from tests.test_series_unmatched_symmetry import FakeJf, FakeTmdbNoMatch, _cfg, _show_item

    class TrippedMdblist:
        limit_reached = True
        skipped = 42

    jf = FakeJf({"Shows": Library(name="Shows", item_id="lib-shows", collection_type="tvshows")},
                {"lib-shows": [_show_item("s1", parent_id="lib-shows")]})
    plan = build_plan(_cfg(), jf, FakeTmdbNoMatch(), {"mdblist": TrippedMdblist()},
                      library="Shows")
    w = [w for w in plan.provider_warnings if w.provider == "mdblist"]
    assert len(w) == 1 and w[0].count == 42 and "429" in w[0].error
    # An untripped client adds nothing.
    TrippedMdblist.limit_reached = False
    plan = build_plan(_cfg(), jf, FakeTmdbNoMatch(), {"mdblist": TrippedMdblist()},
                      library="Shows")
    assert not [w for w in plan.provider_warnings if w.provider == "mdblist"]


@respx.mock
def test_404_is_cached_for_a_day(cache_path, monkeypatch):
    import finmeta.sources.cache as cache_mod
    from finmeta.sources.mdblist import NOT_FOUND_TTL
    clock = [1_000_000.0]
    monkeypatch.setattr(cache_mod.time, "time", lambda: clock[0])
    route = respx.get(f"{FAKE}/imdb/movie/tt1/").mock(return_value=httpx.Response(404, text="nf"))
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                       min_interval=0.0) as client:
        assert client.get_ratings("tt1") == {k: None for k in RATING_FIELDS}
        assert client.get_ratings("tt1") == {k: None for k in RATING_FIELDS}
        assert route.call_count == 1          # second lookup served from cache
        clock[0] += NOT_FOUND_TTL + 1
        client.get_ratings("tt1")
        assert route.call_count == 2          # asked again the next day


def test_ratings_ttl_is_spread_per_title(cache_path):
    from finmeta.sources.mdblist import TTL
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE) as client:
        ttls = {i: client._ttl_for(f"tt{i:07d}") for i in range(200)}
        assert all(TTL <= t <= TTL * 1.5 for t in ttls.values())
        assert client._ttl_for("tt0000007") == ttls[7]   # stable per title
        assert len({round(t) for t in ttls.values()}) > 100  # not one shared expiry day


@respx.mock
def test_daily_limit_is_remembered_until_utc_midnight(cache_path, monkeypatch):
    import finmeta.sources.cache as cache_mod
    from finmeta.sources.mdblist import LIMIT_KEY
    day = 86400.0
    t = [20_000 * day + 23 * 3600]                    # 23:00 UTC
    monkeypatch.setattr(cache_mod.time, "time", lambda: t[0])
    route = respx.get(url__regex=rf"{FAKE}/imdb/movie/tt\d+/").mock(
        return_value=httpx.Response(429, json={"error": "Daily API limit exceeded!"}))
    kw = dict(api_key="key", cache_path=cache_path, base_url=FAKE,
              min_interval=0.0, now=lambda: t[0])
    with MdblistClient(**kw) as client:
        for i in range(3):
            client.get_ratings(f"tt{i}")
        assert client.limit_reached is True
    assert route.call_count == 3
    # A later run the same day spends no request at all.
    t[0] += 1800                                       # 23:30
    with MdblistClient(**kw) as client:
        assert client.limit_reached is True
        client.get_ratings("tt9")
        assert client.skipped == 1
    assert route.call_count == 3
    # After midnight UTC it tries again.
    t[0] += 1800 + 1                                   # 00:00:01
    with MdblistClient(**kw) as client:
        assert client.limit_reached is False
        assert client._cache.get(LIMIT_KEY) is None


def test_extract_ratings_popcorn_is_rt_audience():
    # MDBList's older id for the RT audience score (Kometa accepts both).
    r = _extract_ratings(_mdblist_response([{"source": "popcorn", "value": 91}]))
    assert r["rt_audience"] == 91.0


@respx.mock
def test_get_ratings_show_uses_show_endpoint(cache_path):
    # MDBList rejects "any" with HTTP 400 ("Must be 'movie' or 'show'").
    route = respx.get(f"{FAKE}/imdb/show/tt0000002/").mock(
        return_value=httpx.Response(200, json=_mdblist_response(
            [{"source": "imdb", "value": 9.5}])))
    with MdblistClient(api_key="key", cache_path=cache_path, base_url=FAKE,
                       min_interval=0.0) as client:
        r = client.get_ratings("tt0000002", "show")
    assert route.called
    assert r["imdb"] == 9.5
