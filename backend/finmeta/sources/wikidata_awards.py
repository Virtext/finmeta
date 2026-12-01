"""Award winners from Wikidata (operator 2026-12-01: Oscars + Palme d'Or).

One public SPARQL query per award (no key) returns the TMDb movie ids of
every winning work: the work's own ``P166`` (award received), or a person's
``P166`` with qualifier ``P1686`` (for work) -- acting/directing awards sit on
the person. Matching against the library happens locally on TMDb id; nothing
about the library is ever sent. Coverage measured 2026-12-01: Best Picture
98, Director 97, Actor 100, Actress 101, Palme d'Or 89 works with a TMDb id.
"""
from __future__ import annotations

import re
from typing import Optional, Set

import httpx

from finmeta.sources.cache import SqliteCache

SPARQL_URL = "https://query.wikidata.org/sparql"
# Neutral on purpose (no project name); Wikidata only asks for a non-default agent.
USER_AGENT = "Mozilla/5.0 (compatible; metadata-collections/1.0)"
AWARD_TTL = 7 * 24 * 3600
_QID = re.compile(r"^Q\d+$")

_QUERY = """SELECT DISTINCT ?tmdb WHERE {
  { ?work p:P166 ?st . ?st ps:P166 wd:%(qid)s . }
  UNION
  { ?person p:P166 ?st . ?st ps:P166 wd:%(qid)s ; pq:P1686 ?work . }
  ?work wdt:P4947 ?tmdb .
}"""


def award_winner_tmdb_ids(qid: str, cache: Optional[SqliteCache] = None,
                          http_client: Optional[httpx.Client] = None) -> Set[int]:
    """TMDb movie ids of the award's winners. Raises on network/HTTP errors
    (the caller then leaves that collection as it is)."""
    if not _QID.match(qid):
        raise ValueError(f"not a Wikidata item id: {qid!r}")
    key = f"wikidata:award_winners:{qid}"
    if cache is not None:
        hit = cache.get(key)
        if hit is not None:
            return set(hit)
    client = http_client or httpx.Client(timeout=60.0)
    try:
        resp = client.get(SPARQL_URL, params={"query": _QUERY % {"qid": qid}},
                          headers={"Accept": "application/sparql-results+json",
                                   "User-Agent": USER_AGENT})
        resp.raise_for_status()
        ids = set()
        for row in resp.json()["results"]["bindings"]:
            val = (row.get("tmdb") or {}).get("value", "")
            if val.isdigit():
                ids.add(int(val))
    finally:
        if http_client is None:
            client.close()
    if cache is not None and ids:  # an empty answer is not cached: retry next run
        cache.set(key, sorted(ids), AWARD_TTL)
    return ids


__all__ = ["award_winner_tmdb_ids", "AWARD_TTL"]
