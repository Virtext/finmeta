"""S12e final-review fixes (I1, I2, I4, I5, I6, M1)."""
from __future__ import annotations

import errno
import hashlib
import os
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

from finmeta.engine import alerts, executor, whats_new
from finmeta.engine.plan import FileWrite, ItemPlan, WritePlan
from finmeta.engine.runs import Manifest, backup, record


@pytest.mark.parametrize("mod", [
    "finmeta.sources.tmdb", "finmeta.jellyfin_client", "finmeta.media_server", "finmeta.engine.alerts",
])
def test_module_imports_in_fresh_interpreter(mod):
    r = subprocess.run([sys.executable, "-c", f"import {mod}"], capture_output=True, text=True)  # noqa: S603 - fixed args
    assert r.returncode == 0, r.stderr


def _count_fsync(monkeypatch):
    calls = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (calls.append(fd), real(fd))[1])
    return calls


def test_record_durable_flag_controls_fsync(tmp_path, monkeypatch):
    m = Manifest(run_id="r1")
    calls = _count_fsync(monkeypatch)
    record(m, config_dir=tmp_path, durable=False)
    assert calls == []
    record(m, config_dir=tmp_path)
    assert len(calls) == 1


def test_executor_manifest_fsync_only_on_final_record(tmp_path, monkeypatch):
    src = tmp_path / "a.jpg"
    src.write_bytes(b"DATA")
    cfg = MagicMock()
    cfg.dry_run = False
    seen = []
    real = executor.record
    monkeypatch.setattr(executor, "record", lambda m, **kw: (seen.append(kw.get("durable", True)), real(m, **kw))[1])
    # reuse the executor test helpers for a valid config
    from tests.test_executor import _make_config
    cfg = _make_config(dry_run=False, media_root=str(tmp_path / "media"))
    plan = WritePlan(items=[ItemPlan(
        item_id="m1", item_name="T", media_type="movie", tmdb_id=1, matched_by="provider_id",
        files=[FileWrite(target_path=str(tmp_path / "media" / "x.jpg"), kind="poster",
                         source_ref=str(src), content_sha256=hashlib.sha256(b"DATA").hexdigest())],
    )])
    cd = tmp_path / "config"
    cd.mkdir()
    executor.apply_plan(plan, "r1", cfg, MagicMock(), MagicMock(), config_dir=cd,
                        db_path=tmp_path / "jobs.db", poll_timeout=0.1)
    assert seen[0] is False and seen[-1] is True


def test_whats_new_subbullets_and_continuations():
    text = (
        "## [1.0.0] - 2026-01-01\n\n### New\n- **A** first\n  wrapped line\n  - sub one\n  - sub two\n- B\n"
    )
    out = parse_one(text)
    assert out == ["**A** first wrapped line", "↳ sub one", "↳ sub two", "B"]


def parse_one(text):
    return whats_new.parse(text)[0]["sections"]["New"]


def test_real_changelog_2_2_0_has_four_subitems():
    v = next(v for v in whats_new.parse(whats_new.changelog_path().read_text(encoding="utf-8"), limit=50)
             if v["version"] == "2.2.0")
    assert sum(1 for b in (x for bs in v["sections"].values() for x in bs) if b.startswith("↳ ")) == 4


def test_directory_fsync_failure_is_ignored(tmp_path, monkeypatch):
    f = tmp_path / "media" / "poster.jpg"
    f.parent.mkdir()
    f.write_bytes(b"x")
    real_open, real_fsync = os.open, os.fsync
    dirfds = set()

    def fake_open(p, flags, *a, **k):
        fd = real_open(p, flags, *a, **k)
        if os.path.isdir(p):
            dirfds.add(fd)
        return fd

    def fake_fsync(fd):
        if fd in dirfds:
            raise OSError(errno.EINVAL, "no")
        return real_fsync(fd)

    monkeypatch.setattr(os, "open", fake_open)
    monkeypatch.setattr(os, "fsync", fake_fsync)
    assert backup("r1", f, config_dir=tmp_path / "config") is not None


def test_set_sink_survives_failing_init(tmp_path, monkeypatch):
    def boom(_p):
        raise RuntimeError("locked")
    monkeypatch.setattr(alerts, "init", boom)
    alerts.set_sink(tmp_path / "j.db")
    assert alerts._sink is not None


def test_whats_new_route_non_utf8_changelog(tmp_path, monkeypatch):
    from tests.test_alerts import _route_client
    bad = tmp_path / "CHANGELOG.md"
    bad.write_bytes(b"\xff\xfe\x00bad")
    monkeypatch.setattr(whats_new, "changelog_path", lambda: bad)
    c, _ = _route_client(tmp_path, monkeypatch)
    with c:
        r = c.get("/api/whats-new")
    assert r.status_code == 200 and r.json()["versions"] == []
