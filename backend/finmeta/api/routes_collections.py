"""Preset collection catalog (SPEC S9f2) + collection manager routes."""
from __future__ import annotations

import io
import threading
from collections import OrderedDict
from datetime import date
from typing import Annotated, List, Literal, Optional, Tuple
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from PIL import Image
from pydantic import BaseModel, Field

from finmeta.api.deps import get_ctx
from finmeta.api.routes_backup import _read_capped_body
from finmeta.api.state import AppContext
from finmeta.engine import managed_collections
from finmeta.engine.collection_poster import (
    DESIGN_VERSION, generated_poster, is_image, logo_poster, tmdb_poster_url,
)
from finmeta.engine.collection_presets import (
    KNOWN_PRESETS, KOMETA_IMAGES_BASE, PRESET_ALIASES, SEASONAL_CALENDAR,
)
from finmeta.engine.net import fetch_bytes
from finmeta.jellyfin_client.client import JellyfinError
from finmeta.sources.cache import SqliteCache
from finmeta.sources.tmdb import IMAGE_TTL, cached_collection, cached_details

router = APIRouter(prefix="/api/collection-presets", tags=["collections"])


@router.get("")
def list_collection_presets(ctx: AppContext = Depends(get_ctx)):
    """List the built-in preset collections (seasonal + chart) the operator
    can toggle on in ``Config.collection_presets``."""
    return {
        # Part of the poster preview URLs, so a new design is not served from the browser cache.
        "poster_design": DESIGN_VERSION,
        # Old preset ids -> the preset that took them over (shown as that one ticked).
        "aliases": PRESET_ALIASES,
        "presets": [
            {
                "id": p.id,
                "label": p.label,
                "description": p.description,
                "library_type": p.library_type,
                "kind": p.kind,
                "group": p.group,
            }
            for p in KNOWN_PRESETS.values()
        ],
        # Adaptive Seasonal's calendar, for the per-holiday checkboxes
        # (Config.seasonal_disabled).
        "holidays": [
            {
                "id": h.id,
                "label": h.label,
                "start": list(h.start),
                "end": list(h.end),
                "source": {"genre": "TMDb genre " + ", ".join(h.genres),
                           "keyword": "TMDb keywords: " + ", ".join(h.keywords),
                           "mdblist": "MDBList list (needs an MDBList key)"}[h.match]
                          + (" + TMDb franchises" if h.tmdb_collections else ""),
                "kometa_source": h.kometa_source,
            }
            for h in SEASONAL_CALENDAR
        ],
    }


# -- poster preview (operator 2026-12-01): what a preset's poster looks like ----

_PREVIEWS: "OrderedDict[tuple, bytes]" = OrderedDict()  # small in-process LRU of thumbnails
_PREVIEW_MAX = 600
_PREVIEWS_LOCK = threading.Lock()  # sync route: requests run on a thread pool


def _preview_source(ctx: AppContext, preset, source: str, title: str, kicker, accent,
                    image) -> Tuple[bytes, bool]:
    """Full-size poster bytes the way a run would pick them, and whether the result
    may be cached (False after a transient download failure)."""
    if source == "kometa" and image:
        try:
            data = fetch_bytes(KOMETA_IMAGES_BASE + quote(image))
            if is_image(data):
                return data, True
        except Exception:  # noqa: S110 -- falls back to Finmeta's own, like a run does
            return generated_poster(title, kicker, accent), False
    if preset is not None and preset.logo_image:  # networks: the logo a run uses first
        try:
            logo = fetch_bytes(KOMETA_IMAGES_BASE + quote(preset.logo_image))
            if is_image(logo):
                return logo_poster(logo, title), True
        except Exception:  # noqa: S110 -- offline: the generated card, not cached
            return generated_poster(title, kicker, accent), False
    if preset is not None and preset.kind == "studio":
        try:
            tmdb = ctx.make_tmdb(ctx.config)
            url = tmdb_poster_url(tmdb.image_base, tmdb.company_details(
                preset.company_ids[0]).get("logo_path"), size="w500")
            logo = fetch_bytes(url) if url else None
            if logo and is_image(logo):
                return logo_poster(logo, title), True
        except Exception:  # noqa: S110 -- no TMDb key/logo: the generated card, like a run
            pass
    return generated_poster(title, kicker, accent), True


@router.get("/poster")
def preset_poster_preview(
    ctx: AppContext = Depends(get_ctx),
    preset: Optional[str] = None, holiday: Optional[str] = None,
    source: Literal["generated", "kometa"] = "generated",
    w: int = Query(240, ge=60, le=1000),
):
    """JPEG preview of a preset's (or holiday's) default poster from the chosen source;
    falls back the same way a run does (Kometa has none -> Finmeta's own). Studios use
    their TMDb logo, networks Kometa's transparent network logo."""
    p = KNOWN_PRESETS.get(preset or "")
    h = next((x for x in SEASONAL_CALENDAR if x.id == holiday), None)
    if p is None and h is None:
        raise HTTPException(status_code=404, detail="unknown preset or holiday")
    key = (preset, holiday, source, w)
    with _PREVIEWS_LOCK:
        cached = _PREVIEWS.get(key)
        if cached is not None:
            _PREVIEWS.move_to_end(key)
    if cached is None:
        title, kicker, accent, image = ((h.label, "Holiday", h.accent, h.kometa_image) if h else
                                        (p.label, p.kicker, p.accent, p.kometa_image))
        data, cacheable = _preview_source(ctx, p if not h else None, source, title, kicker,
                                          accent, image)
        img = Image.open(io.BytesIO(data)).convert("RGB")
        img.thumbnail((w, w * 3 // 2))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=85)
        cached = out.getvalue()
        if not cacheable:
            return Response(cached, media_type="image/jpeg")
        with _PREVIEWS_LOCK:
            _PREVIEWS[key] = cached
            while len(_PREVIEWS) > _PREVIEW_MAX:
                _PREVIEWS.popitem(last=False)
    return Response(cached, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=300"})


# -- collection manager: every Jellyfin collection, not only Finmeta's --------

manage_router = APIRouter(prefix="/api/collections", tags=["collections"])

# Jellyfin item ids are GUIDs, Silo's v2 collection ids digit strings; validated
# because they go into media-server URL paths.
_ID_RE = r"^(?:[0-9a-fA-F-]{32,36}|[0-9]{1,20})$"
_ID = Path(pattern=_ID_RE)
JfId = Annotated[str, Field(pattern=_ID_RE)]


class CreateCollection(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    ids: List[JfId] = Field(default_factory=list)


class EditMembers(BaseModel):
    add: List[JfId] = Field(default_factory=list)
    remove: List[JfId] = Field(default_factory=list)


class SetManaged(BaseModel):
    managed: bool


def _refuse_if_dry_run(ctx: AppContext) -> None:
    if ctx.config.dry_run:
        raise HTTPException(status_code=409, detail="dry_run is true -- Finmeta changes nothing "
                            f"in {ctx.config.server.type.capitalize()} until it is set to false "
                            "(Settings)")


def _jf_call(ctx: AppContext, fn):
    jf = ctx.make_jellyfin()
    caps = getattr(jf, "capabilities", None)
    if isinstance(caps, frozenset) and "collections" not in caps:  # Silo level A; mocks pass
        jf.close()
        raise HTTPException(status_code=409, detail="this media server does not support "
                            "collections (yet)")
    try:
        return fn(jf)
    except JellyfinError as exc:
        raise HTTPException(status_code=502,
                            detail=f"{ctx.config.server.type} error: {exc}") from exc
    finally:
        jf.close()


@manage_router.get("")
def list_collections(ctx: AppContext = Depends(get_ctx)):
    """All collections (BoxSets) in Jellyfin, with whether Finmeta manages each."""
    items = _jf_call(ctx, lambda jf: jf.get_items(include_item_types=["BoxSet"],
                                                   fields="ChildCount"))
    managed = managed_collections.load(ctx.config_dir)
    return {"collections": sorted(
        ({"id": it.id, "name": it.name, "child_count": it.child_count,
          "managed": it.id in managed, "has_image": "Primary" in it.image_tags,
          "image_tag": it.image_tags.get("Primary")} for it in items),
        key=lambda c: c["name"].lower())}


@manage_router.get("/{collection_id}/items")
def collection_items(collection_id: str = _ID, ctx: AppContext = Depends(get_ctx)):
    items = _jf_call(ctx, lambda jf: jf.get_items(parent_id=collection_id, recursive=False,
                                                   fields=None))
    return {"items": [{"id": it.id, "name": it.name, "type": it.type,
                       "year": it.production_year} for it in items]}


@manage_router.post("")
def create_collection(body: CreateCollection, ctx: AppContext = Depends(get_ctx)):
    _refuse_if_dry_run(ctx)
    created = _jf_call(ctx, lambda jf: jf.create_collection(body.name.strip(), body.ids))
    return {"ok": True, "id": created.get("Id")}


@manage_router.post("/{collection_id}/items")
def edit_collection_items(body: EditMembers, collection_id: str = _ID,
                          ctx: AppContext = Depends(get_ctx)):
    _refuse_if_dry_run(ctx)

    def run(jf):
        if body.remove:
            jf.remove_from_collection(collection_id, body.remove)
        if body.add:
            jf.add_to_collection(collection_id, body.add)
    _jf_call(ctx, run)
    return {"ok": True}


@manage_router.delete("/{collection_id}")
def delete_collection(collection_id: str = _ID, ctx: AppContext = Depends(get_ctx)):
    """Deletes the collection only -- Jellyfin keeps the movies/shows in it."""
    _refuse_if_dry_run(ctx)
    _jf_call(ctx, lambda jf: jf.delete_collection(collection_id))
    managed_collections.update(ctx.config_dir, remove=[collection_id])
    return {"ok": True}


MAX_POSTER_BYTES = 10 * 1024 * 1024


@manage_router.put("/{collection_id}/poster")
async def set_poster(request: Request, collection_id: str = _ID,
                     ctx: AppContext = Depends(get_ctx)):
    """Your own poster (raw JPEG/PNG body). Finmeta's runs only add a poster
    to collections that have none, so this one is kept."""
    _refuse_if_dry_run(ctx)
    data = await _read_capped_body(request, MAX_POSTER_BYTES, "poster")
    content_type = is_image(data)
    if content_type is None:
        raise HTTPException(status_code=415, detail="poster must be a JPEG or PNG image")

    def run(jf):
        if jf.get_item(collection_id).type != "BoxSet":
            raise HTTPException(status_code=400, detail="not a collection")
        jf.upload_image(collection_id, "Primary", data, content_type)
    await run_in_threadpool(_jf_call, ctx, run)  # blocking server calls, keep the event loop free
    return {"ok": True}


@manage_router.put("/{collection_id}/managed")
def set_managed(body: SetManaged, collection_id: str = _ID,
                ctx: AppContext = Depends(get_ctx)):
    """Hand a collection to Finmeta (its runs may then sync/delete it by name) or take it back."""
    change = {"add" if body.managed else "remove": [collection_id]}
    managed_collections.update(ctx.config_dir, **change)
    return {"ok": True, "managed": body.managed}


# -- film series: what the library has, and what each series consists of ------

lists_router = APIRouter(prefix="/api", tags=["collections"])

# Missing films keeps the last answer of the media server and of each Radarr. ``?kept=1``
# returns it (marked ``kept``), so the page opens at once and then asks again without it.
_KEPT_LIBRARY = "missing-films/library"
_KEPT_RADARR = "missing-films/radarr/"


def _films(parts) -> list:
    """TMDb's film list of one series, oldest first."""
    today = date.today().isoformat()
    return sorted((
        {"id": p["id"], "title": p.get("title") or "", "release_date": p.get("release_date") or "",
         "released": "" < (p.get("release_date") or "") <= today} for p in parts or []),
        key=lambda f: f["release_date"] or "9999")


@lists_router.get("/franchises")
def list_franchises(kept: bool = False, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Film series the managed movie libraries have at least one film of, with
    ``films`` where TMDb's list of the series is cached. Asks TMDb nothing."""
    cache = SqliteCache(ctx.config_dir / "cache.db")
    out = cache.get(_KEPT_LIBRARY) if kept else None
    if out:
        out["kept"] = True
    else:
        out = _owned_series(ctx, cache)
        cache.set(_KEPT_LIBRARY, out, IMAGE_TTL)
    for s in out["franchises"]:
        if known := cached_collection(cache, s["id"], ctx.config.language):
            s["films"] = _films(known.get("parts"))
    return out


def _owned_series(ctx: AppContext, cache: SqliteCache) -> dict:
    """From TMDb answers earlier runs fetched; ``unknown`` counts films no recent run has looked up."""
    cfg = ctx.config
    owned = set()
    jf = ctx.make_jellyfin()
    try:
        for name, lib in cfg.libraries.items():
            jf_lib = jf.get_library(name) if lib.enabled and lib.type == "movies" else None
            if jf_lib is not None:
                owned |= {int(t) for it in jf.iter_items(
                    parent_id=jf_lib.item_id, include_item_types=["Movie"], fields="ProviderIds")
                    if (t := it.provider_ids.get("Tmdb") or "").isdigit()}
    except JellyfinError as exc:
        raise HTTPException(status_code=502, detail=f"{cfg.server.type} error: {exc}") from exc
    finally:
        jf.close()
    series, unknown = {}, 0
    for tid in sorted(owned):
        details = cached_details(cache, "movie", tid, cfg.language)
        if details is None:
            unknown += 1
            continue
        coll = details.get("belongs_to_collection") or {}
        if coll.get("id"):
            series.setdefault(coll["id"], {"id": coll["id"], "name": coll.get("name") or "",
                                           "owned": []})["owned"].append(tid)
    return {"franchises": sorted(series.values(), key=lambda s: (-len(s["owned"]), s["name"].lower())),
            "unknown": unknown}


@lists_router.get("/franchises/radarr")  # before /franchises/{collection_id}
def radarr_targets(kept: bool = False, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Each Radarr's quality profiles, root folders and films, for the form on Missing films."""
    cache = SqliteCache(ctx.config_dir / "cache.db")
    out, old = [], {}
    for name, radarr in ctx.make_radarrs():
        if kept and (row := cache.get(_KEPT_RADARR + name)):
            radarr.close()
            out.append(row)
            old = {"kept": True}
            continue
        row = {"name": name, "profiles": [], "folders": [], "tmdb_ids": [], "error": ""}
        with radarr:
            try:
                row["profiles"] = radarr.quality_profiles()
                row["folders"] = [f["path"] for f in radarr.root_folders() if f.get("path")]
                movies = [m for m in radarr.movies() if m["tmdbId"]]
                row["tmdb_ids"] = [m["tmdbId"] for m in movies]
                if files := {str(m["tmdbId"]): m.get("file", "") for m in movies if m["hasFile"] or "file" in m}:
                    row["files"] = files  # what is downloaded, in one line per film
                cache.set(_KEPT_RADARR + name, row, IMAGE_TTL)
            except Exception as exc:  # one Radarr that is down must not hide the others
                row["error"] = ctx.redact(f"{name} did not answer as expected: {exc}")
        out.append(row)
    return {"radarrs": out, "dry_run": ctx.config.dry_run, **old}


class AddFilm(BaseModel):
    radarr: str = Field(min_length=1, max_length=200)
    tmdb_id: int = Field(gt=0)
    quality_profile_id: int = Field(gt=0)
    folder: str = Field(min_length=1, max_length=4096)
    search: bool = False


@lists_router.post("/franchises/radarr")
def add_film(body: AddFilm, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Add one film to Radarr. ``added`` is false when Radarr already had it; with
    ``search`` it is then searched for (``searching``), unless it is downloaded."""
    if ctx.config.dry_run:
        raise HTTPException(status_code=409, detail="dry_run is true -- Finmeta adds nothing to Radarr "
                                                    "until it is set to false (Settings)")
    radarrs = ctx.make_radarrs()
    try:
        radarr = dict(radarrs).get(body.radarr)
        if radarr is None:
            raise HTTPException(status_code=404, detail="no such Radarr, or it is off or has no key")
        have = None
        try:
            have = radarr.movie_by_tmdb(body.tmdb_id)
            if have:
                if not body.search or have.get("hasFile") or have.get("movieFile"):
                    return {"added": False}
                radarr.search_movie(have["id"])
                return {"added": False, "searching": True}
            radarr.add_movie(body.tmdb_id, quality_profile_id=body.quality_profile_id,
                             root_folder=body.folder, search=body.search)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=ctx.redact(
                f"Radarr did not {'search for' if have else 'add'} it: {exc}. Radarr's own log says why")) from exc
        cache = SqliteCache(ctx.config_dir / "cache.db")
        if row := cache.get(_KEPT_RADARR + body.radarr):
            row["tmdb_ids"].append(body.tmdb_id)
            cache.set(_KEPT_RADARR + body.radarr, row, IMAGE_TTL)
        return {"added": True}
    finally:
        for _, r in radarrs:
            r.close()


@lists_router.get("/franchises/{collection_id}")
def franchise_films(collection_id: int, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Every film in one TMDb series, oldest first."""
    try:
        with ctx.make_tmdb() as tmdb:
            parts = tmdb.collection_details(collection_id, language=ctx.config.language).get("parts")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=ctx.redact(f"TMDb error: {exc}")) from exc
    return {"films": _films(parts)}


@lists_router.get("/playlists/users")
def playlist_users(ctx: AppContext = Depends(get_ctx)) -> dict:
    """Names on the media server a playlist can be made for."""
    jf = ctx.make_jellyfin()
    try:
        return {"users": sorted(jf.get_users(), key=str.lower)}
    except JellyfinError as exc:
        raise HTTPException(status_code=502, detail=f"{ctx.config.server.type} error: {exc}") from exc
    finally:
        jf.close()


__all__ = ["router", "manage_router", "lists_router"]
