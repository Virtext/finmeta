"""Run routes: start plan/apply, poll job status + log.

Undo lives in ``routes_activity`` (``POST /api/activity/{run_id}/undo``).

``GET /logs/export`` is a one-shot redacted text *download* over the most
recent runs (Sonarr/Radarr's "Log Files" convention), not a live paginated
list; it reuses ``engine.jobs.list_runs``/``get_job_log`` like the CLI.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from finmeta.engine.jobs import get_job_log, get_run, list_runs
from finmeta.engine.plan import WritePlan

from finmeta.api.deps import get_ctx
from finmeta.api.run_service import submit_run
from finmeta.api.scheduler import poster_rotation_job
from finmeta.api.state import AppContext

router = APIRouter(prefix="/api", tags=["runs"])

# Sonarr/Radarr-style log export is a bounded, on-demand download -- cap how
# far back it reaches so a long-lived install's full run history can't turn
# one click into an unbounded DB read / multi-MB response.
_MAX_EXPORTED_RUNS = 200


class RunRequest(BaseModel):
    action: str  # "plan" (dry-run) | "apply" | "scan" | "collections"
    library: Optional[str] = None
    item: Optional[str] = None
    # SPEC_S10: scan tier. 1 = Jellyfin + disk only, 2 = adds the
    # provider-backed checks. Ignored by plan/apply.
    tier: int = 1


@router.post("/runs", status_code=202)
def start_run(body: RunRequest, ctx: AppContext = Depends(get_ctx)) -> dict:
    if body.action not in ("plan", "apply", "scan", "collections"):
        raise HTTPException(status_code=422,
                            detail="action must be 'plan', 'apply', 'scan' or 'collections'")
    if body.tier not in (1, 2):
        raise HTTPException(status_code=422, detail="tier must be 1 or 2")
    run_id, err = submit_run(ctx, body.action, library=body.library,
                             item_id=body.item, tier=body.tier)
    if err:
        raise HTTPException(status_code=409, detail=err)
    return {"job_id": run_id, "status": "running", "action": body.action}


@router.post("/libraries/{library}/poster-rotation/run")
def poster_rotation_run(library: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Manual "Run now" trigger for a library's poster rotation
    (ProfilesPanel.tsx). Calls the exact same poster_rotation_job the cron
    schedule calls (scheduler.py) -- same guard conditions (enabled/dry_run/
    artwork.poster), same reshuffle+submit_run+queue_webhook_item chaining.
    Returns quickly: ranking + submitting/queuing a handful of applies, not a
    long-running job itself -- poll the returned run_id via GET /api/jobs/{id}
    like any other run, when present.
    """
    if library not in ctx.config.libraries:
        raise HTTPException(status_code=404, detail=f"unknown library {library!r}")
    return poster_rotation_job(ctx, library)


@router.post("/libraries/{library}/posters/rebuild")
def rebuild_posters(library: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Repair for posters with two overlay layers: drop the
    library's poster/season-poster locks that point at a local file, and start
    one library apply.

    Such a lock can name an already-overlaid base, which then gets badges on
    top of badges on every run. Without it the apply re-resolves the candidate
    from its source (an unlocked remote candidate is always the base, see
    engine.overlay.overlay_file_write). Kept: a lock on a source URL, and one
    whose base is stored under config/cache/bases -- both clean, so that poster
    keeps its image and is re-rendered from the local copy without a download.
    """
    lib_cfg = ctx.config.libraries.get(library)
    if lib_cfg is None:
        raise HTTPException(status_code=404, detail=f"unknown library {library!r}")
    if not lib_cfg.enabled:
        raise HTTPException(status_code=409, detail="enable the library first")
    if ctx.config.dry_run:
        raise HTTPException(status_code=409, detail="dry_run is true: nothing would be rewritten")
    jf = ctx.make_jellyfin(ctx.config)
    try:
        jf_lib = jf.get_library(library)
        if jf_lib is None:
            raise HTTPException(status_code=404, detail=f"library {library!r} not on the media server")
        types = ["Movie"] if lib_cfg.type == "movies" else ["Series"]
        ids = [it.id for it in jf.iter_items(parent_id=jf_lib.item_id, recursive=True,
                                              include_item_types=types, fields=None)]
    finally:
        close = getattr(jf, "close", None)
        if close:
            close()
    from finmeta.engine.overlay import stored_base_shas
    unlocked = ctx.overrides.clear_poster_locks(ids, stored_base_shas(ctx.config_dir))
    ctx.invalidate_plans()
    run_id, err = submit_run(ctx, "apply", library=library)
    if err:  # a run is active: queue behind it, like a scheduled run
        ctx.queue_library_run("apply", library)
        return {"job_id": None, "unlocked": unlocked, "queued": True}
    return {"job_id": run_id, "unlocked": unlocked, "queued": False}


@router.get("/logs/export", response_class=PlainTextResponse)
def export_logs(ctx: AppContext = Depends(get_ctx)) -> PlainTextResponse:
    """Download the most recent runs' logs as one redacted text file.

    Every run gets a header line (run_id, status, started/finished, write/
    API-call counts) followed by its job_log lines, oldest run first so the
    file reads top-to-bottom chronologically. ``ctx.redact`` runs over every
    line regardless of whether it was already redacted when first logged
    (most error-path lines are -- see run_service.py -- but this is the one
    place a miss there would actually leave the building, so it's covered
    again here rather than trusted)."""
    runs = list_runs(ctx.db_path)[:_MAX_EXPORTED_RUNS]
    runs.reverse()  # list_runs is newest-first; export oldest-first.
    lines: list[str] = []
    for run in runs:
        lines.append(
            f"===== {run['run_id']}  status={run['status']}  "
            f"started={run['started_at']}  finished={run['finished_at']}  "
            f"files_written={run['files_written']}  "
            f"files_unchanged={run['files_unchanged']}  "
            f"api_calls={run['api_calls']} ====="
        )
        for entry in get_job_log(ctx.db_path, run["run_id"]):
            lines.append(f"{entry['ts']} {entry['level'].upper():5s} {entry['message']}")
        lines.append("")
    body = ctx.redact("\n".join(lines)) if lines else "(no runs logged yet)"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    filename = f"finmeta-logs-{stamp}.txt"
    return PlainTextResponse(
        body, media_type="text/plain",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/runs/{run_id}/posters")
def plan_posters(run_id: str = PathParam(pattern=r"^run-\d+-[0-9a-f]+$"),
                 limit: int = Query(default=12, ge=1, le=60),
                 ctx: AppContext = Depends(get_ctx)) -> dict:
    """Posters a saved plan would change, for a look before applying it."""
    path = ctx.config_dir / "runs" / f"plan-{run_id[4:]}.json"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="the plan of this run is no longer kept")
    changed = [{"item_id": ip.item_id, "name": ip.item_name, "library": ip.library,
                "sha256": fw.content_sha256, "source_ref": fw.source_ref}
               for ip in WritePlan.from_json(path.read_text()).items for fw in ip.files
               if fw.kind == "poster" and fw.status != "unchanged"]
    return {"total": len(changed), "posters": changed[:limit]}


@router.get("/jobs/{job_id}")
def job(job_id: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    run = get_run(ctx.db_path, job_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"no such run {job_id!r}")
    log = get_job_log(ctx.db_path, job_id)
    # Surface provider warnings in the job payload.
    import re
    warnings = []
    for line in log:
        m = re.match(r"provider warning: (\S+) — (.*) \((\d+) item\(s\) affected\)$",
                     line["message"])
        if m:
            warnings.append({"provider": m.group(1), "error": m.group(2),
                             "count": int(m.group(3))})
    # A plan run never touches files_written/files_unchanged/api_calls (those
    # are apply-only counters, always 0 here) -- the real counts only exist
    # as the "plan ok ..." log line _do_plan writes. Parse it out so the UI
    # can show the actual numbers instead of a misleading 0/0/0 summary.
    plan_summary = None
    for line in log:
        m = re.match(
            r"plan ok items=(\d+) files=(\d+) unmatched=(\d+) actions=(\d+)"
            r"(?: format=(.*))? -> \S+$",
            line["message"],
        )
        if m:
            plan_summary = {
                "items": int(m.group(1)), "files": int(m.group(2)),
                "unmatched": int(m.group(3)), "actions": int(m.group(4)),
                "format": m.group(5) or None,
            }
    return {
        "run_id": run["run_id"], "status": run["status"],
        "started_at": run["started_at"], "finished_at": run["finished_at"],
        "files_written": run["files_written"],
        "files_unchanged": run["files_unchanged"],
        "api_calls": run["api_calls"],
        "log": log,
        "provider_warnings": warnings,
        "plan_summary": plan_summary,
    }




__all__ = ["router"]
