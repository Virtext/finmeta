"""Candidate routes: list candidates (with proxy URLs), select, and the proxy."""
from __future__ import annotations

import logging
import re
from typing import Optional, Tuple

import httpx
from PIL import Image
from fastapi import APIRouter, Depends, HTTPException, Path as PathParam
from fastapi.responses import Response
from pydantic import BaseModel

from finmeta.config.models import Config
from finmeta.engine.candidate_ref import RefNotAllowed
from finmeta.engine.matching import match_item
from finmeta.engine.paths import existing_artwork, movie_dir, show_dir
from finmeta.engine.plan_builder import (
    SEASON_KIND_PREFIX, _artwork_langs, _resolve_item_library, jellyfin_seasons,
    season_poster_stem,
)
from finmeta.engine.scanner import ARTWORK_FILENAMES
from finmeta.sources.candidate import Candidate
from finmeta.sources.ranking import rank_candidates
from finmeta.sources.tmdb import TmdbError
from finmeta.engine.resolution import collect_candidates
from finmeta.jellyfin_client.types import Item

from finmeta.api import proxy as proxy_mod
from finmeta.api.deps import get_ctx
from finmeta.api.state import AppContext

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["candidates"])


def _media_type(item: Item) -> str:
    return "movie" if item.type == "Movie" else "tvshow"


def _artwork_kinds(lib) -> list:
    kinds = []
    art = lib.artwork
    for k in ("poster", "backdrop", "logo", "landscape"):
        if getattr(art, k, False):
            kinds.append(k)
    # season_posters: one group per season, see season_candidates.
    # episode_thumbs is Reserved (config/models.py TvArtwork.episode_thumbs'
    # own help text: "Finmeta does not write episode thumbnails yet") --
    # plan_builder has no write path for this kind, so offering it here
    # let an operator pick a candidate that then silently went nowhere.
    # SPEC_S13.md S13b item 5.
    if lib.theme_song:
        kinds.append("theme_song")
    return kinds


def _default_candidates_provider(
    item, cfg: Config, jf, tmdb, sources, mapper,
) -> Tuple[dict, Optional[int]]:
    mt = _media_type(item)
    match = match_item(item, tmdb, mt, cfg.language)
    if match.tmdb_id is None:
        return {}, None
    # Must be the SAME resolution plan_builder.build_plan uses (path-prefix
    # match against this item's real Jellyfin library, see
    # _resolve_item_library's docstring) -- this used to be a much cruder
    # "first configured library of the right movies/tvshows type", which
    # silently picked the WRONG library's artwork-kind settings whenever
    # more than one library of that type was configured (not a contrived
    # case: reported live with three tvshows-type libraries configured at
    # once). Candidates for a kind that library doesn't actually enable
    # (or candidates computed using a DISABLED library's empty kind list)
    # never show up -- looked exactly like "poster/backdrop/logo won't load
    # at all" for any library that wasn't the one this happened to pick.
    _, lib = _resolve_item_library(item, jf, cfg)
    kinds = _artwork_kinds(lib) if lib is not None else []
    lang, fallback = _artwork_langs(tmdb, "movie" if mt == "movie" else "tv", match.tmdb_id,
                                    None, cfg.language, cfg.artwork_language_fallback)
    by_kind = collect_candidates(
        sources, cfg.sources.precedence, mt, match.tmdb_id, kinds, lang, fallback)
    base = (movie_dir if mt == "movie" else show_dir)(item, mapper) if mapper is not None else None
    if base is not None:
        for kind in kinds:
            by_kind.setdefault(kind, []).extend(_folder_candidates(base, kind))
    return by_kind, match.tmdb_id


def _folder_candidates(base, kind: str) -> list:
    """Artwork already in the media folder (Sonarr/Radarr/Jellyfin files), listed
    after provider candidates so the automatic pick is unchanged.

    Finmeta's own output file (poster.jpg etc.) is left out: once applied it may
    carry overlay badges, and picking it as a base would stamp badges twice.
    """
    own = ARTWORK_FILENAMES.get(kind)
    out = []
    for f in existing_artwork(base, kind):
        if f.name == own:
            continue
        w = h = None
        try:
            with Image.open(f) as im:  # header only, no full decode
                w, h = im.size
        except Exception:  # noqa: S110 -- dimensions are cosmetic in the picker
            pass
        out.append(Candidate(kind=kind, source="folder", ref=str(f), lang=None,
                             width=w, height=h, score=0.0))
    return out


def _candidate_view(c: Candidate, kind: str, selected: bool) -> dict:
    return {
        "kind": kind, "source": c.source, "ref": c.ref,
        "proxy_url": f"/api/proxy/{proxy_mod.encode_token(c.kind, c.ref)}",
        "thumb_url": "/api/proxy/" + proxy_mod.encode_token(
            c.kind, proxy_mod.thumb_ref(c.kind, c.ref)),
        "lang": c.lang, "width": c.width, "height": c.height,
        "score": c.score, "selected": selected,
    }


@router.get("/items/{item_id}/candidates")
def candidates(item_id: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    cfg = ctx.config
    jf = ctx.make_jellyfin(cfg)
    tmdb = ctx.make_tmdb(cfg)
    sources = ctx.make_sources(cfg)
    mapper = ctx.make_mapper(cfg)
    try:
        item = jf.get_item(item_id)
        provider = ctx._candidates_provider or _default_candidates_provider
        by_kind, tmdb_id = provider(item, cfg, jf, tmdb, sources, mapper)
    finally:
        jf.close()
        try:
            tmdb.close()
        except Exception:  # noqa: S110 -- best-effort connection close, nothing to act on
            pass

    out = []
    # S9d5: kinds the plan/apply pipeline has locked (first successful
    # apply) -- it skips source resolution for these entirely; shown here so
    # the operator knows reshuffle/override is the only way to change them.
    locked_kinds = sorted(k for k in by_kind if ctx.overrides.get_lock(item_id, k))
    for kind, lst in by_kind.items():
        ovr = ctx.overrides.get(item_id, kind)
        sel_ref = ovr["ref"] if ovr else next((c.ref for c in lst if c.source != "folder"), None)
        for c in lst:
            out.append(_candidate_view(c, c.kind, c.ref == sel_ref))
    return {"item_id": item_id, "tmdb_id": tmdb_id, "candidates": out, "locked_kinds": locked_kinds}


@router.get("/items/{item_id}/seasons")
def seasons(item_id: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    """The seasons this series has in Jellyfin, for picking a poster per season.

    Empty for a movie and for a library with season posters turned off.
    """
    jf = ctx.make_jellyfin()
    try:
        item = jf.get_item(item_id)
        if item.type != "Series":
            return {"seasons": []}
        _, lib = _resolve_item_library(item, jf, ctx.config)
        if lib is None or not getattr(lib.artwork, "season_posters", False):
            return {"seasons": []}
        rows = jellyfin_seasons(jf, item_id)
    finally:
        jf.close()
    return {"seasons": [{
        "number": s.index_number, "name": s.name, "item_id": s.id,
        "poster_tag": s.image_tags.get("Primary"),
        "picked": ctx.overrides.get(item_id, f"{SEASON_KIND_PREFIX}{s.index_number}") is not None,
    } for s in rows]}


@router.get("/items/{item_id}/seasons/{number}/candidates")
def season_candidates(item_id: str, number: int = PathParam(ge=0),
                      ctx: AppContext = Depends(get_ctx)) -> dict:
    """Posters for one season. Loaded per season: a series can have dozens."""
    cfg = ctx.config
    jf, tmdb = ctx.make_jellyfin(cfg), ctx.make_tmdb(cfg)
    try:
        match = match_item(jf.get_item(item_id), tmdb, "tvshow", cfg.language)
        if match.tmdb_id is None:
            return {"candidates": []}
        lang, fallback = _artwork_langs(tmdb, "tv", match.tmdb_id, None,
                                        cfg.language, cfg.artwork_language_fallback)
        try:
            found = tmdb.season_images(match.tmdb_id, number, kinds=("poster",))
        except TmdbError as exc:  # TMDb numbers its seasons differently, or lacks this one
            logger.info("no TMDb images for tv/%s season %s: %s", match.tmdb_id, number, exc)
            found = []
    finally:
        jf.close()
        tmdb.close()
    local = ctx.make_sources(cfg).get("local")
    if local is not None:
        found += [c for c in local.candidates_for(match.tmdb_id, ["season_poster"])
                  if c.ref.endswith(f"/{season_poster_stem(number)}.jpg")]
    kind = f"{SEASON_KIND_PREFIX}{number}"
    picked = ctx.overrides.get(item_id, kind) or {}
    ranked = rank_candidates(found, [lang, *(fallback or [])])
    return {"candidates": [_candidate_view(c, kind, c.ref == picked.get("ref")) for c in ranked]}


class CandidateSelection(BaseModel):
    kind: str
    ref: Optional[str] = None
    source: Optional[str] = None


@router.put("/items/{item_id}/candidates")
def select_candidate(item_id: str, body: CandidateSelection,
                     ctx: AppContext = Depends(get_ctx)) -> dict:
    try:
        ctx.set_candidate(item_id, body.kind, body.ref, body.source)
    except RefNotAllowed as exc:
        # The ref violates engine.candidate_ref's policy (audit 2026-11-11
        # "A1") -- never stored. 422, not 403/404: this is a malformed
        # request, not a resource-existence question, and the UI only ever
        # builds this ref from refs it got out of the plan/candidates API
        # itself, so a legitimate client should never hit this.
        raise HTTPException(status_code=422, detail=f"candidate ref not allowed: {exc}") from exc
    # Without this, ctx.get_plan() right below returns whatever this item's
    # plan was cached as BEFORE the override above was set (AppContext.get_plan
    # keys its cache on (generation, scope) and a bare override write never
    # bumps the generation) -- the response (and so the UI, which renders
    # straight from it) silently kept showing the old selection. The three
    # sibling override endpoints (skip_kind, unskip_kind, reshuffle, all
    # below) already call this; this one was the one missing it. Reported
    # live: "clicking poster/backdrop/logo candidates doesn't switch
    # anything, even with dry_run off."
    ctx.invalidate_plans()
    try:
        plan = ctx.get_plan(item_id=item_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"plan recompute failed: {exc}") from exc
    item = next((ip for ip in plan.items if ip.item_id == item_id), None)
    return {
        "ok": True, "item_id": item_id, "kind": body.kind,
        "selected": body.ref,
        "item_plan": item.model_dump() if item is not None else None,
    }


class SkipKindsRequest(BaseModel):
    kind: str


@router.post("/items/{item_id}/skip-kinds")
def skip_kind(item_id: str, body: SkipKindsRequest,
              ctx: AppContext = Depends(get_ctx)) -> dict:
    """S9d4b per-row handler: skip a file kind for this item.

    The kind is dropped from the plan (no file written) until unskipped.
    """
    ctx.overrides.set_skip(item_id, body.kind)
    ctx.invalidate_plans()
    return {"ok": True, "item_id": item_id, "kind": body.kind,
            "skipped": ctx.overrides.skipped_kinds(item_id)}


@router.delete("/items/{item_id}/skip-kinds/{kind}")
def unskip_kind(item_id: str, kind: str,
                ctx: AppContext = Depends(get_ctx)) -> dict:
    """S9d4b per-row handler: undo a skip for this item/kind."""
    removed = ctx.overrides.clear_skip(item_id, kind)
    ctx.invalidate_plans()
    return {"ok": True, "item_id": item_id, "kind": kind,
            "removed": removed,
            "skipped": ctx.overrides.skipped_kinds(item_id)}


# 2.4 metadata field locks. Finmeta-side only: the frozen value goes into
# Finmeta's own NFO; Jellyfin's LockData/LockedFields are never touched.
FIELD_LOCK_FIELDS = ("title", "originaltitle", "genres", "plot", "premiered", "mpaa")


def _current_fields(item) -> dict:
    """What the media server shows now, per lockable NFO field."""
    return {"title": item.name or None, "originaltitle": item.original_title or None,
            "genres": list(item.genres) or None, "plot": item.overview or None,
            "premiered": (item.premiere_date or "")[:10] or None,
            "mpaa": item.official_rating or None}


def _field_lock_state(item_id: str, ctx: AppContext) -> dict:
    jf = ctx.make_jellyfin(ctx.config)
    try:
        item = jf.get_item(item_id)
    except Exception as exc:  # noqa: BLE001 -- server unreachable, unknown id, ...
        raise HTTPException(status_code=502, detail=ctx.redact(str(exc))) from None
    finally:
        jf.close()
    return {"item_id": item_id, "fields": list(FIELD_LOCK_FIELDS),
            "current": _current_fields(item), "locked": ctx.overrides.field_locks(item_id)}


@router.get("/items/{item_id}/field-locks")
def get_field_locks(item_id: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    return _field_lock_state(item_id, ctx)


@router.put("/items/{item_id}/field-locks/{field}")
def lock_field(item_id: str, field: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Freeze the field at the value the server shows now; Finmeta's NFO keeps
    writing that value instead of the source's until unlocked."""
    if field not in FIELD_LOCK_FIELDS:
        raise HTTPException(status_code=404, detail=f"unknown field {field!r}")
    state = _field_lock_state(item_id, ctx)
    value = state["current"][field]
    if value is None:
        raise HTTPException(status_code=409, detail=f"{field} is empty on the server; nothing to keep")
    ctx.overrides.set_field_lock(item_id, field, value)
    ctx.invalidate_plans()
    state["locked"] = ctx.overrides.field_locks(item_id)
    return state


@router.delete("/items/{item_id}/field-locks/{field}")
def unlock_field(item_id: str, field: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    ctx.overrides.clear_field_lock(item_id, field)
    ctx.invalidate_plans()
    return {"item_id": item_id, "locked": ctx.overrides.field_locks(item_id)}


class ReshuffleRequest(BaseModel):
    kinds: list[str]


@router.post("/items/{item_id}/reshuffle")
def reshuffle(item_id: str, body: ReshuffleRequest,
              ctx: AppContext = Depends(get_ctx)) -> dict:
    """S9d4a step 2: bump per-kind reshuffle counters so the deterministic
    ``random_top_n`` preset picks a different candidate on re-plan.

    S9d5 ("re-pick once", built on top of this existing endpoint per
    CLAUDE.md): also clears any artwork lock for the kind. Once an item+kind
    has been successfully applied, it is locked (``OverrideStore.set_lock``)
    and ``engine.plan_builder`` skips source resolution for it entirely --
    bumping the counter alone would have no visible effect without also
    breaking that lock so the next plan/apply actually re-resolves.
    """
    counts = {}
    for kind in body.kinds:
        counts[kind] = ctx.overrides.increment_reshuffle(item_id, kind)
        ctx.overrides.clear_lock(item_id, kind)
    ctx.invalidate_plans()
    return {"ok": True, "item_id": item_id, "counts": counts}


@router.get("/proxy/{token}")
def proxy(token: str, ctx: AppContext = Depends(get_ctx)) -> Response:
    kind, ref = proxy_mod.decode_token(token)
    if not ref:
        raise HTTPException(status_code=404, detail="bad proxy token")
    try:
        data, ctype = proxy_mod.fetch(kind, ref, allowed_roots=ctx.proxy_roots())
    except proxy_mod.RefNotAllowed as exc:
        # The token is client-minted (see api.proxy's module docstring), so a
        # disallowed ref is a policy rejection, not a server fault. The reason
        # is logged; the client is told only that it was refused, so the route
        # is not a path/host existence oracle.
        logger.warning("proxy refused ref %r: %s", ref, exc)
        raise HTTPException(status_code=403, detail="candidate ref not allowed") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="candidate not found") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"upstream fetch failed: {exc}") from exc
    # A token is a deterministic encoding of (kind, ref) -- the same token
    # always resolves to the same bytes, so it's safe (and was previously
    # missing entirely) to let the browser cache it instead of re-fetching
    # on every render. Candidate grids can carry 50-100+ live-proxied
    # thumbnails (see CandidatePicker.tsx); with zero cache headers, any
    # re-render that remounts an <img> (switching tabs, selecting another
    # candidate and getting the list back, etc.) re-fetched every one of
    # them from scratch -- reported live as thumbnails visibly reloading/
    # "jumping" every time something nearby changed.
    return Response(content=data, media_type=ctype,
                    headers={"Cache-Control": "public, max-age=86400"})


@router.get("/proxy/overlay/{digest}")
def proxy_overlay(digest: str, ctx: AppContext = Depends(get_ctx)) -> Response:
    """Serve the rendered-overlay bytes for a poster ``FileWrite``'s content_sha256.

    The plain ``/proxy/{token}`` route above serves ``source_ref``, which
    ``engine.overlay.overlay_file_write`` deliberately keeps pointed at the
    PRE-overlay original (O7: so a later re-run never composites badges onto
    an already-overlaid image). That means the UI's poster preview was
    showing the un-overlaid candidate even right after a real Apply had
    written the overlaid version to disk -- reported live 2026-10-31. The
    overlaid bytes themselves are already cached by this exact digest during
    ``build_plan`` (every poster ``FileWrite``'s ``content_sha256`` IS an
    overlay-cache key); this route is the read side of that same cache, not
    a new render path.
    """
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise HTTPException(status_code=404, detail="bad digest")
    from finmeta.engine.overlay import read_overlay_cache
    data = read_overlay_cache(digest, config_dir=ctx.config_dir)
    if data is None:
        # Pruned, or the plan was built before the cache existed -- the
        # caller (PreviewPane) falls back to the plain candidate proxy.
        raise HTTPException(status_code=404, detail="overlay not cached")
    return Response(content=data, media_type="image/jpeg",
                    headers={"Cache-Control": "public, max-age=86400, immutable"})


__all__ = ["router"]
