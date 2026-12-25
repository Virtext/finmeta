"""2.7: people/studio/network filters and playlists built from rules."""
from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest
import respx

from finmeta.config.models import (
    Config, Metadata, MovieArtwork, MovieLibrary, ServerConfig, TvArtwork, TvLibrary,
)
from finmeta.engine.executor import CollectionNotManaged, _apply_api_action
from finmeta.engine.plan import ApiAction, ItemPlan
from finmeta.engine.plan_builder import _build_api_actions
from finmeta.jellyfin_client.client import JellyfinClient
from finmeta.sources.tmdb import TmdbClient


def _cfg(collections=(), playlists=(), **kw):
    return Config(server=ServerConfig(url="http://x:8096"), libraries={
        "Movies": MovieLibrary(type="movies", enabled=True, metadata=Metadata(enabled=False),
                               artwork=MovieArtwork()),
        "Other": MovieLibrary(type="movies", enabled=True, metadata=Metadata(enabled=False),
                              artwork=MovieArtwork()),
        "Shows": TvLibrary(type="tvshows", enabled=True, metadata=Metadata(enabled=False),
                           artwork=TvArtwork()),
    }, collections=list(collections), playlists=list(playlists), **kw)


def _ip(tid, library="Movies", media="movie", name=None):
    return ItemPlan(item_id=f"i{tid}", item_name=name or f"T{tid}", media_type=media,
                    tmdb_id=tid, library=library)


MOVIES = {
    1: {"release_date": "1999-01-01", "vote_average": 8.0, "genres": [{"name": "Horror"}],
        "production_companies": [{"name": "Studio One"}]},
    2: {"release_date": "2010-01-01", "vote_average": 9.0, "genres": [{"name": "Drama"}],
        "production_companies": [{"name": "Studio Two"}]},
    3: {"release_date": "2005-01-01", "vote_average": 7.0, "genres": [{"name": "Drama"}]},
}
SHOWS = {10: {"networks": [{"name": "Net A"}], "created_by": [{"name": "Dee Rector"}]}}
PEOPLE = {1: {"cast": ["Ann Actor"], "directors": ["Dee Rector"]},
          2: {"cast": ["Bob Actor"], "directors": ["Other"]}, 3: {"cast": [], "directors": []},
          10: {"cast": ["Ann Actor"], "directors": []}}


def _tmdb():
    t = MagicMock()
    t.movie_details.side_effect = lambda i, language=None: MOVIES[i]
    t.tv_details.side_effect = lambda i, language=None: SHOWS[i]
    t.people.side_effect = lambda kind, i: PEOPLE[i]
    return t


def _coll(library="Movies", **flt):
    return {"type": "filter", "name": "C", "library": library, "filter": flt}


ITEMS = [_ip(1), _ip(2), _ip(3), _ip(10, "Shows", "tvshow")]


@pytest.mark.parametrize("library, flt, want", [
    ("Movies", {"studios": ["studio one"]}, ["i1"]),
    ("Shows", {"networks": ["NET A"]}, ["i10"]),
    ("Movies", {"networks": ["Net A"]}, []),
    ("Movies", {"actors": ["ann actor", "Bob Actor"]}, ["i1", "i2"]),
    ("Movies", {"directors": ["Dee Rector"]}, ["i1"]),
    ("Shows", {"directors": ["Dee Rector"]}, ["i10"]),          # the show's creator
    ("Movies", {"genres": ["horror"]}, ["i1"]),                  # the help promised this
    ("Movies", {"actors": ["Bob Actor"], "year_to": 2000}, []),  # every rule must match
])
def test_filters(library, flt, want):
    (a,) = _build_api_actions(_cfg([_coll(library, **flt)]), ITEMS, _tmdb(), "en")
    assert a.add_ids == want


def test_people_are_only_looked_up_for_titles_the_other_rules_let_through():
    t = _tmdb()
    _build_api_actions(_cfg([_coll(actors=["Ann Actor"], year_to=2000)]), ITEMS, t, "en")
    assert [c.args for c in t.people.call_args_list] == [("movie", 1)]
    t = _tmdb()
    _build_api_actions(_cfg([_coll(genres=["Drama"])]), ITEMS, t, "en")
    t.people.assert_not_called()


def test_failed_people_lookup_leaves_the_collection_alone():
    t = _tmdb()
    t.people.side_effect = RuntimeError("503")
    colls = [_coll(actors=["Ann Actor"]), {**_coll(genres=["Horror"]), "name": "Other rules"}]
    pl = {"name": "P", "user": "u", "library": "Movies", "filter": {"actors": ["Ann Actor"]}}
    acts = _build_api_actions(_cfg(colls, [pl]), ITEMS, t, "en")
    assert [a.name for a in acts] == ["Other rules"]


@respx.mock
def test_tmdb_people_are_cached_small(tmp_path):
    route = respx.get("https://api.themoviedb.org/3/movie/5/credits").mock(
        return_value=httpx.Response(200, json={
            "cast": [{"name": "Ann", "profile_path": "/x.jpg"}],
            "crew": [{"name": "Dee", "job": "Director"}, {"name": "Cam", "job": "Editor"}]}))
    tv = respx.get("https://api.themoviedb.org/3/tv/5/aggregate_credits").mock(
        return_value=httpx.Response(200, json={"cast": [{"name": "Bo"}], "crew": []}))
    for _ in range(2):
        with TmdbClient("k", cache_path=tmp_path / "c.db", min_interval=0) as t:
            assert t.people("movie", 5) == {"cast": ["Ann"], "directors": ["Dee"]}
            assert t.people("tvshow", 5) == {"cast": ["Bo"], "directors": []}
    assert (route.call_count, tv.call_count) == (1, 1)


# -- playlists: what a run plans ----------------------------------------------

def _pl(**kw):
    return {"name": "P", "user": "ann", "library": "Movies", **kw}


@pytest.mark.parametrize("sort, want", [
    ("rating_desc", ["i2", "i1", "i3"]), ("rating_asc", ["i3", "i1", "i2"]),
    ("year_desc", ["i2", "i3", "i1"]), ("year_asc", ["i1", "i3", "i2"]),
    ("title", ["i3", "i1", "i2"]),
])
def test_playlist_honours_sort_and_stays_in_its_library(sort, want):
    items = [_ip(1, name="b"), _ip(2, name="C"), _ip(3, name="a"), _ip(2, "Other")]
    (a,) = _build_api_actions(_cfg(playlists=[_pl(sort=sort)]), items, _tmdb(), "en")
    assert (a.kind, a.action, a.user, a.add_ids) == ("playlist", "sync", "ann", want)


def test_playlist_is_only_built_on_a_full_run_from_a_movie_library():
    cfg = _cfg(playlists=[_pl(limit=2)])
    assert len(_build_api_actions(cfg, ITEMS, _tmdb(), "en")[0].add_ids) == 2
    # One library page or one title is not enough to pick the best N from.
    assert _build_api_actions(cfg, ITEMS, _tmdb(), "en", library_name="Movies") == []
    assert _build_api_actions(_cfg(playlists=[_pl(library="Shows")]), ITEMS, _tmdb(), "en") == []
    (a,) = _build_api_actions(_cfg(playlists=[_pl()], sync_mode="append"), ITEMS, _tmdb(), "en")
    assert a.action == "create"


# -- playlists: what the executor does ----------------------------------------

class FakePlaylists:
    """Just enough of a media server: playlists per user, entry ids != item ids."""

    def __init__(self, entries=None, pid="p1"):
        self.pid, self.calls = pid, []
        self.entries = None if entries is None else [(f"e{i}", x) for i, x in enumerate(entries)]

    def get_users(self):
        return {"Ann": "u1", "Bob": "u2"}

    def get_playlist_by_name(self, name, user_id=None):
        assert user_id == "u1"
        return None if self.entries is None else MagicMock(id=self.pid)

    def get_playlist_items(self, pid, user_id):
        return list(self.entries)

    def create_playlist(self, name, ids, *, user_id=None):
        self.calls.append("create")
        self.entries = [(f"n{i}", x) for i, x in enumerate(ids)]
        return {"Id": self.pid}

    def add_to_playlist(self, pid, ids, *, user_id=None):
        self.calls.append("add")
        self.entries += [(f"a{len(self.entries)}{i}", x) for i, x in enumerate(ids)]

    def remove_from_playlist(self, pid, entry_ids):
        self.calls.append("remove")
        assert set(entry_ids) <= {e for e, _ in self.entries}
        self.entries = [(e, x) for e, x in self.entries if e not in set(entry_ids)]

    def delete_playlist(self, pid, user_id):
        self.calls.append("delete")
        self.entries = None

    @property
    def ids(self):
        return None if self.entries is None else [x for _, x in self.entries]


def _act(ids, action="sync", user="ann"):
    return ApiAction(action=action, kind="playlist", name="P", user=user, add_ids=ids)


@pytest.mark.parametrize("current, wanted, action, after, calls", [
    (None, ["a", "b"], "sync", ["a", "b"], ["create"]),
    (None, [], "sync", None, []),
    (["a", "b"], ["a", "b"], "sync", ["a", "b"], []),               # nothing to do
    (["a", "x"], ["a", "b"], "sync", ["a", "b"], ["remove", "add"]),
    (["a", "b"], ["b", "a"], "sync", ["b", "a"], ["remove", "add"]),  # order is kept
    (["a", "a"], ["a"], "sync", ["a"], ["remove", "add"]),          # duplicates of old versions
    (["a"], [], "sync", None, ["delete"]),
    (["x"], ["x", "b"], "create", ["x", "b"], ["add"]),             # append never removes
    (["x"], ["b"], "create", ["x", "b"], ["add"]),
])
def test_playlist_is_brought_in_line(current, wanted, action, after, calls):
    jf = FakePlaylists(current)
    _apply_api_action(_act(wanted, action), jf, {"p1"})
    assert (jf.ids, jf.calls) == (after, calls)


def test_playlist_finmeta_did_not_make_is_left_alone():
    jf = FakePlaylists(["mine"])
    with pytest.raises(CollectionNotManaged):
        _apply_api_action(_act(["a"]), jf, set())
    assert jf.calls == []


def test_playlist_for_an_unknown_user_is_an_error():
    with pytest.raises(ValueError, match="nobody"):
        _apply_api_action(_act(["a"], user="nobody"), FakePlaylists(), set())


@respx.mock
def test_client_sends_long_id_lists_in_parts():
    """A server refuses a request line over 8 KB: about 240 ids."""
    seen = []

    def _rec(request):
        seen.append((request.method, request.url.path, len(request.url.params["ids"].split(","))))
        assert len(str(request.url)) < 8000
        return httpx.Response(200, json={"Id": "c1"})
    respx.route(host="jf").mock(side_effect=_rec)
    jf = JellyfinClient("http://jf", token="t", user_id="u")
    ids = [f"{i:032x}" for i in range(250)]
    assert jf.create_collection("C", ids) == {"Id": "c1"}
    jf.remove_from_collection("c1", ids)
    jf.create_playlist("P", ids, user_id="u")
    assert [n for *_, n in seen] == [100, 100, 50] * 3
    assert [m for m, *_ in seen] == ["POST"] * 3 + ["DELETE"] * 3 + ["POST"] * 3


@respx.mock
def test_id_is_kept_when_filling_a_new_list_fails_half_way():
    """Without the id Finmeta would not recognise its own list next time."""
    respx.post("http://jf/Collections").mock(return_value=httpx.Response(200, json={"Id": "c1"}))
    respx.post("http://jf/Collections/c1/Items").mock(return_value=httpx.Response(400))
    respx.post("http://jf/Playlists").mock(return_value=httpx.Response(200, json={"Id": "p1"}))
    respx.post("http://jf/Playlists/p1/Items").mock(return_value=httpx.Response(400))
    jf = JellyfinClient("http://jf", token="t", user_id="u")
    ids = [str(i) for i in range(150)]
    assert jf.create_collection("C", ids) == {"Id": "c1"}
    assert jf.create_playlist("P", ids, user_id="u") == {"Id": "p1"}
