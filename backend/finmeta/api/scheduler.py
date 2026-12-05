"""APScheduler wiring: one cron job per config schedule (SPEC §10, §12).

Jobs run the same single-slot run path as the API (so two things can never
apply at once). On every config (re)load the jobs are removed and rebuilt from
the new config — this is the config hot-reload hook.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from finmeta.api.state import AppContext
from finmeta.api.run_service import submit_run
from finmeta.engine.poster_rotation import top_rated_items

logger = logging.getLogger("finmeta.api.scheduler")

#: How far back to look, on a fresh process start, for a cron occurrence
#: that should have fired but never did -- see ``_run_catch_up``.
_CATCH_UP_WINDOW = timedelta(hours=6)


def _job(context: AppContext, action: str, library: Optional[str],
         tier: int = 1) -> None:
    """One cron occurrence for a schedule with NO explicit library subset
    (``library=None``, "all configured libraries" -- the only scope that
    also builds preset/seasonal collections, see ``_build_jobs``).

    When the run slot is busy the occurrence is queued, not dropped
    (audit B9); ``library=None`` is a valid ``queue_library_run`` key.
    """
    run_id, err = submit_run(context, action, library=library, tier=tier)
    label = library or "all-libraries"
    if err:
        context.queue_library_run(action, library, tier)
        logger.warning("schedule queued (%s/%s): %s", action, label, err)
    else:
        logger.info("schedule started run %s (%s %s)", run_id, action, label)


def _libraries_job(context: AppContext, action: str, libraries: list,
                   tier: int = 1) -> None:
    """One cron occurrence for a schedule that names several libraries.

    Starts the first library and QUEUES the rest, drained one at a time by
    ``run_service._worker`` as each run releases the single run slot. One
    cron job per library would fire them all at once and lose all but the
    first to the run slot.

    Deliberately NOT collapsed into one combined ``library=None`` run: that
    scope also builds preset/seasonal collections (see ``_build_jobs``'s
    ``else`` branch), which an explicit library subset must not trigger.
    """
    if not libraries:
        return
    first, rest = libraries[0], list(libraries[1:])
    run_id, err = submit_run(context, action, library=first, tier=tier)
    if run_id:
        logger.info("schedule started run %s (%s %s)", run_id, action, first)
    else:
        context.queue_library_run(action, first, tier)
        logger.info("schedule queued %s/%s (%s)", action, first, err)
    for lib in rest:
        context.queue_library_run(action, lib, tier)
        logger.info("schedule queued %s/%s behind the active run", action, lib)


def poster_rotation_job(context: AppContext, library: str) -> dict:
    """Reshuffle+reapply the poster of a library's top-rated items.

    Submits the first item directly and queues the rest on the same
    single-item FIFO the webhook route uses (``queue_webhook_item``/
    ``pop_webhook_item``), reusing the single-run-slot chaining.

    Returns a result dict for the manual "Run now" trigger
    (``routes_runs.poster_rotation_run``); the cron job ignores it.
    """
    cfg = context.config
    lib_cfg = cfg.libraries.get(library)
    if lib_cfg is None or not lib_cfg.enabled or not lib_cfg.poster_rotation.enabled:
        return {"ok": False, "reason": "library not found, disabled, or poster rotation is off"}
    if cfg.dry_run:
        logger.warning("poster rotation skipped for %s: dry_run is true", library)
        return {"ok": False, "reason": "dry_run is true"}
    if not lib_cfg.artwork.poster:
        logger.warning("poster rotation skipped for %s: artwork.poster is off", library)
        return {"ok": False, "reason": "artwork.poster is off"}
    jf = context.make_jellyfin(cfg)
    item_types = ["Movie"] if lib_cfg.type == "movies" else ["Series"]
    items = top_rated_items(jf, library, lib_cfg.poster_rotation.item_count, item_types)
    media_type = "movie" if lib_cfg.type == "movies" else "tvshow"
    for it in items:  # a new server id must map to its key first, or the clears below miss
        context.overrides.register(it.id, media_type, it.tmdb_id())
    item_ids = [it.id for it in items]
    if not item_ids:
        logger.info("poster rotation: no rated items found for %s", library)
        return {"ok": True, "rotated": 0, "reason": "no rated items found"}
    for item_id in item_ids:
        context.overrides.increment_reshuffle(item_id, "poster")
        # Same as the manual Re-pick: a locked poster is reused as-is, so
        # without this the apply below re-wrote the same image ("unchanged").
        context.overrides.clear_lock(item_id, "poster")
    context.invalidate_plans()
    first, rest = item_ids[0], item_ids[1:]
    run_id, err = submit_run(context, "apply", item_id=first)
    queued = list(rest)
    if run_id:
        logger.info("poster rotation: apply started for %s (run %s)", first, run_id)
    else:
        context.queue_webhook_item(first)
        queued = [first] + queued
        logger.info("poster rotation: run busy (%s), queued %s", err, first)
    for item_id in rest:
        context.queue_webhook_item(item_id)
    logger.info("poster rotation: rotated %d item(s) in %s", len(item_ids), library)
    return {"ok": True, "rotated": len(item_ids), "run_id": run_id, "queued": queued}


def _build_jobs(context: AppContext, scheduler: BackgroundScheduler) -> None:
    cfg = context.config
    for i, sched in enumerate(cfg.schedules):
        trigger = CronTrigger.from_crontab(sched.cron)
        if sched.libraries and sched.action != "collections":
            # Explicit subset -> ONE job that runs the listed libraries one
            # after another on the single run slot (see _libraries_job).
            libs = list(sched.libraries)
            scheduler.add_job(
                _libraries_job,
                trigger=trigger,
                args=[context, sched.action, libs, sched.tier],
                id=f"sched-{i}-libs",
                name=f"{sched.action}:{','.join(libs)}",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300,
            )
        else:
            # Empty libraries list = "all configured libraries". Must be ONE
            # combined library=None run: preset/seasonal collections are only
            # built on that full scope (_build_api_actions requires
            # library_name is None).
            scheduler.add_job(
                _job,
                trigger=trigger,
                args=[context, sched.action, None, sched.tier],
                id=f"sched-{i}-all",
                name=f"{sched.action}:all-libraries",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300,
            )

    for lib_name, lib_cfg in cfg.libraries.items():
        rot = lib_cfg.poster_rotation
        if not rot.enabled:
            continue
        scheduler.add_job(
            poster_rotation_job,
            trigger=CronTrigger.from_crontab(rot.cron),
            args=[context, lib_name],
            id=f"poster-rotation-{lib_name}",
            name=f"poster_rotation:{lib_name}",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
        )


def _run_catch_up(scheduler: BackgroundScheduler) -> None:
    """Fire any job whose cron occurrence fell due in the last
    ``_CATCH_UP_WINDOW`` but was never actually run.

    The in-memory jobstore computes next fire times from *now* on start, so
    a cron time that passed while the container was down is never scheduled
    (``misfire_grace_time`` only covers delays in a running process).

    Re-running an apply/plan that already completed before the restart is a
    no-op (apply is idempotent); poster rotation may reshuffle once more
    than intended, accepted over silently dropping real runs.
    """
    now = datetime.now(scheduler.timezone)
    window_start = now - _CATCH_UP_WINDOW
    for job in scheduler.get_jobs():
        missed_at = job.trigger.get_next_fire_time(None, window_start)
        if missed_at is not None and missed_at <= now:
            logger.warning(
                "scheduler: %s missed its %s occurrence (process was not "
                "running) -- running it now as catch-up",
                job.id, missed_at.isoformat(),
            )
            scheduler.modify_job(job.id, next_run_time=now)


#: Job-id prefixes _build_jobs itself creates from config (schedules +
#: per-library poster rotation) -- these are what reschedule() removes and
#: rebuilds. Anything else on the scheduler is a one-shot job some OTHER
#: part of the app queued directly (e.g. routes_webhooks' debounced
#: "webhook-apply-<item_id>"), not derived from config at all.
_CONFIG_DERIVED_JOB_PREFIXES = ("sched-", "poster-rotation-")


def reschedule(context: AppContext) -> None:
    """Remove config-derived jobs and rebuild them from the current config.

    Only jobs whose id matches a config-derived prefix are touched (audit
    B8): a pending one-shot job such as the debounced
    "webhook-apply-<item_id>" must survive a config save.
    """
    scheduler: Optional[BackgroundScheduler] = context.scheduler
    if scheduler is None:
        return
    for job in list(scheduler.get_jobs()):
        if job.id.startswith(_CONFIG_DERIVED_JOB_PREFIXES):
            scheduler.remove_job(job.id)
    _build_jobs(context, scheduler)


def start(context: AppContext) -> None:
    if context.scheduler is not None:
        return
    scheduler = BackgroundScheduler()
    _build_jobs(context, scheduler)
    scheduler.start()
    context.scheduler = scheduler
    logger.info("scheduler started with %d job(s)", len(scheduler.get_jobs()))
    # Only on a genuinely fresh process -- reschedule() (config hot-reload)
    # must never re-trigger a job that correctly already ran minutes ago
    # under the just-replaced config.
    _run_catch_up(scheduler)


__all__ = ["start", "reschedule"]
