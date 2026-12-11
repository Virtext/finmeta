"""Core routes: health, libraries, items (with current plan diff), item plan."""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from finmeta import __version__
from finmeta.engine.diff import diff_file
from finmeta.engine.plan import ItemPlan
from finmeta.engine.plan_builder import _profile_overlay_names, warm_sonarr
from finmeta.jellyfin_client.client import JellyfinError

from finmeta.api.deps import get_ctx
from finmeta.api.run_service import submit_run
from finmeta.api.state import AppContext
from finmeta.config.loading import ConfigError
from finmeta.config.secretspec import valid_api_key_ref

router = APIRouter(prefix="/api", tags=["core"])

# Library page bulk selection cap, same reason as routes_scans.fix_findings:
# an unbounded selection must not become unbounded run submissions.
MAX_BULK_ITEMS = 50


@router.get("/format-rules/defaults")
def format_rules_defaults() -> dict:
    """The built-in K9 default format rules (single source of truth).

    The UI loads these from here instead of keeping its own hardcoded copy, so
    the Format rules section can never drift from the backend defaults.
    """
    from finmeta.engine.format_rules import default_format_rules
    return {"rules": default_format_rules()}


def _item_entries(item: ItemPlan) -> tuple:
    """Per-item current diff: file entries + create/update/unchanged counts."""
    entries = []
    counts = {"create": 0, "update": 0, "unchanged": 0}
    for fw in item.files:
        e = diff_file(fw)
        counts[e.status] += 1
        entries.append({
            "kind": e.kind, "status": e.status,
            "target_path": e.target_path, "source_ref": e.source_ref,
        })
    if not item.files:
        # NOT a TMDb match failure (those go to plan.unmatched): every
        # ItemPlan here matched, and "no files" means nothing was generated
        # (unresolved path mapping, or every setting is off for its library).
        status = "empty"
    elif counts["create"] or counts["update"]:
        status = "changes"
    else:
        status = "clean"
    return entries, counts, status


@router.get("/health")
def health(ctx: AppContext = Depends(get_ctx)) -> dict:
    return {
        "status": "ok",
        "version": __version__,
        "config_loaded": True,
        "config_error": ctx.config_error,
        "dry_run": ctx.config.dry_run,
        "active_run": ctx.active_run,
        "active_run_scope": ctx.active_run_scope,
    }


@router.get("/libraries")
def libraries(ctx: AppContext = Depends(get_ctx)) -> dict:
    cfg = ctx.config
    out = []
    for name, lib in cfg.libraries.items():
        art = lib.artwork
        art_fields = [k for k in art.model_dump() if getattr(art, k, False)]
        # `lib.overlays` is the deprecated per-library kind list (migrated into
        # a profile at config load), so report the profile and its element
        # count instead, same as /libraries/{name}/items/light.
        overlay_elements = _profile_overlay_names(lib, cfg)
        out.append({
            "name": name, "type": lib.type,
            "enabled": lib.enabled,
            "metadata": lib.metadata.enabled,
            "theme_song": lib.theme_song,
            "overlays": list(lib.overlays),
            "overlay_profile": getattr(lib, "overlay_profile", None),
            "overlay_element_count": len(overlay_elements),
            "artwork_enabled": art_fields,
        })
    return {"libraries": out, "dry_run": cfg.dry_run}


@router.get("/jellyfin/libraries")
def jellyfin_libraries(ctx: AppContext = Depends(get_ctx)) -> dict:
    """List the REAL libraries in Jellyfin (K8) via GET /Library/VirtualFolders.

    Any number of libraries — no fixed Movies/TV assumption. Each entry carries
    the Jellyfin id, name and collection type, plus whether Finmeta config knows
    it and whether it is enabled there. Libraries not mentioned in config are
    reported as ``configured: false`` and stay untouched (anime included).
    """
    cfg = ctx.config
    jf = ctx.make_jellyfin(cfg)
    try:
        libs = []
        for lib in jf.get_libraries():
            known = lib.name in cfg.libraries
            lc = cfg.libraries.get(lib.name)
            libs.append({
                "id": lib.item_id,
                "name": lib.name,
                "collection_type": lib.collection_type,
                "locations": list(lib.locations),
                "configured": known,
                "enabled": bool(getattr(lc, "enabled", False)) if lc else False,
                "overlay_profile": getattr(lc, "overlay_profile", None) if lc else None,
            })
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"{ctx.config.server.type.capitalize()} "
                                                    f"library list failed: {exc}") from exc
    finally:
        jf.close()
    return {"libraries": libs}


@router.post("/libraries/sync")
def sync_libraries(ctx: AppContext = Depends(get_ctx)) -> dict:
    """Add the server's movie and TV libraries that config lacks, switched off.

    A fresh install starts with no libraries and the UI had no way to add one.
    Jellyfin, Emby and Silo all report movie/TV libraries as ``movies`` /
    ``tvshows``, the same values as a library's ``type``. Existing entries are
    never changed, so a library the user switched off stays off. No server
    set up yet is not an error: nothing is added and the page loads."""
    import yaml
    if ctx.config_error:
        return {"added": [], "error": "config could not be loaded"}
    jf = ctx.make_jellyfin(ctx.config)
    try:
        server_libs = jf.get_libraries()
    except Exception as exc:  # noqa: BLE001 -- not connected yet, bad key, ...
        return {"added": [], "error": ctx.redact(str(exc))}
    finally:
        jf.close()
    new = {lib.name: lib.collection_type for lib in server_libs
           if lib.collection_type in ("movies", "tvshows")
           and lib.name not in ctx.config.libraries}
    if not new:
        return {"added": [], "error": None}
    data = yaml.safe_load(ctx.config_path.read_text()) or {}
    libs = data.get("libraries") or {}
    for name, kind in new.items():
        libs.setdefault(name, {"type": kind, "enabled": False})
    data["libraries"] = libs
    try:
        ctx.put_config(yaml.safe_dump(data, sort_keys=True, default_flow_style=False))
    except ConfigError as exc:
        return {"added": [], "error": str(exc)}
    return {"added": sorted(new), "error": None}


def _jellyfin_502_detail(exc: Exception) -> str:
    """Map a plan-build exception to a user-friendly 502 detail.

    A 401 from Jellyfin means the API key was rejected — say so explicitly
    instead of dumping the raw upstream message."""
    if isinstance(exc, JellyfinError) and exc.status_code == 401:
        return ("Jellyfin rejected the API key (401) — check JELLYFIN_API_KEY "
                "or Settings → Secrets")
    return f"plan build failed: {exc}"


# Library page sort options -> Jellyfin SortBy (Radarr/Sonarr-style sorting).
_LIGHT_SORT = {"name": "SortName", "year": "ProductionYear", "added": "DateCreated",
               "rating": "CommunityRating", "released": "PremiereDate"}


@router.get("/libraries/{name}/items/light")
def library_items_light(
    name: str, ctx: AppContext = Depends(get_ctx),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    search: Optional[str] = Query(default=None),
    sort: str = Query(default="name", pattern="^(name|year|added|rating|released)$"),
    order: str = Query(default="asc", pattern="^(asc|desc)$"),
) -> dict:
    """Jellyfin-only item list: no TMDb/fanart/etc. lookups, no WritePlan.

    A full per-item plan build is ~7s/item, so the library view loads this
    first; one item's full plan comes on demand via GET /items/{item_id}/plan.

    Bounded (`limit`/`offset`, default 100, 1-500) and type-filtered
    (Movie/Series only) at Jellyfin via get_items_page(), with minimal fields:
    an unfiltered recursive fetch also pulls every season/episode and times
    out on large libraries. `search` forwards to Jellyfin's SearchTerm so the
    search box works across pages.
    """
    if name not in ctx.config.libraries:
        raise HTTPException(status_code=404, detail=f"unknown library {name!r}")
    lib_cfg = ctx.config.libraries[name]
    if lib_cfg.type == "tvshows" and lib_cfg.enabled:
        warm_sonarr(ctx.config, ctx.secrets)
    jf = ctx.make_jellyfin()
    try:
        jf_lib = jf.get_library(name)
        if jf_lib is None:
            page_items, total = [], 0
        else:
            page = jf.get_items_page(
                parent_id=jf_lib.item_id, recursive=True,
                include_item_types=["Movie", "Series"], fields="ImageTags",
                limit=limit, start_index=offset, search_term=search,
                # SortName,Id tie-breakers keep pages stable (no skip/repeat).
                sort_by=[_LIGHT_SORT[sort], "SortName", "Id"],
                sort_order="Descending" if order == "desc" else "Ascending",
            )
            page_items, total = page.items, page.total_record_count
    except Exception as exc:
        raise HTTPException(status_code=502, detail=_jellyfin_502_detail(exc)) from exc
    finally:
        jf.close()
    light = [
        {"item_id": it.id, "item_name": it.name,
         "media_type": "movie" if it.type == "Movie" else "tvshow",
         # Jellyfin's own Primary ImageTag -- appended to the poster-grid
         # image URL (itemImageUrl) as a cache-buster: the image endpoint is
         # cached for an hour, and an apply can change the bytes in the same
         # image slot. The tag changes whenever the image does.
         "poster_tag": it.image_tags.get("Primary"),
         "year": it.production_year}
        for it in page_items
    ]
    overlay_elements = _profile_overlay_names(lib_cfg, ctx.config)
    return {
        "library": name,
        "enabled": bool(getattr(lib_cfg, "enabled", False)),
        "overlay_profile": getattr(lib_cfg, "overlay_profile", None),
        "overlay_element_count": len(overlay_elements),
        "media_apps": {
            kind: [
                {**inst.model_dump(),
                 "api_key_valid": valid_api_key_ref(ctx.config, inst.api_key)}
                for inst in getattr(ctx.config.media_apps, kind)
            ]
            for kind in ("sonarr", "radarr")
        },
        "items": light,
        "total_items": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(light) < total,
    }


@router.get("/items/{item_id}/plan")
def item_plan(item_id: str, library: Optional[str] = None,
              ctx: AppContext = Depends(get_ctx)) -> dict:
    try:
        plan = ctx.get_plan(library=library, item_id=item_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=_jellyfin_502_detail(exc)) from exc
    item = next((ip for ip in plan.items if ip.item_id == item_id), None)
    if item is None:
        # unmatched or not in scope
        unmatched = next((u for u in plan.unmatched if u.item_id == item_id), None)
        if unmatched is not None:
            raise HTTPException(status_code=404,
                                detail=f"item {item_id} unmatched: {unmatched.reason}")
        # build_plan() returns an empty plan (no items, no unmatched entries)
        # when the item's library is disabled or couldn't be resolved (path
        # matched no library's Locations); say which instead of "not in plan".
        config_warning = next((w for w in plan.provider_warnings if w.provider == "config"), None)
        if config_warning is not None:
            raise HTTPException(status_code=404, detail=f"item {item_id}: {config_warning.error}")
        raise HTTPException(status_code=404, detail=f"item {item_id} not in plan")
    entries, counts, status = _item_entries(item)
    # Server is the truth source for skipped kinds.
    skipped = sorted(ctx.overrides.skipped_kinds(item_id))
    return {
        "item_id": item.item_id, "item_name": item.item_name,
        "media_type": item.media_type, "tmdb_id": item.tmdb_id,
        "matched_by": item.matched_by, "files": entries,
        "diff": counts, "status": status, "skipped": skipped,
        "plan": item.model_dump(),
    }


# Jellyfin's own ImageType name for each artwork kind (same mapping
# scanner.py's _IMAGE_TAG_KEY uses for the tag Jellyfin reports back,
# kept here rather than imported to avoid a scanner->core dependency for
# one small dict).
_IMAGE_TYPE = {"poster": "Primary", "backdrop": "Backdrop",
              "logo": "Logo", "landscape": "Thumb"}


@router.get("/items/{item_id}/image")
def item_image(item_id: str, kind: str = Query(default="poster"),
               max_width: Optional[int] = Query(default=None, ge=50, le=2000),
               ctx: AppContext = Depends(get_ctx)) -> Response:
    """One of an item's OWN current Jellyfin images, proxied through Finmeta.

    One plain HTTP GET to Jellyfin for the Library poster grid (the candidates
    path is ~7s/item cold), so the browser never sees the Jellyfin URL or API
    key. 404 (no such image on this item) is a normal outcome for a library
    with incomplete artwork, not a server error.

    ``max_width`` lets a caller ask Jellyfin to downscale (grid thumbnails
    don't need the original file).
    """
    image_type = _IMAGE_TYPE.get(kind)
    if image_type is None:
        raise HTTPException(status_code=400, detail=f"unknown image kind {kind!r}")
    jf = ctx.make_jellyfin()
    try:
        result = jf.get_image_bytes(item_id, image_type, max_width=max_width)
    except JellyfinError as exc:
        raise HTTPException(status_code=502,
                            detail=f"{ctx.config.server.type} error: {exc}") from exc
    # An empty body is no image either; served as 200 the browser cached it for an hour.
    if result is None or not result[0]:
        raise HTTPException(status_code=404, detail=f"no {kind} image for {item_id}")
    data, content_type = result
    # Jellyfin's own image bytes for a given item+kind don't change without
    # the item itself changing -- safe for the browser to cache instead of
    # re-fetching every time a poster grid re-renders (same reasoning as
    # the candidates proxy's Cache-Control in routes_candidates.py).
    return Response(content=data, media_type=content_type,
                    headers={"Cache-Control": "public, max-age=3600"})


class BulkRunRequest(BaseModel):
    action: str  # "plan" | "apply"
    item_ids: List[str]
    library: Optional[str] = None


@router.post("/items/bulk-run", status_code=202)
def bulk_run(body: BulkRunRequest, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Plan or apply several items from one selection (Library page bulk
    mode). The single run slot holds one run, so one POST /api/runs per item
    would 409. `action="apply"` submits each item and, when the slot is busy,
    `queue_webhook_item`s it (same FIFO as fix_findings). `action="plan"`
    does NOT queue: the drain always re-submits as "apply", so a busy plan is
    reported back as `queued: false` instead.
    """
    if body.action not in ("plan", "apply"):
        raise HTTPException(status_code=422, detail="action must be 'plan' or 'apply'")
    if not body.item_ids:
        raise HTTPException(status_code=422, detail="item_ids must not be empty")
    if len(body.item_ids) > MAX_BULK_ITEMS:
        raise HTTPException(
            status_code=422,
            detail=f"too many items in one request ({len(body.item_ids)} > "
                   f"{MAX_BULK_ITEMS}); narrow the selection and run in batches")
    if body.action == "apply" and ctx.config.dry_run:
        raise HTTPException(
            status_code=409,
            detail="dry_run is true -- set it to false in config before applying")

    results = []
    for item_id in body.item_ids:
        run_id, err = submit_run(ctx, body.action, library=body.library, item_id=item_id)
        if run_id:
            results.append({"item_id": item_id, "run_id": run_id, "queued": False})
        elif body.action == "apply":
            ctx.queue_webhook_item(item_id)
            results.append({"item_id": item_id, "run_id": None, "queued": True})
        else:
            results.append({"item_id": item_id, "run_id": None, "queued": False, "error": err})
    return {"results": results}


__all__ = ["router"]
