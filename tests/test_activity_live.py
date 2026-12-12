"""Activity page refreshes itself while a run is active (2026-12-12).

There is no JS test runner in ui/, so this checks the source the same way
tests/test_overlay_canvas_units.py does: the page polls the active run's job
(GET /api/jobs/{run_id}) on every tick, polls fast only while a run is
active, and slows down when idle. Plus the progress log format the header
parses.
"""
from __future__ import annotations

import re
from pathlib import Path

TSX = (Path(__file__).resolve().parents[1]
       / "ui/src/components/ActivityPage.tsx").read_text()


def test_polls_fast_only_while_a_run_is_active():
    fast = int(re.search(r"const POLL_MS = (\d+);", TSX).group(1))
    idle = int(re.search(r"const IDLE_POLL_MS = (\d+);", TSX).group(1))
    assert fast <= 5000 < idle
    assert "activeId ? POLL_MS : IDLE_POLL_MS" in TSX


def test_active_run_job_is_fetched_on_each_tick_and_feeds_open_log():
    load = TSX[TSX.index("const load = useCallback"):TSX.index("const openLog")]
    assert "d.active?.run_id" in load
    assert "getJob(runId)" in load
    # An open log of that run is replaced with the fresh job, not left stale.
    assert "runId in prev ? { ...prev, [runId]: job } : prev" in load
    # The run that just ended is fetched once more for its last lines.
    assert "lastActive.current !== id" in load


def test_progress_regex_matches_the_backend_log_format():
    from finmeta.api.run_service import _progress_logger
    logged = []
    import finmeta.api.run_service as rs
    orig = rs.log
    rs.log = lambda db, run_id, level, msg: logged.append(msg)
    try:
        _progress_logger(None, "r", "apply")(5, 12)
    finally:
        rs.log = orig
    assert logged == ["apply progress 5/12"]
    js_re = re.search(r"/progress \(\\d\+\\/\\d\+\)\$/", TSX)
    assert js_re, "latestProgress regex changed -- keep it in step with _progress_logger"
    assert re.search(r"progress (\d+/\d+)$", logged[0]).group(1) == "5/12"
