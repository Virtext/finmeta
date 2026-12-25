"""An apply must never act on a stale cached plan (found 2026-11-28).

AppContext caches plans in memory with no expiry. _do_apply reused the
cached plan from the previous apply, with its old create/update/unchanged.
A poster that another tool deleted or replaced after that plan was built
stayed "unchanged", so it was never written again. Nothing re-planned
either, so new items and the lock re-check never ran.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from finmeta.api import run_service
from finmeta.engine.jobs import init_db
from finmeta.engine.plan import FileWrite, ItemPlan, WritePlan


class _Closable:
    def close(self):
        pass


class _FakeContext:
    def __init__(self, config_dir: Path, plan: WritePlan):
        self.config_dir = config_dir
        self.db_path = config_dir / "jobs.db"
        self._plan = plan
        self.invalidated = 0

    def get_plan(self, **_kw):
        return self._plan

    def leave_foreign_files(self, plan):  # 3.0: no other server here
        return plan

    def invalidate_plans(self):
        self.invalidated += 1

    def make_jellyfin(self, cfg=None):
        return _Closable()

    def make_tmdb(self, cfg=None):
        return _Closable()

    def redact(self, text: str) -> str:
        return text


def test_apply_restamps_status_and_drops_cached_plans(tmp_path: Path, monkeypatch):
    poster = tmp_path / "media" / "Show" / "poster.jpg"
    poster.parent.mkdir(parents=True)
    ours = b"finmeta overlay"
    fw = FileWrite(target_path=str(poster), kind="poster", source_ref="x",
                   content_sha256=hashlib.sha256(ours).hexdigest(),
                   status="unchanged")  # stamped when the file was still ours
    plan = WritePlan(items=[ItemPlan(item_id="1", item_name="Show",
                                     media_type="tvshow", files=[fw])])
    poster.write_bytes(b"someone else's poster")  # replaced after the plan was built

    seen = []
    monkeypatch.setattr(run_service, "apply_plan",
                        lambda p, *a, **k: seen.append(p.items[0].files[0].status))
    ctx = _FakeContext(tmp_path, plan)
    init_db(ctx.db_path)
    run_service._do_apply(ctx, "run-1792700000-aaaaaa", None, "Tv", None)
    assert seen == ["update"]
    assert ctx.invalidated == 1

    poster.unlink()
    run_service._do_apply(ctx, "run-1792700001-bbbbbb", None, "Tv", None)
    assert seen == ["update", "create"]


def test_apply_logs_provider_warnings(tmp_path: Path, monkeypatch):
    """Apply runs (the nightly schedule) must show provider warnings in their
    run log like plan runs do -- e.g. the MDBList daily-limit breaker."""
    import sqlite3

    from finmeta.engine.plan import ProviderWarning
    plan = WritePlan(items=[], provider_warnings=[ProviderWarning(
        provider="mdblist", count=7, error="API limit reached (HTTP 429)")])
    monkeypatch.setattr(run_service, "apply_plan", lambda *a, **k: None)
    ctx = _FakeContext(tmp_path, plan)
    init_db(ctx.db_path)
    run_service._do_apply(ctx, "run-1792700002-cccccc", None, "Tv", None)
    msgs = [m for (m,) in sqlite3.connect(ctx.db_path).execute(
        "select message from job_log where run_id=? and level='warn'",
        ("run-1792700002-cccccc",))]
    assert any("provider warning: mdblist" in m and "(7 item(s) affected)" in m for m in msgs)
