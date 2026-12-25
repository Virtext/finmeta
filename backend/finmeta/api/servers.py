"""3.0: several media servers in one Finmeta.

Every server is a whole :class:`AppContext` of its own: config, secrets, run
history, databases, schedules and run slot. The first one ("main") keeps living
in the config folder exactly as before, so nothing is migrated; the others live
in ``servers/<id>/`` below it. The login is shared.

The address picks the server: ``/s/<id>/...`` is the same app as ``/...`` for
that server. It is in the address, not in a cookie, so two open tabs can show
two servers and a click can never land on the wrong one.
"""
from __future__ import annotations

import logging
import re
import shutil
import threading
import time
from typing import Any, Dict, List, Optional

import yaml
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.responses import JSONResponse, RedirectResponse

from finmeta.api.state import AppContext
from finmeta.config.loading import ConfigError, explain_invalid
from finmeta.config.models import Config
from finmeta.engine import scan_store
from finmeta.engine.runs import _first_touch_index

logger = logging.getLogger(__name__)

MAIN = "main"
FOLDER = "servers"
REMOVED = "servers-removed"
_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_PREFIX_RE = re.compile(r"^/s/([^/]*)(/.*)?$")

#: Settings a new server starts with, copied from the main one. Everything tied
#: to one server (address, folders, libraries, collections, schedules) is not.
_COPIED = ("language", "age_rating_countries", "artwork_language_fallback", "artwork_selection", "sources", "overlays", "assistant")
_COPIED_SECRETS = ("tmdb_key", "fanart_key", "omdb_key", "mdblist_key", "assistant_key")


class Servers:
    def __init__(self, main: AppContext):
        self.main = main
        self.contexts: Dict[str, AppContext] = {MAIN: main}
        self.errors: Dict[str, str] = {}
        self.running = False
        self._lock = threading.RLock()
        main.written_by_others = lambda: self.written_by_others(MAIN)
        root = main.config_dir / FOLDER
        for d in sorted(root.iterdir()) if root.is_dir() else []:
            if _ID_RE.match(d.name) and d.name != MAIN and (d / "config.yml").is_file():
                try:
                    self._load(d.name)
                except Exception as exc:  # noqa: BLE001 -- one broken server must not stop the rest
                    logger.warning("server %s could not be loaded: %s", d.name, exc)
                    self.errors[d.name] = str(exc)

    def _load(self, sid: str) -> AppContext:
        ctx = AppContext(str(self.main.config_dir / FOLDER / sid / "config.yml"), main=self.main)
        ctx.written_by_others = lambda: self.written_by_others(sid)
        self.contexts[sid] = ctx
        return ctx

    def get(self, sid: str) -> Optional[AppContext]:
        return self.contexts.get(sid)

    def name(self, sid: str) -> str:
        server = self.contexts[sid].config.server
        return server.name or server.type.capitalize()

    def start(self) -> None:
        self.running = True
        for ctx in list(self.contexts.values()):
            ctx.start()

    def shutdown(self) -> None:
        self.running = False
        for ctx in list(self.contexts.values()):
            ctx.shutdown()

    def written_by_others(self, sid: str) -> Dict[str, str]:
        """``{file: name of the server that keeps it}`` for the files ``sid`` must leave alone.

        Servers often share media folders. If both wrote the same poster they
        would undo each other's work and draw badges on top of badges, so the
        first writer keeps the file. When both already have, the first server
        in the list does.
        """
        out: Dict[str, str] = {}
        if len(self.contexts) < 2:
            return out
        mine = _first_touch_index(self.contexts[sid].config_dir)
        before = True
        for other in sorted(self.contexts, key=lambda s: (s != MAIN, s)):
            if other == sid:
                before = False
                continue
            for path in _first_touch_index(self.contexts[other].config_dir):
                if before or path not in mine:
                    out.setdefault(path, self.name(other))
        return out

    def add(self, *, name: str, type: str, url: str, api_key: str = "", silo_api_url: Optional[str] = None) -> str:
        with self._lock:
            base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "server"
            sid, n = base, 1
            root, removed = self.main.config_dir / FOLDER, self.main.config_dir / REMOVED
            # An id is never used twice: databases of a removed server may still be open.
            used = {MAIN, *self.contexts} | {d.name for d in (root.iterdir() if root.is_dir() else [])}
            used |= {d.name.rsplit("-", 1)[0] for d in (removed.iterdir() if removed.is_dir() else [])}
            while sid in used:
                n += 1
                sid = f"{base}-{n}"
            old = yaml.safe_load(self.main.config_text()) or {}
            doc: Dict[str, Any] = {k: old[k] for k in _COPIED if k in old}
            doc["dry_run"] = True
            # Its own variable name, or this server would be given the main one's key.
            doc["server"] = {"name": name, "type": type, "url": url,
                             "api_key_env": f"FINMETA_{sid.replace('-', '_').upper()}_API_KEY"}
            if type == "silo":
                doc["server"]["silo_api_url"] = silo_api_url or None
            try:
                Config(**doc)
            except ValueError as exc:
                raise ConfigError(explain_invalid(exc)) from exc
            folder = root / sid
            folder.mkdir(parents=True)
            try:
                (folder / "config.yml").write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))
                if (self.main.config_dir / "assets").is_dir():  # packs and logos the copied profiles use
                    shutil.copytree(self.main.config_dir / "assets", folder / "assets")
                ctx = self._load(sid)
                for secret in _COPIED_SECRETS:
                    if value := self.main.secrets.get(secret):
                        ctx.secrets.set(secret, value)
                if api_key:
                    ctx.secrets.set(f"{type}_api_key", api_key)
                if self.running:
                    ctx.start()
            except Exception:
                self.contexts.pop(sid, None)
                shutil.rmtree(folder)
                raise
            return sid

    def remove(self, sid: str) -> str:
        """Stop a server and move its folder aside. Media files are not touched."""
        with self._lock:
            ctx = self.contexts.get(sid)
            if ctx is not None:
                if not ctx.claim_run("removing-server", action="remove"):
                    raise RuntimeError("a run is in progress on this server")
                ctx.clear_queues()
                ctx.shutdown()
                del self.contexts[sid]
            self.errors.pop(sid, None)
            target = self.main.config_dir / REMOVED / f"{sid}-{int(time.time())}"
            target.parent.mkdir(exist_ok=True)
            (self.main.config_dir / FOLDER / sid).rename(target)
            for other in self.contexts.values():  # files it wrote are free again
                other.invalidate_plans()
            return str(target.relative_to(self.main.config_dir))


class ServerPrefix:
    """ASGI: ``/s/<id>/x`` becomes ``/x`` with that server's context.

    Runs before everything else, so the login check and the routes only ever
    see the plain path.
    """

    def __init__(self, app, servers: Servers):
        self.app, self.servers = app, servers

    async def __call__(self, scope, receive, send):
        m = _PREFIX_RE.match(scope.get("path", "")) if scope["type"] == "http" else None
        if m is None:
            return await self.app(scope, receive, send)
        ctx, rest = self.servers.get(m[1]), m[2]
        if ctx is None or rest is None:
            if rest and rest.startswith("/api"):
                response = JSONResponse(status_code=404, content={"detail": "unknown server"})
            else:
                response = RedirectResponse(f"/s/{m[1]}/" if ctx else "/")
            return await response(scope, receive, send)
        await self.app({**scope, "path": rest, "raw_path": rest.encode(),
                        "finmeta.context": ctx, "finmeta.server": m[1]}, receive, send)


def request_context(request: Request) -> AppContext:
    return request.scope.get("finmeta.context") or request.app.state.context


def address_prefix(request: Request) -> str:
    sid = request.scope.get("finmeta.server", MAIN)
    return "" if sid == MAIN else f"/s/{sid}"


router = APIRouter(prefix="/api/servers", tags=["servers"])


class NewServer(BaseModel):
    name: str = Field(min_length=1, max_length=40, pattern=r"\S")
    type: str
    url: str = Field(pattern=r"^https?://\S+$")
    api_key: str = ""
    silo_api_url: Optional[str] = None


class Rename(BaseModel):
    name: str = Field(min_length=1, max_length=40, pattern=r"\S")


def _view(servers: Servers, sid: str) -> Dict[str, Any]:
    ctx = servers.contexts[sid]
    cfg = ctx.config
    scan = scan_store.latest_scan(ctx.db_path)
    health = scan_store.scan_health(ctx.db_path, scan["scan_id"]) if scan else None
    return {"id": sid, "path": "/" if sid == MAIN else f"/s/{sid}/", "name": servers.name(sid),
            "type": cfg.server.type, "url": cfg.server.url, "dry_run": cfg.dry_run,
            "libraries": sum(1 for lib in cfg.libraries.values() if lib.enabled),
            "active": ctx.active_run is not None, "score": (health or {}).get("score"), "error": None}


@router.get("")
def list_servers(request: Request) -> dict:
    servers: Servers = request.app.state.servers
    rows: List[Dict[str, Any]] = [_view(servers, sid) for sid in list(servers.contexts)]
    rows += [{"id": sid, "path": None, "name": sid, "type": None, "url": None, "dry_run": None, "libraries": 0,
              "active": False, "score": None, "error": err} for sid, err in servers.errors.items()]
    return {"current": request.scope.get("finmeta.server", MAIN), "servers": rows}


@router.post("")
def add_server(body: NewServer, request: Request) -> dict:
    """Add a server. It starts as a dry run with no libraries switched on."""
    try:
        sid = request.app.state.servers.add(**{**body.model_dump(), "name": body.name.strip()})
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"id": sid, "path": f"/s/{sid}/"}


@router.put("/{sid}")
def rename_server(sid: str, body: Rename, request: Request) -> dict:
    ctx = request.app.state.servers.get(sid)
    if ctx is None:
        raise HTTPException(status_code=404, detail="unknown server")
    doc = yaml.safe_load(ctx.config_text())
    doc["server"]["name"] = body.name.strip()
    try:
        ctx.put_config(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@router.delete("/{sid}")
def remove_server(sid: str, request: Request) -> dict:
    servers: Servers = request.app.state.servers
    if sid == MAIN:
        raise HTTPException(status_code=400, detail="the first server cannot be removed")
    if sid not in servers.contexts and sid not in servers.errors:
        raise HTTPException(status_code=404, detail="unknown server")
    try:
        return {"moved_to": servers.remove(sid)}
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


__all__ = ["Servers", "ServerPrefix", "address_prefix", "request_context", "router"]
