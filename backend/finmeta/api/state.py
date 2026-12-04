"""Application state for the Finmeta HTTP API.

Holds the (hot-reloadable) config, the job/override stores, a plan cache, the
single-run slot, and the dependency-injection points (plan builder, candidate
provider) so the API is unit-testable without a live server.
"""
from __future__ import annotations

import re as _re

import os
import logging
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Dict, List, Optional

from finmeta.config.loading import ConfigError, load_config
from finmeta.config.models import Config
from finmeta.engine import alerts, jobs, notify
from finmeta.engine.plan import WritePlan
from finmeta.jellyfin_client import PathMapper
from finmeta.media_server import MediaServer, make_media_server
from finmeta.sources.factory import build_sources
from finmeta.sources.tmdb import TmdbClient

from finmeta.api.atomic import write_text_atomic
from finmeta.api.overrides import OverrideStore, register_from_plans
from finmeta.api.secrets import SecretsStore, secret_specs
from finmeta.config.secretspec import (
    migrate_server_secret, resolve_secret as _resolve_secret, server_secret_name)
from finmeta.api.auth import AuthStore, SessionManager, LoginRateLimiter

DEFAULT_CONFIG_PATH = "config/config.yml"


#: Cap on AppContext._cache (audit 2026-11-11 "C3"): browsing a library adds
#: one entry per item viewed plus one per page, and nothing ever evicted
#: them -- a steady memory climb on a long-lived instance with a large
#: library. An LRU of this size comfortably covers one operator's working
#: set (a library's worth of browsing) while bounding worst case.
_PLAN_CACHE_MAX_ENTRIES = 64
_log = logging.getLogger(__name__)


class AppContext:
    """Everything a request handler needs, plus the lifecycle knobs."""

    def __init__(
        self,
        config_path: str = DEFAULT_CONFIG_PATH,
        *,
        config_dir: Optional[str] = None,
        db_path: Optional[str] = None,
        overrides_path: Optional[str] = None,
        plan_builder: Optional[Callable] = None,
        candidates_provider: Optional[Callable] = None,
        service_testers: Optional[Dict[str, Callable]] = None,
    ):
        from finmeta.engine.plan_builder import build_plan
        self._config_path = Path(config_path)
        self._config_dir = Path(config_dir) if config_dir else self._config_path.parent
        self._db_path = Path(db_path) if db_path else self._config_dir / "jobs.db"
        self._overrides_path = (Path(overrides_path) if overrides_path
                                else self._config_dir / "overrides.db")
        self._plan_builder = plan_builder or build_plan
        self._candidates_provider = candidates_provider

        self._cfg: Config = load_config(self._config_path)
        self._gen = 0
        self._cfg_lock = threading.RLock()
        self._claim_lock = threading.Lock()
        self._active_run: Optional[str] = None
        self._active_run_scope: Optional[Dict[str, Optional[str]]] = None
        # Jellyfin webhook (ItemAdded): items that arrived while a run was
        # already active, drained one at a time as each run finishes (see
        # run_service._worker) -- never dropped, never piled into one giant
        # run. A dedup set so a burst of duplicate webhook calls for the same
        # item (Jellyfin can fire more than one per import) only queues once.
        self._webhook_queue: List[str] = []
        self._webhook_queued_set: set = set()
        # Scheduled library-scoped runs waiting for the slot. A schedule that
        # names several libraries used to add one cron job PER library on the
        # same trigger: they all fired at once, the first won the single run
        # slot and the rest were dropped with "a run is already in progress"
        # and never retried (confirmed live 2026-11-06 -- the operator's
        # nightly apply only ever ran one of its three libraries). Queued on
        # the same FIFO treatment as the webhook items above instead.
        self._library_queue: List[tuple] = []
        self._library_queued_set: set = set()
        self._cache: "OrderedDict[tuple, WritePlan]" = OrderedDict()
        self._cache_lock = threading.Lock()
        self.preview_inputs: Dict[tuple, tuple] = {}  # routes_settings._preview_inputs
        self.overrides = OverrideStore(self._overrides_path)
        try:  # once per overrides.db: state under old server ids -> TMDb keys
            register_from_plans(self._config_dir, self._overrides_path)
        except Exception:
            _log.warning("stable keys: migration from saved plans failed", exc_info=True)
        secrets_path = self._config_dir / "secrets.yml"
        self.secrets = SecretsStore(
            secrets_path,
            secret_key=os.environ.get("FINMETA_SECRET_KEY"),
        )
        migrate_server_secret(self._cfg, self.secrets, self._config_dir / ".server-key-migrated")
        self.auth = AuthStore(self._config_dir)
        # secretspec.secret_specs consults the store for already-saved instance
        # keys whose config entry does not exist yet (S9d2-fix2 step 0a).
        self.secrets_store = self.secrets
        self.sessions = SessionManager()
        self.login_limiter = LoginRateLimiter()
        self.service_testers = service_testers
        self._config_error: Optional[str] = None
        self.scheduler = None
        # 2.4 notifications: runs the webhook started (their apply is worded as
        # "new title"), and each channel's last send result for Settings.
        self.webhook_runs: set = set()
        self.notify_status: Dict[str, dict] = {}
        jobs.set_finish_listener(self._db_path, self._on_run_finished)
        alerts.set_sink(self._db_path, self.redact)

    # -- notifications (2.4) -----------------------------------------------
    def _on_run_finished(self, run_id: str, status: str) -> None:
        """jobs.finish_run hook: send off the run's thread, so a slow SMTP
        server or a dead ntfy never holds up (or fails) the run."""
        webhook = run_id in self.webhook_runs
        self.webhook_runs.discard(run_id)
        if status == "error":
            self._alert_run_failed(run_id)
        if status not in ("ok", "error") or not notify.enabled_channels(self._cfg.notifications):
            return
        threading.Thread(target=self._notify_run, args=(self._cfg, run_id, webhook),
                         name=f"notify-{run_id}", daemon=True).start()

    def _alert_run_failed(self, run_id: str) -> None:
        try:
            run = jobs.get_run(self._db_path, run_id) or {}
            detail = f"{run.get('action') or ''} · {run.get('scope') or ''}"
            # Count only: error lines can carry titles or media paths (operator 2026-12-04).
            n = sum(1 for e in jobs.get_job_log(self._db_path, run_id) if e["level"] == "error")
            if n:
                detail += f" · {n} error{'s' if n != 1 else ''}"
            # One row per action+scope: repeated failures merge into a ×N count (operator 2026-12-04).
            key = f"run_failed:{run.get('action') or ''}:{run.get('scope') or ''}"
            alerts.record("run_failed", key, "Run failed", detail, "#/activity")
        except Exception:  # noqa: BLE001 - never break the run's finish hook
            logging.getLogger(__name__).debug("run_failed alert skipped", exc_info=True)

    def _notify_run(self, cfg: Config, run_id: str, webhook: bool) -> None:
        item_name = None
        run = jobs.get_run(self._db_path, run_id) or {}
        scope = run.get("scope") or ""
        if scope.startswith("item:"):
            jf = None
            try:
                jf = self.make_jellyfin(cfg)
                item_name = jf.get_item(scope[5:]).name
            except Exception:  # noqa: BLE001 -- the name is cosmetic
                item_name = None
            finally:
                if jf is not None:
                    jf.close()
        msg = notify.message_for_run(cfg, self._db_path, run_id, webhook=webhook,
                                     item_name=item_name)
        if msg is not None:
            self.send_notification(cfg, msg)

    def send_notification(self, cfg: Config, msg: "notify.Message",
                          channels: Optional[List[str]] = None) -> Dict[str, Optional[str]]:
        """Send through every enabled channel (or just ``channels``); record and
        log each result. Never raises."""
        ncfg = cfg.notifications
        if channels is None:
            results = notify.send_all(ncfg, self.resolve_secret, msg)
        else:
            results = {}
            for ch in channels:
                try:
                    notify.send(ncfg, ch, self.resolve_secret(notify.SECRET_FOR[ch]), msg)
                    results[ch] = None
                except Exception as exc:  # noqa: BLE001 -- reported, never raised
                    results[ch] = str(exc) or type(exc).__name__
        now = jobs._utcnow()
        for ch, err in results.items():
            err = self.redact(err) if err else None
            self.notify_status[ch] = {"ok": err is None, "at": now, "error": err}
            if err:
                _log.warning("notification via %s failed: %s", ch, err)
        return {ch: self.notify_status[ch]["error"] for ch in results}

    # -- config -------------------------------------------------------------
    @property
    def config(self) -> Config:
        return self._cfg

    @property
    def config_path(self) -> Path:
        return self._config_path

    @property
    def config_dir(self) -> Path:
        return self._config_dir

    @property
    def db_path(self) -> Path:
        return self._db_path

    def proxy_roots(self, cfg: Optional[Config] = None) -> List[Path]:
        """Directories a LOCAL candidate ref may be served from by the proxy.

        Deliberately an allowlist of the places artwork legitimately lives --
        the local asset source, Finmeta's own artwork-lifecycle directories,
        and the media roots from ``path_mappings`` -- and NOT ``config_dir``
        itself, which also holds ``secrets.yml`` / ``auth.yml`` /
        ``config.yml``. See ``api.proxy`` for why the ref cannot be trusted.

        Delegates to ``engine.candidate_ref.default_allowed_roots`` (audit
        2026-11-11): ``engine/plan_builder.py`` needs this exact same policy
        for a stored manual override and cannot import this api-layer class,
        so the computation itself now lives in the engine package with this
        method as its one caller here.
        """
        from finmeta.engine.candidate_ref import default_allowed_roots
        return default_allowed_roots(cfg or self.config, self._config_dir)

    @property
    def gen(self) -> int:
        return self._gen

    @property
    def config_error(self) -> Optional[str]:
        return self._config_error

    def current_secret_values(self) -> List[str]:
        """All live secret values (UI store + env overrides) for redaction."""
        vals = list(self.secrets.values())
        for spec in secret_specs(self._cfg):
            ev = os.environ.get(spec.env_var)
            if ev:
                vals.append(ev)
        return vals

    def redact(self, text):
        """Scrub known secret values out of ``text`` (D2)."""
        from finmeta.api.secrets import Redactor
        return Redactor(self.current_secret_values()).redact(text)

    def last_good_path(self) -> Path:
        return self._config_dir / "config.last-good.yml"

    def config_text(self) -> str:
        return self._config_path.read_text()

    def _apply_config(self, cfg: Config) -> None:
        self._cfg = cfg
        self._gen += 1
        self._config_error = None
        with self._cache_lock:
            self._cache.clear()

    def reload(self) -> tuple:
        """Re-read config from disk. Returns (ok, error_message).

        On failure the previously-loaded config is kept.
        """
        try:
            cfg = load_config(self._config_path)
        except ConfigError as exc:
            self._config_error = str(exc)
            alerts.record("config_error", "config_error", "Config could not be loaded",
                          str(exc), "#/settings")
            return (False, str(exc))
        with self._cfg_lock:
            self._apply_config(cfg)
        self.reschedule()
        return (True, None)

    def put_config(self, yaml_text: str) -> None:
        """Validate ``yaml_text``, then write it and reload.

        Raises :class:`ConfigError` (no write) if validation fails. On success
        the previous config is saved as ``config.last-good.yml`` so it can be
        restored via ``POST /api/config/undo``.
        """
        import yaml as _yaml
        try:
            data = _yaml.safe_load(yaml_text)
        except _yaml.YAMLError as exc:
            raise ConfigError(f"invalid YAML: {exc}") from exc
        # S9d2-fix2 step B: redacted secret values come back in the raw YAML as
        # the fixed marker string (or empty). Restore the STORED value for those
        # fields so a GET -> PUT round-trip never loses or corrupts them; the
        # marker itself is never persisted. Re-serialize from the restored dict.
        if isinstance(data, dict):
            data = self._restore_redacted_secrets(data)
            # S9d4c Fase A step 5: GET /api/config's `parsed` annotates each
            # media_apps instance with api_key_valid (S9f1b step 4) for display
            # only -- strip it here so a GET -> edit -> PUT round trip that
            # (accidentally or not) carries it along never 400s on an unknown
            # field, and it's never written to disk.
            data = self._strip_readonly_media_app_fields(data)
            # Re-serialize from the restored dict so the stored values — not the
            # marker — are what gets written to disk.
            yaml_text = _yaml.safe_dump(data, sort_keys=True, default_flow_style=False)
        try:
            cfg = Config(**(data or {}))
        except Exception as exc:
            raise ConfigError(f"invalid config: {exc}") from exc
        # Save the current (previous) config as last-good before overwriting.
        write_text_atomic(self.last_good_path(), self._config_path.read_text())
        with self._cfg_lock:
            self._apply_config(cfg)
        # Audit 2026-11-11 "B7": config.yml -- the file whose loss stops the
        # app from starting at all -- used to be written with a plain
        # Path.write_text(), which truncates the file before writing the
        # new content. A crash, a full disk or a container kill mid-write
        # left a truncated or empty config.yml, discovered only on the next
        # restart. write_text_atomic (temp file in the same directory +
        # fsync + os.replace) means a reader always sees either the whole
        # old file or the whole new one, the same guarantee secrets.yml/
        # auth.yml already had (api.atomic, "H3"). (The in-memory config
        # was already applied above regardless -- a failed write here
        # would leave memory NEW and disk OLD, which the previous
        # docstring here described backwards; this does not change that
        # ordering, only makes the write itself safe.)
        write_text_atomic(
            self._config_path,
            yaml_text if yaml_text.endswith("\n") else yaml_text + "\n")
        self.reschedule()

    @staticmethod
    def _secret_name_fields(data):
        """Yield (container, key) for every media_apps api_key field in ``data``."""
        apps = data.get("media_apps") if isinstance(data, dict) else None
        if not isinstance(apps, dict):
            return
        for kind in ("sonarr", "radarr"):
            for inst in apps.get(kind) or []:
                if isinstance(inst, dict) and "api_key" in inst:
                    yield inst, "api_key"

    @staticmethod
    def _strip_readonly_media_app_fields(data):
        """Remove server-computed fields (``api_key_valid``) GET /api/config
        annotates media_apps instances with -- never valid input, must never
        be persisted (S9d4c Fase A step 5)."""
        apps = data.get("media_apps") if isinstance(data, dict) else None
        if not isinstance(apps, dict):
            return data
        for kind in ("sonarr", "radarr"):
            for inst in apps.get(kind) or []:
                if isinstance(inst, dict):
                    inst.pop("api_key_valid", None)
        return data

    def _restore_redacted_secrets(self, data):
        """Replace marker/empty values in secret-named fields with the stored value.

        A field carrying the fixed redaction marker (or empty) means "the live
        response redacted whatever was here" — restore the instance's PREVIOUS
        secret name so a GET -> PUT round-trip keeps it. A real secret NAME that
        already exists in the store is kept as-is; a marker with no previous
        name degrades to empty (never the marker itself)."""
        marker = "__FINMETA_SECRET__"
        for container, key in self._secret_name_fields(data):
            val = container.get(key)
            if not isinstance(val, str):
                continue
            prev_name = self._prev_arr_secret_name(container.get("name"))
            if val == marker:
                # Restore a known secret NAME for this instance (one that exists
                # in the store). Never restore a raw value: config holds NAMES,
                # the store holds VALUES. If no known name exists, degrade to
                # empty — the operator re-enters the key in the UI.
                container[key] = self._known_secret_name_for(container.get("name")) or ""
            elif val == "":
                if prev_name and self.secrets.has(prev_name):
                    container[key] = prev_name  # blank edit with a live secret = keep it
            elif self.secrets is not None and self.secrets.has(val):
                pass  # real, known secret name — keep it
        return data

    def _prev_arr_secret_name(self, inst_name):
        for kind in ("sonarr", "radarr"):
            for inst in getattr(self._cfg.media_apps, kind, []):
                if inst.name == inst_name and inst.api_key:
                    return inst.api_key
        return None

    def _known_secret_name_for(self, inst_name):
        """A secret NAME (present in the store) associated with this instance.

        Prefers the instance's previous name; falls back to the form-generated
        ``<kind>_<inst>_api_key`` convention used by the Add/Edit form."""
        prev = self._prev_arr_secret_name(inst_name)
        if prev and self.secrets is not None and self.secrets.has(prev):
            return prev
        for kind in ("sonarr", "radarr"):
            name = f"{kind}_{_re.sub(r'[^a-z0-9]+', '_', str(inst_name).lower()).strip('_') or 'instance'}_api_key"
            if self.secrets is not None and self.secrets.has(name):
                return name
        return None

    def undo_config(self) -> bool:
        """Restore ``config.last-good.yml`` over the live config and reload."""
        lg = self.last_good_path()
        if not lg.is_file():
            return False
        write_text_atomic(self._config_path, lg.read_text())  # audit "B7"
        ok, _err = self.reload()
        return ok

    # -- secret resolution (single source for every consumer) ---------------
    def resolve_secret(self, name: str) -> Optional[str]:
        """Resolve a secret by name: env var first, then the Settings store.

        Reads the live store on every call, so a secret saved via Settings takes
        effect immediately without a restart.
        """
        return _resolve_secret(self._cfg, self.secrets, name)

    # -- client factories ---------------------------------------------------
    def make_jellyfin(self, cfg: Optional[Config] = None) -> MediaServer:
        cfg = cfg or self._cfg
        return make_media_server(cfg.server, _resolve_secret(
            cfg, self.secrets, server_secret_name(cfg.server.type)))

    def make_tmdb(self, cfg: Optional[Config] = None) -> TmdbClient:
        cfg = cfg or self._cfg
        return TmdbClient(
            api_key=self.resolve_secret("tmdb_key") or "",
            cache_path=str(self._config_dir / "cache.db"),
        )

    def make_sources(self, cfg: Optional[Config] = None) -> Dict[str, object]:
        cfg = cfg or self._cfg
        return build_sources(cfg, cache_path=str(self._config_dir / "cache.db"),
                             secrets=self.secrets)

    def make_mapper(self, cfg: Optional[Config] = None) -> PathMapper:
        cfg = cfg or self._cfg
        return PathMapper.from_config(
            [{"jellyfin": m.jellyfin, "local": m.local} for m in cfg.path_mappings])

    # -- plan cache ---------------------------------------------------------
    def _plan_key(
        self, library: Optional[str], item_id: Optional[str],
        limit: Optional[int], offset: int,
    ) -> str:
        if item_id:
            return f"item:{item_id}"
        if library:
            # Paginated and full requests for the same library must not share
            # a cache entry -- a page request only builds that page's items.
            page = f":{limit}:{offset}" if limit is not None else ""
            return f"lib:{library}{page}"
        return "lib:*"

    def get_plan(
        self, library: Optional[str] = None, item_id: Optional[str] = None,
        limit: Optional[int] = None, offset: int = 0,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> WritePlan:
        """Return the WritePlan for a scope, building (and caching) if needed.

        ``limit``/``offset`` (single-library scope only) bound the expensive
        per-item work (TMDb/fanart/etc. lookups) to one page -- see
        ``plan_builder.build_plan`` -- so browsing a library with hundreds of
        titles doesn't block on building a plan for every one of them.
        ``progress_cb`` is forwarded straight to ``build_plan`` (never called
        at all on a cache hit, since no work happens then).
        """
        cfg = self._cfg
        key = self._plan_key(library, item_id, limit, offset)
        cache_key = (self._gen, key)
        with self._cache_lock:
            hit = self._cache.get(cache_key)
            if hit is not None:
                self._cache.move_to_end(cache_key)  # LRU: mark as recently used
                return hit
        jf = self.make_jellyfin(cfg)
        tmdb = self.make_tmdb(cfg)
        sources = self.make_sources(cfg)
        try:
            plan = self._plan_builder(
                cfg, jf, tmdb, sources,
                library=library, item_id=item_id, config_dir=self._config_dir,
                secrets=self.secrets, limit=limit, offset=offset,
                progress_cb=progress_cb,
            )
        finally:
            jf.close()
            try:
                tmdb.close()
            except Exception:  # noqa: S110 -- best-effort connection close, nothing to act on
                pass
        plan = self._apply_overrides(plan)
        with self._cache_lock:
            self._cache[cache_key] = plan
            self._cache.move_to_end(cache_key)
            while len(self._cache) > _PLAN_CACHE_MAX_ENTRIES:
                self._cache.popitem(last=False)  # evict least-recently-used
        return plan

    def _apply_overrides(self, plan: WritePlan) -> WritePlan:
        from finmeta.api.overrides import apply_overrides, apply_skips
        if not plan.items:
            return plan
        item_ids = [ip.item_id for ip in plan.items]
        ovs = self.overrides.all_by_item(item_ids)
        # Audit 2026-11-11 "A1"/"B5": a stored override ref is hashed/fetched
        # through the same allowed-roots policy as the proxy and plan_builder.
        plan = apply_overrides(plan, ovs, allowed_roots=self.proxy_roots())
        skips = self.overrides.skipped_by_item(item_ids)  # S9d4b per-row skip
        return apply_skips(plan, skips)

    def invalidate_plans(self) -> None:
        with self._cache_lock:
            self._cache.clear()

    # -- candidate selection ------------------------------------------------
    def set_candidate(self, item_id: str, kind: str, ref: Optional[str],
                      source: Optional[str] = None) -> None:
        """Store (or clear) a manual candidate pick for ``item_id``/``kind``.

        Audit 2026-11-11 "A1": ``ref`` is validated against
        ``engine.candidate_ref`` policy BEFORE it is ever written to
        ``overrides.db`` -- this route used to store any string verbatim,
        which let a session user turn an arbitrary local path (e.g.
        ``config/secrets.yml``) into a poster ``FileWrite.source_ref`` that
        the executor would then write into the media tree and the proxy
        would then serve back byte-for-byte. Raises
        ``engine.candidate_ref.RefNotAllowed`` for the caller (the route) to
        turn into a 422 -- never silently accepted and never silently
        dropped.
        """
        if ref:
            from finmeta.engine.candidate_ref import validate as _validate_ref
            ref = _validate_ref(ref, allowed_roots=self.proxy_roots())
            self.overrides.set(item_id, kind, ref, source)
        else:
            self.overrides.clear(item_id, kind)
        self.invalidate_plans()

    # -- single-run slot ----------------------------------------------------
    @property
    def active_run(self) -> Optional[str]:
        with self._claim_lock:
            return self._active_run

    @property
    def active_run_scope(self) -> Optional[Dict[str, Optional[str]]]:
        """``{action, library, item_id}`` for whatever ``active_run`` is, or
        ``None`` when no run is active -- lets a client that reconnects after
        a page reload (job status was otherwise only ever held in the
        frontend's own in-memory state, see STATE.md "job status lost on
        page reload") work out WHICH panel to resume polling into, not just
        that something is running."""
        with self._claim_lock:
            return dict(self._active_run_scope) if self._active_run_scope else None

    def claim_run(self, run_id: str, *, action: Optional[str] = None,
                  library: Optional[str] = None, item_id: Optional[str] = None) -> bool:
        with self._claim_lock:
            if self._active_run is not None:
                return False
            self._active_run = run_id
            self._active_run_scope = {"action": action, "library": library, "item_id": item_id}
            return True

    def release_run(self, run_id: str) -> None:
        with self._claim_lock:
            if self._active_run == run_id:
                self._active_run = None
                self._active_run_scope = None

    def queue_webhook_item(self, item_id: str) -> None:
        """A run was active when the webhook fired -- remember this item so
        run_service._worker can submit it once the active run finishes."""
        with self._claim_lock:
            if item_id not in self._webhook_queued_set:
                self._webhook_queued_set.add(item_id)
                self._webhook_queue.append(item_id)

    def pop_webhook_item(self) -> Optional[str]:
        with self._claim_lock:
            if not self._webhook_queue:
                return None
            item_id = self._webhook_queue.pop(0)
            self._webhook_queued_set.discard(item_id)
            return item_id

    def queue_library_run(self, action: str, library: Optional[str], tier: int = 1) -> None:
        """Remember a scheduled library-scoped run that could not start yet.

        ``library=None`` (audit 2026-11-11 "B9") represents the "all
        configured libraries" scope -- a perfectly valid queue key, just
        like any named library.

        Drained one at a time by ``run_service._worker`` as each run releases
        the slot, exactly like ``queue_webhook_item``. Deduped: a schedule
        that fires again while its own earlier occurrence is still queued
        must not pile up two identical runs.

        ``tier`` is part of the key, and part of what comes back out: a
        scheduled deep scan whose later libraries were queued must not
        silently run them as plain scans (S10c).
        """
        key = (action, library, int(tier))
        with self._claim_lock:
            if key not in self._library_queued_set:
                self._library_queued_set.add(key)
                self._library_queue.append(key)

    def pop_library_run(self) -> Optional[tuple]:
        """``(action, library, tier)`` of the next queued run, or None."""
        with self._claim_lock:
            if not self._library_queue:
                return None
            key = self._library_queue.pop(0)
            self._library_queued_set.discard(key)
            return key

    def peek_webhook_queue(self) -> List[str]:
        """Snapshot of the pending single-item FIFO (S11a).

        Read-only and under the same lock the queue itself uses: the Activity
        Center must be able to SHOW pending work, which until now existed
        with no way to see it.
        """
        with self._claim_lock:
            return list(self._webhook_queue)

    def peek_library_queue(self) -> List[tuple]:
        """Snapshot of the pending ``(action, library, tier)`` queue (S11a)."""
        with self._claim_lock:
            return list(self._library_queue)

    def drop_webhook_item(self, item_id: str) -> bool:
        """Remove a pending item that has not started yet. True if dropped."""
        with self._claim_lock:
            if item_id not in self._webhook_queued_set:
                return False
            self._webhook_queued_set.discard(item_id)
            self._webhook_queue = [i for i in self._webhook_queue if i != item_id]
            return True

    def drop_library_run(self, action: str, library: Optional[str],
                         tier: int = 1) -> bool:
        """Remove a pending library run that has not started yet."""
        key = (action, library, int(tier))
        with self._claim_lock:
            if key not in self._library_queued_set:
                return False
            self._library_queued_set.discard(key)
            self._library_queue = [k for k in self._library_queue if k != key]
            return True

    def clear_queues(self) -> int:
        """Drop every pending item/library run. Returns how many were dropped.

        Operator-requested 2026-11-10: a bulk "fix all" can queue hundreds
        of single-item runs (each ~5-7s of live provider lookups) behind
        whichever one is currently running -- dropping them one at a time
        via drop_webhook_item/drop_library_run is not a realistic way out
        of that. Does NOT touch the run that is active right now (there is
        no cancellation point inside a running apply) -- only what has not
        started yet.
        """
        with self._claim_lock:
            n = len(self._webhook_queue) + len(self._library_queue)
            self._webhook_queue = []
            self._webhook_queued_set = set()
            self._library_queue = []
            self._library_queued_set = set()
            return n

    # -- scheduler hook -----------------------------------------------------
    def reschedule(self) -> None:
        if self.scheduler is not None:
            from finmeta.api import scheduler as sched
            sched.reschedule(self)

    # -- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        from finmeta.engine.image_packs import seed_bundled_packs
        seed_bundled_packs(self._config_dir)
        from finmeta.api import scheduler as sched
        sched.start(self)

    def shutdown(self) -> None:
        if self.scheduler is not None:
            self.scheduler.shutdown(wait=False)
            self.scheduler = None


__all__ = ["AppContext", "DEFAULT_CONFIG_PATH"]
