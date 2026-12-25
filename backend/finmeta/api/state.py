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
from typing import Callable, Dict, List, Optional, Tuple

from finmeta.arr.radarr import RadarrClient
from finmeta.config.loading import ConfigError, explain_invalid, load_config
from finmeta.config.models import Config
from finmeta.engine import alerts, jobs, notify, scan_store
from finmeta.engine.plan import ProviderWarning, WritePlan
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


#: Cap on AppContext._cache (audit C3): browsing adds one entry per item and
#: per page; an LRU of this size covers a library's worth of browsing.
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
        main: Optional["AppContext"] = None,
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
        # Scheduled library-scoped runs waiting for the slot. Queued FIFO like
        # the webhook items above, so a schedule naming several libraries runs
        # them all instead of losing all but the first to the single run slot.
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
        # A further server (api.servers) shares the first one's login.
        self.auth = main.auth if main else AuthStore(self._config_dir)
        # secretspec.secret_specs consults the store for already-saved instance
        # keys whose config entry does not exist yet.
        self.secrets_store = self.secrets
        self.sessions = main.sessions if main else SessionManager()
        self.login_limiter = main.login_limiter if main else LoginRateLimiter()
        #: {file: server name} another server already writes; set by api.servers.
        self.written_by_others: Callable[[], Dict[str, str]] = dict
        self.service_testers = service_testers
        self._config_error: Optional[str] = None
        self.scheduler = None
        # 2.4 notifications: runs the webhook started (their apply is worded as
        # "new title"), and each channel's last send result for Settings.
        self.webhook_runs: set = set()
        self.notify_status: Dict[str, dict] = {}
        jobs.set_finish_listener(self._db_path, self._on_run_finished)
        self.alert_sink = (self._db_path, self.redact)
        if main is None:
            alerts.set_sink(*self.alert_sink)

    # -- notifications (2.4) -----------------------------------------------
    def _on_run_finished(self, run_id: str, status: str) -> None:
        """jobs.finish_run hook: send off the run's thread, so a slow SMTP
        server or a dead ntfy never holds up (or fails) the run."""
        webhook = run_id in self.webhook_runs
        self.webhook_runs.discard(run_id)
        if status in ("error", "partial"):
            self._alert_run_failed(run_id, status)
        if status not in ("ok", "error", "partial") or not notify.enabled_channels(self._cfg.notifications):
            return
        threading.Thread(target=self._notify_run, args=(self._cfg, run_id, webhook),
                         name=f"notify-{run_id}", daemon=True).start()

    def _alert_run_failed(self, run_id: str, status: str = "error") -> None:
        try:
            run = jobs.get_run(self._db_path, run_id) or {}
            detail = f"{run.get('action') or ''} · {run.get('scope') or ''}"
            # Count only: error lines can carry titles or media paths.
            n = sum(1 for e in jobs.get_job_log(self._db_path, run_id) if e["level"] == "error")
            if n:
                detail += f" · {n} error{'s' if n != 1 else ''}"
            # One row per action+scope: repeated failures merge into a ×N count.
            key = f"run_failed:{run.get('action') or ''}:{run.get('scope') or ''}"
            title = "Run failed" if status == "error" else "Run finished with errors"
            alerts.record("run_failed", key, title, detail, "#/activity",
                          sink=self.alert_sink)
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
        Delegates to ``engine.candidate_ref.default_allowed_roots``, which
        plan_builder shares.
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
                          str(exc), "#/settings", sink=self.alert_sink)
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
        # Redacted secret values come back in the raw YAML as the fixed marker
        # string (or empty). Restore the STORED value for those fields so a
        # GET -> PUT round-trip never loses or corrupts them; the marker itself
        # is never persisted. Re-serialize from the restored dict.
        if isinstance(data, dict):
            data = self._restore_redacted_secrets(data)
            # Strip the display-only api_key_valid so a GET -> PUT round trip
            # carrying it never 400s and it is never written to disk.
            data = self._strip_readonly_media_app_fields(data)
            # Re-serialize from the restored dict so the stored values — not the
            # marker — are what gets written to disk.
            yaml_text = _yaml.safe_dump(data, sort_keys=True, default_flow_style=False)
        try:
            cfg = Config(**(data or {}))
        except Exception as exc:
            raise ConfigError(f"invalid config: {explain_invalid(exc)}") from exc
        # Save the current (previous) config as last-good before overwriting.
        write_text_atomic(self.last_good_path(), self._config_path.read_text())
        # Audit B7: atomic write (temp + fsync + os.replace), so a crash
        # mid-write never leaves a truncated config.yml that stops the app
        # from starting. Before the running config changes: on a full disk the
        # two would differ until the next restart.
        write_text_atomic(
            self._config_path,
            yaml_text if yaml_text.endswith("\n") else yaml_text + "\n")
        with self._cfg_lock:
            self._apply_config(cfg)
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
        be persisted."""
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
                # empty — the user re-enters the key in the UI.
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
        """Swap the live config with ``config.last-good.yml`` and reload, so a
        second undo brings the change back. An invalid last-good changes nothing."""
        lg = self.last_good_path()
        if not lg.is_file():
            return False
        previous, current = lg.read_text(), self.config_text()
        try:
            load_config(lg)
        except ConfigError:
            return False
        write_text_atomic(lg, current)
        write_text_atomic(self._config_path, previous)  # audit B7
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
        jf = make_media_server(cfg.server, _resolve_secret(
            cfg, self.secrets, server_secret_name(cfg.server.type)))
        jf.id_fixes = self.overrides.id_fixes()
        jf.alert_sink = self.alert_sink
        return jf

    def make_radarrs(self, cfg: Optional[Config] = None) -> List[Tuple[str, RadarrClient]]:
        """(name, client) for every enabled Radarr with a key. The caller closes them."""
        return [(i.name, RadarrClient(i.url, api_key=key, timeout=i.timeout, verify_ssl=i.verify_ssl))
                for i in (cfg or self._cfg).media_apps.radarr
                if i.enabled and (key := self.resolve_secret(i.api_key))]

    def make_tmdb(self, cfg: Optional[Config] = None) -> TmdbClient:
        cfg = cfg or self._cfg
        tmdb = TmdbClient(
            api_key=self.resolve_secret("tmdb_key") or "",
            cache_path=str(self._config_dir / "cache.db"),
        )
        tmdb.alert_sink = self.alert_sink
        return tmdb

    def make_sources(self, cfg: Optional[Config] = None) -> Dict[str, object]:
        cfg = cfg or self._cfg
        sources = build_sources(cfg, cache_path=str(self._config_dir / "cache.db"),
                                secrets=self.secrets)
        if "tmdb" in sources:
            sources["tmdb"].alert_sink = self.alert_sink
        return sources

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
        if hit is not None:
            return self.leave_foreign_files(hit)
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
        return self.leave_foreign_files(plan)

    def leave_foreign_files(self, plan: WritePlan) -> WritePlan:
        """Drop the files another server already writes, and say so in the plan."""
        others = self.written_by_others()
        counts: Dict[str, int] = {}
        for ip in plan.items if others else []:
            keep = [f for f in ip.files if str(Path(f.target_path)) not in others]
            for f in ip.files if len(keep) != len(ip.files) else []:
                if who := others.get(str(Path(f.target_path))):
                    counts[who] = counts.get(who, 0) + 1
            ip.files = keep
        plan.provider_warnings += [
            ProviderWarning(provider=who, error="this server already writes these files, so they are left alone",
                            count=n) for who, n in counts.items()]
        return plan

    def _apply_overrides(self, plan: WritePlan) -> WritePlan:
        from finmeta.api.overrides import apply_overrides, apply_skips
        if not plan.items:
            return plan
        item_ids = [ip.item_id for ip in plan.items]
        ovs = self.overrides.all_by_item(item_ids)
        # Audit A1/B5: a stored override ref is hashed/fetched through the
        # same allowed-roots policy as the proxy and plan_builder.
        plan = apply_overrides(plan, ovs, allowed_roots=self.proxy_roots())
        skips = self.overrides.skipped_by_item(item_ids)  # per-row skip
        return apply_skips(plan, skips)

    def invalidate_plans(self) -> None:
        with self._cache_lock:
            self._cache.clear()

    # -- candidate selection ------------------------------------------------
    def set_candidate(self, item_id: str, kind: str, ref: Optional[str],
                      source: Optional[str] = None) -> None:
        """Store (or clear) a manual candidate pick for ``item_id``/``kind``.

        Audit A1: ``ref`` is validated against ``engine.candidate_ref`` policy
        BEFORE it is written to ``overrides.db``; otherwise a session user
        could turn any local path (e.g. ``config/secrets.yml``) into a poster
        source the executor writes and the proxy serves. Raises
        ``engine.candidate_ref.RefNotAllowed`` for the route to turn into a 422.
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
        a page reload work out WHICH panel to resume polling into, not just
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

        ``library=None`` (audit B9) represents the "all configured libraries"
        scope -- a valid queue key, like any named library.

        Drained one at a time by ``run_service._worker`` as each run releases
        the slot, exactly like ``queue_webhook_item``. Deduped: a schedule
        that fires again while its own earlier occurrence is still queued
        must not pile up two identical runs.

        ``tier`` is part of the key, and part of what comes back out: a
        scheduled deep scan whose later libraries were queued must not
        silently run them as plain scans.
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
        """Snapshot of the pending single-item FIFO, read under the queue's
        own lock (the Activity Center shows pending work)."""
        with self._claim_lock:
            return list(self._webhook_queue)

    def peek_library_queue(self) -> List[tuple]:
        """Snapshot of the pending ``(action, library, tier)`` queue."""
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

        A bulk "fix all" can queue hundreds of single-item runs; this clears
        them in one go. Does NOT touch the active run (there is no
        cancellation point inside a running apply).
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
        jobs.fail_unfinished(self._db_path)
        scan_store.fail_unfinished(self._db_path)
        from finmeta.api import scheduler as sched
        sched.start(self)

    def shutdown(self) -> None:
        if self.scheduler is not None:
            self.scheduler.shutdown(wait=False)
            self.scheduler = None


__all__ = ["AppContext", "DEFAULT_CONFIG_PATH"]
