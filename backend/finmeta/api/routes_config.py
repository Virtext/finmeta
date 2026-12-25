"""Config routes: GET, validated PUT (keeps config.last-good.yml), POST undo."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from finmeta.config.loading import ConfigError, load_config
from finmeta.config.models import Config

from finmeta.api.deps import get_ctx
from finmeta.api.state import AppContext

router = APIRouter(prefix="/api", tags=["config"])


def _parsed(cfg: Config) -> dict:
    from finmeta.config.secretspec import valid_api_key_ref

    parsed = cfg.model_dump()
    # S9f1b step 4: flag media-app instances whose api_key reference is not a
    # valid secret name (invalid reference — re-save instance), straight on the
    # config data the Settings page renders.
    for kind in ("sonarr", "radarr"):
        for inst in parsed.get("media_apps", {}).get(kind, []):
            inst["api_key_valid"] = valid_api_key_ref(cfg, inst.get("api_key") or "")
    return parsed


@router.get("/config")
def get_config(ctx: AppContext = Depends(get_ctx)) -> dict:
    from finmeta.api.config_warnings import config_warnings
    from finmeta.media_server import server_capabilities

    return {
        "path": str(ctx.config_path),
        "dry_run": ctx.config.dry_run,
        "gen": ctx.gen,
        "config_error": ctx.config_error,
        "yaml": ctx.config_text(),
        "parsed": _parsed(ctx.config),
        "warnings": config_warnings(ctx.config, ctx.secrets),
        "server_capabilities": sorted(server_capabilities(ctx.config.server.type)),
    }


class ConfigPut(BaseModel):
    yaml: str


@router.put("/config")
def put_config(body: ConfigPut, ctx: AppContext = Depends(get_ctx)) -> dict:
    try:
        ctx.put_config(body.yaml)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "gen": ctx.gen, "dry_run": ctx.config.dry_run}


@router.get("/config/previous")
def previous_config(ctx: AppContext = Depends(get_ctx)) -> dict:
    """What POST /config/undo would bring back (null when there is nothing usable)."""
    try:
        return {"parsed": _parsed(load_config(ctx.last_good_path()))}
    except ConfigError:
        return {"parsed": None}


@router.post("/config/undo")
def undo_config(ctx: AppContext = Depends(get_ctx)) -> dict:
    if not ctx.last_good_path().is_file():
        raise HTTPException(status_code=404,
                            detail="no config.last-good.yml to revert to")
    if not ctx.undo_config():
        raise HTTPException(status_code=500, detail="the previous config is not valid, so nothing was changed")
    return {"ok": True, "gen": ctx.gen, "dry_run": ctx.config.dry_run}


__all__ = ["router"]
