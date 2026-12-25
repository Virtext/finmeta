"""Golden-file tests for NFO XML generation (SPEC §7, O4).

2 movies + 1 TV show. Compares generated NFO bytes against golden files.
"""
from __future__ import annotations

from pathlib import Path


import pytest

from finmeta.engine.nfo import movie_nfo, tvshow_nfo

GOLDEN = Path(__file__).parent / "golden" / "nfo"

MOVIE_FIELDS = [
    "title", "originaltitle", "sorttitle", "year", "premiered",
    "plot", "tagline", "runtime", "mpaa", "genres", "studios", "rating",
]
TV_FIELDS = [
    "title", "originaltitle", "sorttitle", "year", "premiered",
    "plot", "status", "genres", "studios", "rating",
]

# ---------------------------------------------------------------------------
# Fixture data (mirrors TMDb API response structure)
# ---------------------------------------------------------------------------

MATRIX = {
    "title": "The Matrix",
    "original_title": "The Matrix",
    "release_date": "1999-03-30",
    "overview": (
        "Set in the 22nd century, The Matrix tells the story of a computer "
        "hacker who joins a group of rebels who fight against the machines "
        "that have enslaved humanity."
    ),
    "tagline": "Welcome to the Real World",
    "runtime": 136,
    "vote_average": 8.2,
    "imdb_id": "tt0133093",
    "genres": [{"id": 28, "name": "Action"}, {"id": 878, "name": "Science Fiction"}],
    "production_companies": [
        {"name": "Village Roadshow Pictures"},
        {"name": "Warner Bros. Pictures"},
    ],
}

PULP = {
    "title": "Pulp Fiction",
    "original_title": "Pulp Fiction",
    "release_date": "1994-09-14",
    "overview": (
        "A burger-loving hit man, his pilot partner, and their fixer "
        "associate perform odd jobs for their mysterious employer."
    ),
    "tagline": "The world is yours",
    "runtime": 154,
    "vote_average": 8.5,
    "imdb_id": "tt0110912",
    "genres": [{"id": 53, "name": "Crime"}, {"id": 18, "name": "Drama"}],
    "production_companies": [
        {"name": "A Band Apart"},
        {"name": "Dimension Films"},
    ],
}

BREAKING_BAD = {
    "name": "Breaking Bad",
    "original_name": "Breaking Bad",
    "first_air_date": "2008-01-20",
    "overview": (
        "A high school chemistry teacher diagnosed with inoperable lung "
        "cancer turns to manufacturing and selling methamphetamine."
    ),
    "status": "Ended",
    "vote_average": 8.9,
    "imdb_id": "tt0903747",
    "genres": [{"id": 18, "name": "Drama"}, {"id": 80, "name": "Crime"}],
    "production_companies": [{"name": "Sony Pictures Television"}],
}


def _compare(golden_name: str, actual: bytes) -> None:
    golden = (GOLDEN / golden_name).read_bytes()
    assert actual == golden, (
        f"NFO mismatch for {golden_name}:\n"
        f"--- expected ---\n{golden.decode()}\n"
        f"--- actual ---\n{actual.decode()}"
    )


class TestMovieNfo:
    def test_matrix(self):
        actual = movie_nfo(MATRIX, 603, MOVIE_FIELDS)
        _compare("movie_matrix.xml", actual)

    def test_pulp_fiction(self):
        actual = movie_nfo(PULP, 680, MOVIE_FIELDS)
        _compare("movie_pulp_fiction.xml", actual)

    def test_lockdata_present(self):
        nfo = movie_nfo(MATRIX, 603, MOVIE_FIELDS)
        assert b"<lockdata>true</lockdata>" in nfo

    def test_uniqueid_tmdb(self):
        nfo = movie_nfo(MATRIX, 603, MOVIE_FIELDS)
        assert b'<uniqueid type="tmdb" default="true">603</uniqueid>' in nfo

    def test_uniqueid_imdb(self):
        nfo = movie_nfo(MATRIX, 603, MOVIE_FIELDS)
        assert b'<uniqueid type="imdb">tt0133093</uniqueid>' in nfo


class TestTvshowNfo:
    def test_breaking_bad(self):
        actual = tvshow_nfo(BREAKING_BAD, 1396, TV_FIELDS)
        _compare("tvshow_breaking_bad.xml", actual)

    def test_lockdata_absent(self):
        # 2026-11-21: a locked series makes Jellyfin lock every new episode
        # (which then never reads its NFO) -- tvshow.nfo must not lock.
        nfo = tvshow_nfo(BREAKING_BAD, 1396, TV_FIELDS)
        assert b"lockdata" not in nfo

    def test_status_field(self):
        nfo = tvshow_nfo(BREAKING_BAD, 1396, TV_FIELDS)
        assert b"<status>Ended</status>" in nfo

    def test_uniqueid_tmdb(self):
        nfo = tvshow_nfo(BREAKING_BAD, 1396, TV_FIELDS)
        assert b'<uniqueid type="tmdb" default="true">1396</uniqueid>' in nfo


class TestCertification:
    """<mpaa> comes from TMDb release_dates (movie) / content_ratings (TV).

    Before 2026-11-28 the movie writer read a key TMDb never returns and the
    TV writer had no mpaa at all, so no NFO ever carried an age rating.
    """

    def test_movie_us_rating_skips_empty_and_other_countries(self):
        data = {**MATRIX, "release_dates": {"results": [
            {"iso_3166_1": "NO", "release_dates": [{"certification": "15"}]},
            {"iso_3166_1": "US", "release_dates": [
                {"certification": "", "type": 1},
                {"certification": "R", "type": 3},
            ]},
        ]}}
        assert b"<mpaa>R</mpaa>" in movie_nfo(data, 603, MOVIE_FIELDS)

    def test_movie_without_us_falls_back_to_gb_with_prefix(self):
        data = {**MATRIX, "release_dates": {"results": [
            {"iso_3166_1": "NO", "release_dates": [{"certification": "15"}]},
            {"iso_3166_1": "US", "release_dates": [{"certification": ""}]},
            {"iso_3166_1": "GB", "release_dates": [{"certification": "12A"}]},
        ]}}
        assert b"<mpaa>GB-12A</mpaa>" in movie_nfo(data, 603, MOVIE_FIELDS)

    def test_movie_other_country_alphabetical(self):
        data = {**MATRIX, "release_dates": {"results": [
            {"iso_3166_1": "NO", "release_dates": [{"certification": "15"}]},
            {"iso_3166_1": "DE", "release_dates": [{"certification": "16"}]},
        ]}}
        assert b"<mpaa>DE-16</mpaa>" in movie_nfo(data, 603, MOVIE_FIELDS)

    def test_movie_no_rating_anywhere_has_no_mpaa(self):
        data = {**MATRIX, "release_dates": {"results": [
            {"iso_3166_1": "US", "release_dates": [{"certification": ""}]}]}}
        assert b"<mpaa>" not in movie_nfo(data, 603, MOVIE_FIELDS)

    def test_tv_without_us_falls_back(self):
        data = {**BREAKING_BAD, "content_ratings": {"results": [
            {"iso_3166_1": "GB", "rating": "15"}]}}
        assert b"<mpaa>GB-15</mpaa>" in tvshow_nfo(data, 1396)

    def test_tv_rating_in_default_fields(self):
        data = {**BREAKING_BAD, "content_ratings": {"results": [
            {"iso_3166_1": "DE", "rating": "16"},
            {"iso_3166_1": "US", "rating": "TV-MA"},
        ]}}
        assert b"<mpaa>TV-MA</mpaa>" in tvshow_nfo(data, 1396)


class TestAgeRatingCountries:
    """3.0: the user's own countries come before US and GB."""
    DATA = {**MATRIX, "release_dates": {"results": [
        {"iso_3166_1": c, "release_dates": [{"certification": v}]}
        for c, v in (("US", "G"), ("GB", "U"), ("DE", "12"), ("SE", "11"))]}}

    @pytest.mark.parametrize("countries,want", [
        ([], b"<mpaa>G</mpaa>"), (["DE"], b"<mpaa>DE-12</mpaa>"), (["NO", "SE", "DE"], b"<mpaa>SE-11</mpaa>"),
        (["NO"], b"<mpaa>G</mpaa>"), (["GB", "DE"], b"<mpaa>GB-U</mpaa>")])
    def test_the_first_country_with_a_rating_wins(self, countries, want):
        assert want in movie_nfo(self.DATA, 603, MOVIE_FIELDS, countries=countries)

    def test_shows_too(self):
        data = {**BREAKING_BAD, "content_ratings": {"results": [
            {"iso_3166_1": "US", "rating": "TV-G"}, {"iso_3166_1": "DE", "rating": "12"}]}}
        assert b"<mpaa>DE-12</mpaa>" in tvshow_nfo(data, 1396, countries=["DE"])

    def test_plan_and_apply_use_the_same_setting(self, tmp_config):
        """The planned NFO hash and the written NFO must agree, or apply refuses the file."""
        from types import SimpleNamespace

        from finmeta.config.models import Config
        from finmeta.engine import executor
        from finmeta.engine.plan import ItemPlan
        cfg = Config(server={"url": "http://x"}, age_rating_countries=["de"])
        tmdb = SimpleNamespace(movie_details=lambda i, language=None: self.DATA)
        item = ItemPlan(item_id="m1", item_name="x", media_type="movie", tmdb_id=603)
        assert b"<mpaa>DE-12</mpaa>" in executor._nfo_bytes(item, cfg, tmdb)

    def test_countries_are_checked_and_tidied(self):
        from finmeta.config.models import Config
        ok = Config(server={"url": "http://x"}, age_rating_countries=[" no", "SE", "NO"])
        assert ok.age_rating_countries == ["NO", "SE"]
        assert Config(server={"url": "http://x"}).age_rating_countries == []
        for bad in (["Norway"], ["N1"], [""], "NO"):
            with pytest.raises(ValueError):
                Config(server={"url": "http://x"}, age_rating_countries=bad)
