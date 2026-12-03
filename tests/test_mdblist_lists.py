"""Tests for the MDBList "list items" client (S9g2/K7b) — respx-mocked, fake
host, no network. Row shapes from real MDBList data (see REAL_ROWS) plus the
defensive variants; the API itself has not been called with a real key yet
(see sources/mdblist_lists.py), so the variant tests stay.
"""
from __future__ import annotations

import httpx
import pytest
import respx

from finmeta.sources.mdblist_lists import (
    MdblistListError, fetch_list_items, parse_list_url,
)

FAKE = "http://mdblist.test"
URL = "https://mdblist.com/lists/someuser/top-watched-movies-of-the-week"


# ---------------------------------------------------------------------------
# parse_list_url
# ---------------------------------------------------------------------------

def test_parse_list_url_extracts_user_and_slug():
    assert parse_list_url(URL) == ("someuser", "top-watched-movies-of-the-week")


def test_parse_list_url_with_query_string():
    out = parse_list_url(URL + "?sort=rank")
    assert out == ("someuser", "top-watched-movies-of-the-week")


def test_parse_list_url_unrecognised_returns_none():
    assert parse_list_url("https://example.com/not-a-list") is None


# ---------------------------------------------------------------------------
# fetch_list_items
# ---------------------------------------------------------------------------

@respx.mock
def test_fetch_bare_list_response():
    respx.get(f"{FAKE}/lists/someuser/top-watched-movies-of-the-week/items").mock(
        return_value=httpx.Response(200, json=[
            {"rank": 1, "title": "Movie A", "imdb_id": "tt0001", "tmdb_id": 11, "mediatype": "movie"},
            {"rank": 2, "title": "Movie B", "imdb_id": "tt0002", "tmdb_id": 22, "mediatype": "movie"},
        ]))
    out = fetch_list_items(URL, "key", base_url=FAKE)
    assert len(out) == 2
    assert out[0].rank == 1
    assert out[0].tmdb_id == 11
    assert out[0].media_type == "movie"


@respx.mock
def test_fetch_items_wrapped_object_response():
    respx.get(f"{FAKE}/lists/someuser/top-watched-movies-of-the-week/items").mock(
        return_value=httpx.Response(200, json={"items": [
            {"rank": 1, "title": "Show A", "tmdb_id": 99, "mediatype": "show"},
        ]}))
    out = fetch_list_items(URL, "key", base_url=FAKE)
    assert len(out) == 1
    assert out[0].media_type == "show"


@respx.mock
def test_fetch_movies_shows_split_response():
    respx.get(f"{FAKE}/lists/someuser/top-watched-movies-of-the-week/items").mock(
        return_value=httpx.Response(200, json={
            "movies": [{"rank": 1, "tmdb_id": 1, "mediatype": "movie"}],
            "shows": [{"rank": 1, "tmdb_id": 2, "mediatype": "show"}],
        }))
    out = fetch_list_items(URL, "key", base_url=FAKE)
    assert {o.tmdb_id for o in out} == {1, 2}


@respx.mock
def test_missing_rank_falls_back_to_position():
    respx.get(f"{FAKE}/lists/someuser/top-watched-movies-of-the-week/items").mock(
        return_value=httpx.Response(200, json=[
            {"title": "No rank field", "tmdb_id": 5, "mediatype": "movie"},
        ]))
    out = fetch_list_items(URL, "key", base_url=FAKE)
    assert out[0].rank == 1


@respx.mock
def test_alternate_field_names_tolerated():
    """imdbid/tmdbid (no underscore) and 'type' instead of 'mediatype'."""
    respx.get(f"{FAKE}/lists/someuser/top-watched-movies-of-the-week/items").mock(
        return_value=httpx.Response(200, json=[
            {"rank": 1, "name": "Alt-shaped row", "imdbid": "tt9999", "tmdbid": 77, "type": "tv"},
        ]))
    out = fetch_list_items(URL, "key", base_url=FAKE)
    assert out[0].title == "Alt-shaped row"
    assert out[0].imdb_id == "tt9999"
    assert out[0].tmdb_id == 77
    assert out[0].media_type == "show"


@respx.mock
def test_missing_ids_degrade_to_none_not_crash():
    respx.get(f"{FAKE}/lists/someuser/top-watched-movies-of-the-week/items").mock(
        return_value=httpx.Response(200, json=[{"rank": 1, "title": "Sparse"}]))
    out = fetch_list_items(URL, "key", base_url=FAKE)
    assert out[0].tmdb_id is None
    assert out[0].imdb_id is None
    assert out[0].media_type is None


def test_unparseable_url_raises():
    with pytest.raises(MdblistListError):
        fetch_list_items("https://example.com/nope", "key", base_url=FAKE)


@respx.mock
def test_http_error_raises():
    respx.get(f"{FAKE}/lists/someuser/top-watched-movies-of-the-week/items").mock(
        return_value=httpx.Response(401, text="unauthorized"))
    with pytest.raises(MdblistListError):
        fetch_list_items(URL, "bad-key", base_url=FAKE)


@respx.mock
def test_apikey_sent_as_query_param():
    seen = {}

    def _capture(request):
        seen["apikey"] = request.url.params.get("apikey")
        return httpx.Response(200, json=[])

    respx.get(f"{FAKE}/lists/someuser/top-watched-movies-of-the-week/items").mock(
        side_effect=_capture)
    fetch_list_items(URL, "secret-key", base_url=FAKE)
    assert seen["apikey"] == "secret-key"


@respx.mock
def test_limit_sent_as_query_param():
    seen = {}

    def _capture(request):
        seen["limit"] = request.url.params.get("limit")
        return httpx.Response(200, json=[])

    respx.get(f"{FAKE}/lists/someuser/top-watched-movies-of-the-week/items").mock(
        side_effect=_capture)
    fetch_list_items(URL, "key", base_url=FAKE, limit=10)
    assert seen["limit"] == "10"


# Three rows as MDBList really serves them (public JSON of the list Finmeta's Christmas
# collection uses, fetched 2026-12-03; titles replaced): TMDb id in "id", rank in steps of 1000.
REAL_ROWS = [
    {"id": 1137888, "rank": 1000, "adult": 0, "title": "Holiday movie 1", "tvdbid": 362654,
     "imdb_id": "tt16995302", "mediatype": "movie", "release_year": 2026},
    {"id": 1567605, "rank": 2000, "adult": 0, "title": "Holiday movie 2", "tvdbid": 370629,
     "imdb_id": "tt38773219", "mediatype": "movie", "release_year": 2026},
    {"id": 1261825, "rank": 3000, "adult": 0, "title": "Holiday movie 3", "tvdbid": 359644,
     "imdb_id": "tt31998881", "mediatype": "movie", "release_year": 2025},
]


@respx.mock
def test_real_mdblist_rows_give_tmdb_ids_and_ranks_from_one():
    respx.get(f"{FAKE}/lists/someuser/top-watched-movies-of-the-week/items").mock(
        return_value=httpx.Response(200, json={"movies": REAL_ROWS[::-1], "shows": []}))
    out = fetch_list_items(URL, "key", base_url=FAKE)
    assert [(o.rank, o.tmdb_id, o.imdb_id) for o in out] == [
        (1, 1137888, "tt16995302"), (2, 1567605, "tt38773219"), (3, 1261825, "tt31998881")]


@respx.mock
def test_ranks_count_per_media_type():
    respx.get(f"{FAKE}/lists/someuser/top-watched-movies-of-the-week/items").mock(
        return_value=httpx.Response(200, json={
            "movies": [{"id": 1, "rank": 1000, "mediatype": "movie"}],
            "shows": [{"id": 2, "rank": 1000, "mediatype": "show"},
                      {"id": 3, "rank": 2000, "mediatype": "show"}]}))
    out = fetch_list_items(URL, "key", base_url=FAKE)
    assert {(o.tmdb_id, o.rank) for o in out} == {(1, 1), (2, 1), (3, 2)}


@respx.mock
def test_pages_until_x_has_more_is_false_and_stops_at_limit():
    calls = []

    def _page(request):
        offset = int(request.url.params["offset"])
        calls.append((offset, int(request.url.params["limit"])))
        rows = [{"id": n, "rank": n * 1000, "mediatype": "movie"} for n in range(offset + 1, offset + 3)]
        return httpx.Response(200, json=rows, headers={"X-Has-More": "true" if offset < 4 else "false"})

    respx.get(f"{FAKE}/lists/someuser/top-watched-movies-of-the-week/items").mock(side_effect=_page)
    assert [o.tmdb_id for o in fetch_list_items(URL, "key", base_url=FAKE)] == [1, 2, 3, 4, 5, 6]
    assert [c[0] for c in calls] == [0, 2, 4]
    calls.clear()
    assert len(fetch_list_items(URL, "key", base_url=FAKE, limit=3)) == 3
    assert calls == [(0, 3), (2, 1)]
