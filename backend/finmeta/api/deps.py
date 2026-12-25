"""Shared FastAPI dependency: the request-scoped AppContext."""
from __future__ import annotations

import httpx
from fastapi import HTTPException, Request

from finmeta.api.servers import request_context
from finmeta.api.state import AppContext
from finmeta.jellyfin_client.client import JellyfinError


def get_ctx(request: Request) -> AppContext:
    return request_context(request)


def upstream_error(ctx: AppContext, exc: Exception, prefix: str = "") -> HTTPException:
    """What to tell the user when the media server, or a provider, fails a request."""
    if isinstance(exc, HTTPException):
        return exc
    status = getattr(exc, "status_code", None) if isinstance(exc, JellyfinError) else None
    if status == 404 or isinstance(exc, httpx.InvalidURL):
        return HTTPException(status_code=404, detail=(
            "This is no longer on the media server. Reload the page to see what is there now."))
    if status == 401:
        return HTTPException(status_code=502, detail=(
            "Jellyfin rejected the API key (401) — check JELLYFIN_API_KEY or Settings → Secrets"))
    return HTTPException(status_code=502, detail=ctx.redact(f"{prefix}{exc}"))


__all__ = ["get_ctx", "upstream_error"]
