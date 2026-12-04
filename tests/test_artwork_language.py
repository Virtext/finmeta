"""Artwork selection keeps the language ranking: a higher-voted poster in a
language the operator did not ask for must not beat the preferred language."""
from __future__ import annotations

from finmeta.engine.artwork_selection import select_candidate
from finmeta.sources.candidate import Candidate
from finmeta.sources.ranking import rank_candidates

PREFS = ["en", "en-US", None]


def _c(lang, score, n=0):
    return Candidate(kind="poster", source="tmdb", ref=f"http://x/{lang}{n}.jpg",
                     lang=lang, width=1000, height=1500, score=score)


def test_best_rated_stays_in_the_preferred_language():
    ranked = rank_candidates([_c("ru", 6.0), _c("zh", 5.9), _c("en", 5.2), _c("en", 5.4, 1)], PREFS)
    pick = select_candidate(ranked, preset="best_rated", prefs=PREFS)
    assert pick.lang == "en" and pick.score == 5.4


def test_best_rated_uses_textless_when_no_preferred_language():
    ranked = rank_candidates([_c("ru", 6.0), _c(None, 4.0)], PREFS)
    assert select_candidate(ranked, preset="best_rated", prefs=PREFS).lang is None


def test_best_rated_falls_back_to_other_languages_when_nothing_else():
    ranked = rank_candidates([_c("ru", 6.0), _c("zh", 5.0)], PREFS)
    assert select_candidate(ranked, preset="best_rated", prefs=PREFS).lang == "ru"


def test_random_top_n_pool_skips_unwanted_languages():
    ranked = rank_candidates([_c("en", 5.0), _c("ru", 6.0), _c("zh", 5.9)], PREFS)
    for i in range(6):
        pick = select_candidate(ranked, preset="random_top_n", top_n=3, prefs=PREFS,
                                item_id="it", kind="poster", reshuffle_count=i)
        assert pick.lang == "en"


def test_random_top_n_pool_keeps_preferred_and_textless():
    ranked = rank_candidates([_c("en", 5.0), _c(None, 4.0), _c("ru", 6.0)], PREFS)
    picks = {select_candidate(ranked, preset="random_top_n", top_n=3, prefs=PREFS,
                              item_id="it", kind="poster", reshuffle_count=i).lang
             for i in range(4)}
    assert picks == {"en", None}


def test_without_prefs_behaviour_is_unchanged():
    ranked = rank_candidates([_c("ru", 6.0), _c("en", 5.0)], PREFS)
    assert select_candidate(ranked, preset="best_rated").lang == "ru"
