"""Library-health scan results and fixes (SPEC_S10 §E).

A scan itself is started through ``POST /api/runs`` with ``action: "scan"``
(it is a run: one slot, one job log, one progress stream). These routes read
what a scan found and submit the fixes Finmeta can actually perform.
"""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from finmeta.api.deps import get_ctx
from finmeta.api.run_service import submit_run
from finmeta.api.state import AppContext
from finmeta.engine import scan_store
from finmeta.engine.executor import reread_movie_nfo
from finmeta.engine.nfo import is_finmeta_nfo

logger = logging.getLogger("finmeta.api.scans")

router = APIRouter(prefix="/api", tags=["scans"])

# Fix kinds this API can act on; everything else is informational (the fix
# lives in Jellyfin/Sonarr/config, or there is deliberately no fix at all).
# `candidate_picker` (operator-requested 2026-11-10: "try to upgrade low
# quality artwork") is best-effort, not guaranteed -- the scanner only
# flags a kind as low-resolution when ranking already preferred it over
# every other source, so there may genuinely be nothing better. Trying
# costs nothing but a reshuffle + an apply, so it is still worth doing
# automatically rather than requiring a manual pick every time.
_ACTIONABLE = ("apply_item", "refresh_item", "candidate_picker", "unlock_refresh")

# An apply is one run per item. Fixing a whole library's worth of findings in
# one click would queue thousands of runs, so a single request is capped and
# the UI is expected to work through a filtered list instead.
MAX_FIX_ITEMS = 50


class FixRequest(BaseModel):
    finding_ids: List[int]


@router.get("/scans")
def list_scans(ctx: AppContext = Depends(get_ctx),
               limit: int = Query(default=20, ge=1, le=100)) -> dict:
    """Scans, newest first."""
    return {"scans": scan_store.list_scans(ctx.db_path, limit=limit)}


@router.get("/scans/latest")
def latest_scan(ctx: AppContext = Depends(get_ctx)) -> dict:
    """The newest scan plus its finding counts, or ``{"scan": null}``.

    Includes a still-running scan: the UI shows live counts while it works.
    """
    scan = scan_store.latest_scan(ctx.db_path)
    ignored = scan_store.count_ignores(ctx.db_path)
    if scan is None:
        return {"scan": None, "counts": {"by_severity": {}, "by_group": {},
                                         "by_check": {}}, "ignored": ignored}
    return {"scan": scan, "counts": scan_store.scan_counts(ctx.db_path,
                                                           scan["scan_id"]),
            "ignored": ignored}


@router.post("/scans/{scan_id}/ignore")
def ignore_findings(scan_id: str, body: FixRequest,
                    ctx: AppContext = Depends(get_ctx)) -> dict:
    """Hide findings the operator doesn't want fixed -- in this scan and in
    every later one (remembered per item + check). Writes no media."""
    if scan_store.get_scan(ctx.db_path, scan_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown scan {scan_id!r}")
    if not body.finding_ids:
        raise HTTPException(status_code=422, detail="finding_ids must not be empty")
    return {"ignored": scan_store.ignore_findings(ctx.db_path, scan_id, body.finding_ids)}


@router.delete("/scan-ignores")
def clear_ignores(ctx: AppContext = Depends(get_ctx)) -> dict:
    """Forget every ignored finding; the next scan reports them again."""
    return {"cleared": scan_store.clear_ignores(ctx.db_path)}


@router.get("/scans/{scan_id}")
def get_scan(scan_id: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    scan = scan_store.get_scan(ctx.db_path, scan_id)
    if scan is None:
        raise HTTPException(status_code=404, detail=f"unknown scan {scan_id!r}")
    return {"scan": scan,
            "counts": scan_store.scan_counts(ctx.db_path, scan_id)}


@router.get("/scans/{scan_id}/stats")
def scan_stats(scan_id: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    """S12d: per-library breakdowns gathered by this scan (resolution, HDR,
    audio, genre, decade, official rating, type). Empty for scans run
    before statistics existed."""
    if scan_store.get_scan(ctx.db_path, scan_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown scan {scan_id!r}")
    return {"libraries": scan_store.get_scan_stats(ctx.db_path, scan_id)}


@router.get("/scans/{scan_id}/findings")
def scan_findings(
    scan_id: str, ctx: AppContext = Depends(get_ctx),
    library: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    check: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict:
    """One page of findings. ``check`` takes a group or a full check code."""
    if scan_store.get_scan(ctx.db_path, scan_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown scan {scan_id!r}")
    if severity and severity not in scan_store.SEVERITIES:
        raise HTTPException(
            status_code=422,
            detail=f"severity must be one of {', '.join(scan_store.SEVERITIES)}")
    findings, total = scan_store.list_findings(
        ctx.db_path, scan_id, library=library, severity=severity, check=check,
        limit=limit, offset=offset)
    return {"scan_id": scan_id, "findings": findings, "total": total,
            "limit": limit, "offset": offset,
            "has_more": offset + len(findings) < total}


@router.post("/scans/{scan_id}/fix")
def fix_findings(scan_id: str, body: FixRequest,
                 ctx: AppContext = Depends(get_ctx)) -> dict:
    """Submit the fixes for the named findings (SPEC_S10 §E, §G).

    - ``apply_item``   -> one item-scope apply run per distinct item, through
      the normal single-slot/FIFO mechanics (the first starts, the rest queue).
      Refused as a whole while ``dry_run`` is true: half-applying a selection
      because the flag is set would be worse than doing nothing.
    - ``refresh_item`` -> ask Jellyfin to re-read what is already on disk. No
      run, no media write, so this is allowed under ``dry_run``.
    - ``unlock_refresh`` -> ONE paced background ``unlock`` run for all the
      selected series (``engine.lock_repair``), not counted against
      ``MAX_FIX_ITEMS``. Allowed under ``dry_run``; the run itself skips a
      series whose tvshow.nfo would need a write.
    - ``candidate_picker`` -> same reshuffle+clear-lock the manual "Re-pick"
      button does (``POST /items/{id}/reshuffle``), for the specific kind(s)
      the finding flagged, then folded into the same apply run as any other
      ``apply_item`` fix for that item. Best-effort: ranking already
      preferred this candidate over every other source, so there may be
      nothing better -- rescan to see whether it actually improved.
    - anything else    -> reported back in ``not_fixable``; the UI should not
      have offered a button for it.

    ``fixed_at`` is stamped on what was submitted. The fix is NOT re-verified
    here -- the next scan is the source of truth.
    """
    if scan_store.get_scan(ctx.db_path, scan_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown scan {scan_id!r}")
    if not body.finding_ids:
        raise HTTPException(status_code=422, detail="finding_ids must not be empty")

    rows = scan_store.findings_by_ids(ctx.db_path, scan_id, body.finding_ids)
    known = {r["id"] for r in rows}
    unknown = [i for i in body.finding_ids if i not in known]

    actionable = [r for r in rows if r["fix_kind"] in _ACTIONABLE and r["item_id"]]
    actionable_ids = {r["id"] for r in actionable}
    not_fixable = [r["id"] for r in rows if r["id"] not in actionable_ids]

    apply_rows = [r for r in actionable if r["fix_kind"] == "apply_item"]
    refresh_rows = [r for r in actionable if r["fix_kind"] == "refresh_item"]
    pick_rows = [r for r in actionable if r["fix_kind"] == "candidate_picker"]

    # A candidate_picker fix folds into the same apply run as any other
    # apply_item fix on that item -- one item never gets two competing
    # applies just because it has both kinds of finding.
    apply_items = _distinct([r["item_id"] for r in apply_rows] + [r["item_id"] for r in pick_rows])
    refresh_items = _distinct([r["item_id"] for r in refresh_rows])
    unlock_rows = [r for r in actionable if r["fix_kind"] == "unlock_refresh"]
    unlock_items = _distinct([r["item_id"] for r in unlock_rows])

    # Distinct items across both kinds: one item with an apply AND a refresh
    # finding is still one item (the UI batches by item -- counting it twice
    # here 422'd a 50-item batch as "51 > 50", operator-reported 2026-11-18).
    # unlock_refresh is not counted: all of it goes to ONE paced background
    # run (_submit_unlock), however many series -- not a run per item.
    n_items = len(set(apply_items) | set(refresh_items))
    if n_items > MAX_FIX_ITEMS:
        raise HTTPException(
            status_code=422,
            detail=f"too many items in one fix request "
                   f"({n_items} > {MAX_FIX_ITEMS}); "
                   "narrow the selection and fix in batches")

    if apply_items and ctx.config.dry_run:
        raise HTTPException(
            status_code=409,
            detail="dry_run is true -- set it to false in config before fixing "
                   "artwork/metadata (refresh-only fixes still work)")

    submitted: List[dict] = []
    fixed_ids: List[int] = []
    no_better: List[int] = []

    # Operator-reported 2026-11-18: "missing artwork" fixes ran an apply that
    # wrote nothing, and the finding came back every scan -- no source has
    # that image kind for the title. Check first; report those as no_source
    # instead of starting an apply that cannot help or stamping them fixed.
    no_source: List[int] = []
    missing = [r for r in apply_rows
               if r["check_code"].startswith("artwork.missing.") and (r["detail"] or {}).get("kind")]
    if missing:
        lookups = _candidates_by_item(ctx, _distinct([r["item_id"] for r in missing]))
        for r in missing:
            by_kind = lookups.get(r["item_id"])
            if by_kind is not None and not by_kind.get(r["detail"]["kind"]):
                no_source.append(r["id"])
        apply_rows = [r for r in apply_rows if r["id"] not in no_source]
        apply_items = _distinct([r["item_id"] for r in apply_rows] + [r["item_id"] for r in pick_rows])

    if unlock_items:
        entry = _submit_unlock(ctx, unlock_items)
        submitted.append(entry)
        if "run_id" in entry:
            fixed_ids.extend(r["id"] for r in unlock_rows)

    if refresh_items:
        jf = ctx.make_jellyfin()
        try:
            # Locked movie whose own Finmeta NFO already has the value (scanner
            # _unread_nfo): unlock first, or Jellyfin skips the NFO. Re-checked
            # here -- never unlock a lock the NFO will not restore.
            reread = {r["item_id"] for r in refresh_rows
                      if (nfo := (r["detail"] or {}).get("reread_nfo"))
                      and is_finmeta_nfo(Path(nfo))}
            for item_id in refresh_items:
                try:
                    if item_id in reread:
                        reread_movie_nfo(jf, item_id)
                    else:
                        jf.refresh_item(
                            item_id, metadata_refresh_mode="FullRefresh",
                            image_refresh_mode="FullRefresh",
                            replace_all_metadata=False, replace_all_images=False)
                    submitted.append({"item_id": item_id, "action": "refresh_item"})
                    fixed_ids.extend(r["id"] for r in refresh_rows
                                     if r["item_id"] == item_id)
                except Exception as exc:
                    logger.warning("refresh failed for %s: %s", item_id, exc)
                    submitted.append({"item_id": item_id, "action": "refresh_item",
                                      "error": ctx.redact(str(exc))})
        finally:
            jf.close()

    if pick_rows:
        # Operator-reported 2026-11-18: a low-res fix whose sources have
        # nothing wider re-downloaded the same image (written=0) and the
        # finding came back every scan. Report those as no_better; do not
        # reshuffle (a later apply would swap in a random, no-wider image),
        # apply or stamp them fixed.
        no_better = _pick_better_candidates(ctx, pick_rows)
        pick_rows = [r for r in pick_rows if r["id"] not in no_better]
        apply_items = _distinct([r["item_id"] for r in apply_rows] + [r["item_id"] for r in pick_rows])

    if pick_rows:
        # Same operation the manual "Re-pick" button performs (S9d4a/S9d5):
        # bump the reshuffle counter and clear the artwork lock for each
        # (item, kind) pair the findings named, so the apply below actually
        # re-resolves the candidate instead of repeating the locked one.
        kinds_by_item: dict = {}
        for r in pick_rows:
            kind = (r["detail"] or {}).get("kind")
            if kind:
                kinds_by_item.setdefault(r["item_id"], set()).add(kind)
        for item_id, kinds in kinds_by_item.items():
            for kind in kinds:
                ctx.overrides.increment_reshuffle(item_id, kind)
                ctx.overrides.clear_lock(item_id, kind)
        if kinds_by_item:
            ctx.invalidate_plans()

    # A truncated/unreadable file whose candidate is LOCKED (S9d5) would be
    # re-fetched from the very same ref forever -- e.g. an .svg logo written
    # as logo.png before the TMDb source learned to skip those. Drop the lock
    # so the apply resolves a fresh candidate.
    relock = [r for r in apply_rows
              if r["check_code"].startswith(("artwork_quality.tiny_file.", "artwork_quality.unreadable."))]
    for r in relock:
        kind = (r["detail"] or {}).get("kind")
        if kind:
            ctx.overrides.clear_lock(r["item_id"], kind)
    if relock:
        ctx.invalidate_plans()

    for item_id in apply_items:
        run_id, err = submit_run(ctx, "apply", item_id=item_id)
        if run_id:
            submitted.append({"item_id": item_id, "action": "apply_item",
                              "run_id": run_id})
        else:
            # The slot is busy: queue it on the same FIFO the webhook uses,
            # drained by run_service._worker as each run finishes.
            ctx.queue_webhook_item(item_id)
            submitted.append({"item_id": item_id, "action": "apply_item",
                              "queued": True, "detail": err})
        fixed_ids.extend(r["id"] for r in apply_rows if r["item_id"] == item_id)
        fixed_ids.extend(r["id"] for r in pick_rows if r["item_id"] == item_id)

    scan_store.mark_fixed(ctx.db_path, fixed_ids)
    return {"submitted": submitted, "not_fixable": not_fixable,
            "unknown": unknown, "no_better": no_better, "no_source": no_source}


def _pick_better_candidates(ctx: AppContext, pick_rows: List[dict]) -> List[int]:
    """For each low-resolution finding, pick a candidate that actually passes.

    The reshuffle alone changes nothing under the default ``best_rated``
    preset (operator-reported 2026-11-16: "try automatic fix" did nothing).
    So: among the item's ranked candidates wider than the current file, take a
    random one of the best-ranked ``top_n`` that meet the scan's width floor
    (else simply the widest), and store it as the item's candidate pick --
    the same thing the manual picker does. Returns the finding ids for which
    the sources have nothing wider (the caller skips those).
    """
    import random

    from finmeta.engine.candidate_ref import RefNotAllowed

    cfg = ctx.config
    top_n = max(int(cfg.artwork_selection.top_n), 1)
    no_better: List[int] = []
    by_item: dict = {}
    for r in pick_rows:
        by_item.setdefault(r["item_id"], []).append(r)
    lookups = _candidates_by_item(ctx, list(by_item))
    for item_id, rows in by_item.items():
        by_kind = lookups.get(item_id)
        if by_kind is None:   # lookup failed: not "nothing wider" -- reshuffle+apply, best effort
            continue
        for r in rows:
            detail = r["detail"] or {}
            kind = detail.get("kind")
            have = int(detail.get("width") or 0)
            wider = [c for c in by_kind.get(kind, []) if (c.width or 0) > have]
            good = [c for c in wider if c.width >= int(detail.get("floor") or 0)][:top_n]
            choice = random.choice(good) if good else max(wider, key=lambda c: c.width, default=None)  # noqa: S311
            if choice is None:
                no_better.append(r["id"])
                continue
            try:
                ctx.set_candidate(item_id, kind, choice.ref, choice.source)
            except RefNotAllowed:
                no_better.append(r["id"])
    return no_better


def _candidates_by_item(ctx: AppContext, item_ids: List[str]) -> dict:
    """``{item_id: {kind: [Candidate, ...]} or None}`` -- None when the
    lookup itself failed (no TMDb key, provider down), which callers must
    not read as "the sources have nothing"."""
    from finmeta.api.routes_candidates import _default_candidates_provider

    cfg = ctx.config
    provider = ctx._candidates_provider or _default_candidates_provider

    def _opt(make):   # no TMDb key: lookups below then fail per item
        try:
            return make(cfg)
        except Exception as exc:
            logger.warning("candidate lookup degraded: %s", exc)
            return None

    out: dict = {}
    jf = ctx.make_jellyfin(cfg)
    tmdb = _opt(ctx.make_tmdb)
    try:
        sources = _opt(ctx.make_sources) or {}
        mapper = _opt(ctx.make_mapper)
        for item_id in item_ids:
            try:
                out[item_id], _ = provider(jf.get_item(item_id), cfg, jf, tmdb, sources, mapper)
            except Exception as exc:
                logger.warning("candidate lookup failed for %s: %s", item_id, exc)
                out[item_id] = None
    finally:
        jf.close()
        if tmdb is not None:
            tmdb.close()
    return out


def _submit_unlock(ctx: AppContext, series_ids: List[str]) -> dict:
    """Start the one paced ``unlock`` run for these series (lock repair)."""
    run_id, err = submit_run(ctx, "unlock", item_ids=series_ids)
    entry: dict = {"action": "unlock_refresh", "series": len(series_ids)}
    if run_id:
        entry["run_id"] = run_id
    else:
        # Not queued: a repair can run for an hour; the user retries once the
        # current run is done (the findings stay unfixed until then).
        entry["error"] = f"{err} -- try again when it has finished"
    return entry


@router.post("/scans/{scan_id}/unlock-all")
def unlock_all(scan_id: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Repair every ``metadata.locked_by_finmeta`` series this scan found, in
    one background run (Overview banner). Jellyfin-side plus Finmeta's own
    tvshow.nfo; series whose NFO needs a write are skipped under dry_run."""
    if scan_store.get_scan(ctx.db_path, scan_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown scan {scan_id!r}")
    rows, _ = scan_store.list_findings(ctx.db_path, scan_id,
                                       check="metadata.locked_by_finmeta", limit=100000)
    rows = [r for r in rows if r["item_id"] and not r.get("fixed_at")]
    if not rows:
        return {"submitted": [], "series": 0}
    entry = _submit_unlock(ctx, _distinct([r["item_id"] for r in rows]))
    if "run_id" in entry:
        scan_store.mark_fixed(ctx.db_path, [r["id"] for r in rows])
    return {"submitted": [entry], "series": entry["series"]}


@router.delete("/scans/{scan_id}")
def delete_scan(scan_id: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    if not scan_store.delete_scan(ctx.db_path, scan_id):
        raise HTTPException(status_code=404, detail=f"unknown scan {scan_id!r}")
    return {"deleted": scan_id}


def _distinct(values: List[Optional[str]]) -> List[str]:
    """Order-preserving unique, dropping empties."""
    out: List[str] = []
    for v in values:
        if v and v not in out:
            out.append(v)
    return out


# ---------------------------------------------------------------------------
# S15 duplicates: compare (D1), trash + Radarr handover (D2/D3)
# ---------------------------------------------------------------------------

class DuplicateCompareIn(BaseModel):
    item_ids: List[str] = Field(min_length=1, max_length=20)


class DuplicateRemoveIn(DuplicateCompareIn):
    remove_path: str = Field(min_length=1, max_length=4096)
    token: str = ""
    confirm_name: str = ""
    include_leftovers: bool = False


class TrashConfirmIn(BaseModel):
    confirm: str = ""


@contextmanager
def _dup_clients(ctx: AppContext):
    """(jellyfin, mapper, [(radarr name, client)]) for one request, all closed after."""
    from finmeta.arr.radarr import RadarrClient
    cfg = ctx.config
    radarrs = []
    for inst in cfg.media_apps.radarr:
        key = ctx.resolve_secret(inst.api_key) if inst.enabled else None
        if key:
            radarrs.append((inst.name, RadarrClient(
                inst.url, api_key=key, timeout=inst.timeout, verify_ssl=inst.verify_ssl)))
    jf = ctx.make_jellyfin(cfg)
    try:
        yield jf, ctx.make_mapper(cfg), radarrs
    finally:
        jf.close()
        for _, c in radarrs:
            c.close()


def _compare(ctx: AppContext, jf, mapper, radarrs, item_ids: List[str]) -> dict:
    from finmeta.engine.duplicates import compare
    out = compare(jf, mapper, radarrs, item_ids)
    out["warnings"] = [ctx.redact(w) for w in out["warnings"]]
    return out


def _roots(ctx: AppContext) -> List[str]:
    return [m.local for m in ctx.config.path_mappings]


@router.post("/duplicates/compare")
def compare_duplicates(body: DuplicateCompareIn, ctx: AppContext = Depends(get_ctx)) -> dict:
    """S15 D1: side-by-side comparison of a duplicate group's files (read-only)."""
    with _dup_clients(ctx) as (jf, mapper, radarrs):
        return _compare(ctx, jf, mapper, radarrs, body.item_ids)


@router.post("/duplicates/preview")
def preview_duplicate_removal(body: DuplicateRemoveIn, ctx: AppContext = Depends(get_ctx)) -> dict:
    """S15 D2: every safety check + the exact moves for removing ONE file. Writes nothing."""
    from finmeta.engine.dup_trash import preview
    with _dup_clients(ctx) as (jf, mapper, radarrs):
        cmp = _compare(ctx, jf, mapper, radarrs, body.item_ids)
    return preview(cmp, body.remove_path, _roots(ctx), ctx.config.dry_run, body.include_leftovers)


@router.post("/duplicates/remove")
def remove_duplicate(body: DuplicateRemoveIn, ctx: AppContext = Depends(get_ctx)) -> dict:
    """S15 D2/D3: move the file to the trash and hand Radarr over to the kept copy.

    Re-runs every check; the preview's token and the typed confirmation must
    match ("yes"). Takes the single run slot so no apply writes into the folder meanwhile.
    """
    import uuid as _uuid
    from finmeta.engine.dup_trash import DupRefused, execute
    from finmeta.engine.jobs import finish_run, init_db, log, start_run
    run_id = f"run-{int(time.time())}-{_uuid.uuid4().hex[:6]}"
    if not ctx.claim_run(run_id, action="duplicates"):
        raise HTTPException(status_code=409, detail="another run is active -- try again when it finishes")
    db = ctx.db_path
    try:
        init_db(db)
        start_run(db, run_id, "", action="duplicates", scope=f"file:{Path(body.remove_path).name}")
        with _dup_clients(ctx) as (jf, mapper, radarrs):
            cmp = _compare(ctx, jf, mapper, radarrs, body.item_ids)
            try:
                m = execute(cmp, body.remove_path, _roots(ctx), ctx.config.dry_run,
                            body.token, body.confirm_name, ctx.config_dir, dict(radarrs),
                            log=lambda s: log(db, run_id, "info", ctx.redact(s)),
                            include_leftovers=body.include_leftovers)
            except DupRefused as exc:
                log(db, run_id, "warn", ctx.redact(str(exc)))
                finish_run(db, run_id, "refused")
                raise HTTPException(status_code=409, detail=ctx.redact(str(exc))) from None
            for iid in body.item_ids:  # best effort: Jellyfin notices the file is gone
                try:
                    jf.refresh_item(iid, metadata_refresh_mode="Default", image_refresh_mode="Default")
                except Exception as exc:  # noqa: BLE001
                    log(db, run_id, "warn", ctx.redact(f"Jellyfin refresh {iid}: {exc}"))
        finish_run(db, run_id, "ok")
        ctx.invalidate_plans()
        return m
    except HTTPException:
        raise
    except Exception as exc:
        log(db, run_id, "error", ctx.redact(f"duplicate removal failed: {exc}"))
        finish_run(db, run_id, "error")
        raise HTTPException(status_code=500, detail=ctx.redact(str(exc))) from None
    finally:
        ctx.release_run(run_id)


@router.get("/duplicates/trash")
def duplicate_trash(ctx: AppContext = Depends(get_ctx)) -> dict:
    from finmeta.engine.dup_trash import RETENTION_DAYS, list_entries, purge_expired
    purge_expired(ctx.config_dir)
    return {"entries": list_entries(ctx.config_dir), "retention_days": RETENTION_DAYS}


def _trash_action(ctx: AppContext, fn) -> dict:
    from finmeta.engine.dup_trash import DupRefused
    run_id = f"run-{int(time.time())}-trash"
    if not ctx.claim_run(run_id, action="duplicates"):
        raise HTTPException(status_code=409, detail="another run is active -- try again when it finishes")
    try:
        return fn()
    except DupRefused as exc:
        raise HTTPException(status_code=409, detail=ctx.redact(str(exc))) from None
    finally:
        ctx.release_run(run_id)


@router.post("/duplicates/trash/{entry_id}/restore")
def restore_duplicate(entry_id: str, ctx: AppContext = Depends(get_ctx)) -> dict:
    from finmeta.engine.dup_trash import restore

    def go():
        with _dup_clients(ctx) as (_jf, _mapper, radarrs):
            return restore(ctx.config_dir, entry_id, dict(radarrs))
    out = _trash_action(ctx, go)
    ctx.invalidate_plans()
    return out


@router.post("/duplicates/trash/{entry_id}/purge")
def purge_duplicate(entry_id: str, body: TrashConfirmIn, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Delete one trash entry for good. ``confirm`` must be "yes"."""
    from finmeta.engine.dup_trash import DupRefused, confirmed, load, purge

    def go():
        load(ctx.config_dir, entry_id)  # 404s an unknown id first
        if not confirmed(body.confirm):
            raise DupRefused("type yes to confirm")
        return purge(ctx.config_dir, entry_id)
    return _trash_action(ctx, go)


@router.post("/duplicates/trash/empty")
def empty_duplicate_trash(body: TrashConfirmIn, ctx: AppContext = Depends(get_ctx)) -> dict:
    """Delete every trashed entry for good. ``confirm`` must be "yes"."""
    from finmeta.engine.dup_trash import DupRefused, confirmed, list_entries, purge

    def go():
        if not confirmed(body.confirm):
            raise DupRefused("type yes to confirm")
        ids = [m["id"] for m in list_entries(ctx.config_dir) if m["status"] == "trashed"]
        for i in ids:
            purge(ctx.config_dir, i)
        return {"purged": len(ids)}
    return _trash_action(ctx, go)


__all__ = ["router", "MAX_FIX_ITEMS"]
