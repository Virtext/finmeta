"""The assistant (3.0): ask for a proposal, look up a title, suggest a match, list the models for its setup."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from finmeta.api.deps import get_ctx, upstream_error
from finmeta.api.routes_candidates import _current_fields, _match_choice, _server_item
from finmeta.api.state import AppContext
from finmeta.engine import assistant, scan_store
from finmeta.engine.duplicates import compare
from finmeta.engine.nfo import certifications, nfo_owned_elsewhere
from finmeta.engine.paths import movie_dir, show_dir
from finmeta.engine.plan_builder import _resolve_item_library
from finmeta.jellyfin_client.types import Item
from finmeta.sources.tmdb import TmdbError

router = APIRouter(prefix="/api/assistant", tags=["assistant"])


class Message(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(max_length=8000)


class Question(BaseModel):
    text: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    history: List[Message] = Field(default=[], max_length=20)


@router.post("")
def ask(body: Question, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Turn a sentence into a proposal, or look up a title and explain it. Writes nothing."""
    cfg = ctx.config
    if not (cfg.assistant.enabled and cfg.assistant.url and cfg.assistant.model):
        raise HTTPException(status_code=409, detail="the assistant is off, or has no address or model yet")
    scan = scan_store.latest_scan(ctx.db_path)
    health = checks = None
    if scan:
        health = scan_store.scan_health(ctx.db_path, scan["scan_id"])
        checks = scan_store.scan_counts(ctx.db_path, scan["scan_id"])["by_check"]
    history = [(m.role, m.text) for m in body.history]
    try:
        out = assistant.propose(cfg, ctx.resolve_secret("assistant_key"), body.text, health, checks or {}, history)
        return _about_title(ctx, body.text, history, out["proposal"]) if out["action"] == "title" else out
    except assistant.AssistantError as exc:
        raise HTTPException(status_code=502, detail=ctx.redact(str(exc))) from exc


def _plain(title: str) -> str:
    return " ".join(re.findall(r"\w+", title.casefold()))


def _find_titles(ctx: AppContext, jf: Any, title: str, year: Optional[int]) -> List[Tuple[str, Item]]:
    """The titles on the server that fit best, with the name of their library. At most three."""
    libs = [lib for lib in jf.get_libraries() if (lib.collection_type or "mixed") in ("movies", "tvshows", "mixed")]

    def search(q: str) -> List[Tuple[str, Item]]:
        return [(lib.name, i) for lib in libs for i in jf.get_items_page(
            parent_id=lib.item_id, include_item_types=["Movie", "Series"], search_term=q, limit=20).items]

    names, hits = [title], search(title) or search(_plain(title))
    if not hits:            # the server may show it under its original or its translated title
        try:
            with ctx.make_tmdb() as tmdb:
                for r in (tmdb.search_movies(title, language=ctx.config.language)[:2]
                          + tmdb.search_tv(title, language=ctx.config.language)[:2]):
                    names += [n for n in (r.get("title") or r.get("name"),
                                          r.get("original_title") or r.get("original_name")) if n]
        except TmdbError:   # then only what the server itself found
            pass
        for name in dict.fromkeys(names[1:]):
            hits += search(name)
    wanted = {_plain(n) for n in names}

    def distance(hit: Tuple[str, Item]) -> Tuple[bool, bool, int]:
        return (_plain(hit[1].name) not in wanted, bool(year) and hit[1].production_year != year, len(hit[1].name))

    best = sorted({i.id: (lib, i) for lib, i in hits}.values(), key=distance)
    exact = [h for h in best if not distance(h)[0]]
    return [(lib, jf.get_item(i.id)) for lib, i in (exact or best)[:3]]


def _not_written(ctx: AppContext, jf: Any, item: Item) -> Optional[str]:
    """Why a corrected field would not reach the server, or None when Finmeta writes this title's metadata."""
    name, lib = _resolve_item_library(item, jf, ctx.config)
    if lib is None or not lib.enabled:
        return "Finmeta does not manage the library this title is in"
    if not lib.metadata.enabled:
        return f"writing metadata is turned off for the library {name}"
    movie, mapper = item.type == "Movie", ctx.make_mapper(ctx.config)
    folder = (movie_dir if movie else show_dir)(item, mapper) if mapper is not None else None
    if folder is None:
        return "Finmeta does not have access to the folder of this title"
    if nfo_owned_elsewhere(folder / ("movie.nfo" if movie else "tvshow.nfo")):
        return "another program (Radarr, Sonarr or the media server) owns the NFO of this title"
    return None


def _about_title(ctx: AppContext, text: str, history: assistant.History, wanted: Dict[str, Any]) -> dict:
    cfg, key = ctx.config, ctx.resolve_secret("assistant_key")
    jf = ctx.make_jellyfin()
    try:
        found = _find_titles(ctx, jf, wanted["title"], wanted["year"])
        blocked = [_not_written(ctx, jf, item) for _, item in found]
        place = _plain(wanted["place"])
        sections = [c for c in jf.get_collections() if place in _plain(c.name)][:2] if place else []
        rows = []
        for nr, ((library, item), why_not) in enumerate(zip(found, blocked, strict=True), 1):
            now = _current_fields(item)
            rows.append({
                "nr": nr, **assistant.title_facts(item), "library": library,
                **{**now, "plot": (now["plot"] or "")[:300]},
                "values the user already keeps in Finmeta": ctx.overrides.field_locks(item.id),
                "a corrected value would reach the server": why_not is None or f"no: {why_not}",
                **{f"in the collection {c.name}": jf.collection_has(c.id, item.id) for c in sections},
                "TMDb match": _match_facts(ctx, item)})
    except Exception as exc:
        raise upstream_error(ctx, exc, f"{cfg.server.type} error: ") from exc
    finally:
        jf.close()
    a = assistant.explain_title(cfg.assistant, key, text, history,
                                {"looked for": wanted["title"],
                                 "countries set to go first for age ratings": cfg.age_rating_countries,
                                 "found on the server": rows}, len(rows),
                                wanted["language"])
    out = {"reply": a["reply"], "action": "title", "proposal": None}
    if a["index"] is None:
        return out
    (library, item), current = found[a["index"]], _current_fields(found[a["index"]][1])
    fields = {f: v for f, v in a["fields"].items() if v != current[f]}
    match, why = _suggestion(ctx, _server_item(ctx, item.id)) if a["wrong_match"] else (None, "")
    if match and str(match["tmdb_id"]) == item.tmdb_id():
        match = None
    if fields or match:
        out["proposal"] = {"item_id": item.id, "name": item.name, "library": library, "current": current,
                           "fields": fields, "match": match, "why": why, "not_written": blocked[a["index"]]}
    return out


def _match_facts(ctx: AppContext, item: Item) -> Optional[dict]:
    if not (item.tmdb_id() or "").isdecimal():
        return None
    try:
        with ctx.make_tmdb() as tmdb:
            d = (tmdb.movie_details if item.type == "Movie" else tmdb.tv_details)(
                int(item.tmdb_id()), language=ctx.config.language)
    except TmdbError:
        return None
    c = _match_choice(d)
    return {"title": c["title"], "year": c["year"], "description": c["overview"][:300],
            "genres": [g["name"] for g in d.get("genres") or []], "age rating per country": certifications(d)}


def _suggestion(ctx: AppContext, item: Item) -> Tuple[Optional[dict], str]:
    """Which TMDb title the item probably is, and why. ``item`` with the server's own id."""
    cfg, movie, lang, server_id = ctx.config.assistant, item.type == "Movie", ctx.config.language, item.tmdb_id() or ""
    key, facts = ctx.resolve_secret("assistant_key"), assistant.title_facts(item)
    try:
        titles = assistant.search_titles(cfg, key, facts)
        found = []
        with ctx.make_tmdb() as tmdb:
            for title in dict.fromkeys([*titles, item.name]):
                found += (tmdb.search_movies if movie else tmdb.search_tv)(title, year=None, language=lang)[:6]
            if server_id.isdecimal():      # the match it has now may be right after all
                try:
                    found.append((tmdb.movie_details if movie else tmdb.tv_details)(int(server_id), language=lang))
                except TmdbError:
                    pass
        choices = list({r["id"]: _match_choice(r) for r in found}.values())
        return assistant.pick_title(cfg, key, facts, choices) if choices else (None, "")
    except assistant.AssistantError as exc:
        raise HTTPException(status_code=502, detail=ctx.redact(str(exc))) from exc
    except TmdbError as exc:
        raise HTTPException(status_code=502, detail=ctx.redact(f"TMDb error: {exc}")) from exc


def _titles_allowed(ctx: AppContext) -> None:
    cfg = ctx.config.assistant
    if not (cfg.enabled and cfg.url and cfg.model and cfg.suggest_matches):
        raise HTTPException(status_code=409, detail="match suggestions are off, turn them on under Assistant")


@router.post("/match/{item_id}")
def suggest_match(item_id: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Which TMDb title one item probably is. Changes nothing: the user accepts
    with PUT /api/items/{id}/match."""
    _titles_allowed(ctx)
    item = _server_item(ctx, item_id)
    server_id = item.tmdb_id() or ""
    wrong, right = ctx.overrides.id_fixes().get(item_id, (None, None))
    out = {"server_id": server_id, "fixed_id": right if wrong == server_id else None, "suggestion": None, "why": ""}
    if not out["fixed_id"]:
        out["suggestion"], out["why"] = _suggestion(ctx, item)
    return out


#: Findings that a right match settles. Missing artwork without a fix is there because the title has no match.
_MATCH_CHECKS = ("metadata.no_provider_id", "metadata.tmdb_unmatched", "metadata.year_mismatch")


class Review(BaseModel):
    finding_ids: List[int] = Field(min_length=1, max_length=20)


@router.post("/review/{scan_id}")
def review(scan_id: str, body: Review, ctx: AppContext = Depends(get_ctx)) -> dict:
    """What to do with Health's findings about ONE title. Changes nothing: the user approves, and each
    decision then goes through the same routes as by hand (fix match, fix, ignore)."""
    _titles_allowed(ctx)
    if scan_store.get_scan(ctx.db_path, scan_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown scan {scan_id!r}")
    rows = scan_store.findings_by_ids(ctx.db_path, scan_id, body.finding_ids)
    if not rows:
        raise HTTPException(status_code=404, detail="these findings are gone, scan again")
    if len({r["item_id"] for r in rows}) != 1 or not rows[0]["item_id"]:
        raise HTTPException(status_code=422, detail="the findings must be about one title")
    item = _server_item(ctx, rows[0]["item_id"])
    matching = [r for r in rows if r["check_code"] in _MATCH_CHECKS
                or (r["check_code"].startswith("artwork.") and r["fix_kind"] == "external")]
    out = [_judge_match(ctx, item, [r["id"] for r in matching])] if matching else []
    if others := [r for r in rows if r not in matching]:
        out += _judge(ctx, item, others)
    return {"decisions": out}


def _decision(item: Item, finding_ids: List[int], do: str, why: str, sure: bool = True,
              match: Optional[dict] = None) -> dict:
    return {"item_id": item.id, "item_name": item.name, "finding_ids": finding_ids, "do": do, "why": why,
            "sure": sure, "match": match}


def _judge_match(ctx: AppContext, item: Item, ids: List[int]) -> dict:
    server_id = item.tmdb_id() or ""
    if ctx.overrides.id_fixes().get(item.id, (None, None))[0] == server_id:
        return _decision(item, ids, "advice", "You have already picked the right title. Scan again to see the result.")
    match, why = _suggestion(ctx, item)
    if match is None:
        return _decision(item, ids, "advice", f"No title clearly fits. Open it and use Fix match. {why}".strip())
    if str(match["tmdb_id"]) == server_id:
        return _decision(item, ids, "ignore", f"The match is right. {why}".strip())
    return _decision(item, ids, "match", why, match=match)


def _judge(ctx: AppContext, item: Item, rows: List[dict]) -> List[dict]:
    members = [m["item_id"] for r in rows for m in (r["detail"] or {}).get("members") or []]
    jf = ctx.make_jellyfin()
    try:
        items = [jf.get_item(i) for i in list(dict.fromkeys([item.id, *members]))[:5]]
        files: List[dict] = []
        if any(r["check_code"].startswith(("duplicates.", "media.")) for r in rows) and item.type == "Movie":
            table = compare(jf, ctx.make_mapper(), [], [i.id for i in items])
            nr = {i.id: n for n, i in enumerate(items, 1)}
            files = [{"title nr": nr.get(f["item_id"]), **{r["label"]: r["values"][n] for r in table["rows"]
                                                           if r["key"] != "radarr"}}
                     for n, f in enumerate(table["files"][:10])]
    except Exception as exc:
        raise upstream_error(ctx, exc, f"{ctx.config.server.type} error: ") from exc
    finally:
        jf.close()
    facts = {"titles": [{"nr": n, **assistant.title_facts(i), "genres": i.genres, "TMDb match": _match_facts(ctx, i)}
                        for n, i in enumerate(items, 1)], "files": files}
    try:
        said, wrong = assistant.review_findings(
            ctx.config.assistant, ctx.resolve_secret("assistant_key"), facts, rows, len(items))
    except assistant.AssistantError as exc:
        raise HTTPException(status_code=502, detail=ctx.redact(str(exc))) from exc
    out = [_decision(item, [r["id"]], s["do"], s["why"], s["sure"]) for r, s in zip(rows, said, strict=True)]
    twins = [r["id"] for r in rows if r["check_code"].startswith("duplicates.")]
    if wrong is not None and twins:       # two films, not two copies: the right match settles it
        fix = _judge_match(ctx, _server_item(ctx, items[wrong].id), twins)
        if fix["do"] == "ignore":         # the two answers disagree, so leave it to the user
            fix["do"] = "advice"
        out = [fix] + [d for d in out if d["finding_ids"][0] not in twins]
    return out


@router.get("/models")
def models(ctx: AppContext = Depends(get_ctx)) -> dict:
    """The models the configured server offers; also the connection test."""
    if not ctx.config.assistant.url:
        raise HTTPException(status_code=409, detail="save the address first")
    try:
        return {"models": assistant.list_models(ctx.config.assistant, ctx.resolve_secret("assistant_key"))}
    except assistant.AssistantError as exc:
        raise HTTPException(status_code=502, detail=ctx.redact(str(exc))) from exc


__all__ = ["router"]
