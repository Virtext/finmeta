"""In-app alert bell + "What's new" page (S12e). Session-protected like all /api."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from finmeta import __version__
from finmeta.api.deps import get_ctx
from finmeta.api.state import AppContext
from finmeta.engine import alerts, whats_new

router = APIRouter(prefix="/api", tags=["alerts"])


class ReadIn(BaseModel):
    ids: Optional[list[int]] = None


@router.get("/alerts")
def list_alerts(ctx: AppContext = Depends(get_ctx)) -> dict:
    return alerts.listing(ctx.db_path)


@router.post("/alerts/read")
def read_alerts(body: ReadIn, ctx: AppContext = Depends(get_ctx)) -> dict:
    return {"marked": alerts.mark_read(ctx.db_path, body.ids)}


@router.get("/whats-new")
def get_whats_new() -> dict:
    # Looked up via the module so tests can patch changelog_path.
    path = whats_new.changelog_path()
    try:
        versions = whats_new.parse(path.read_text(encoding="utf-8")) if path else []
    except (OSError, UnicodeDecodeError):
        versions = []
    return {"current": __version__, "versions": versions}
