"""Undo of a run from the Activity Center: POST /api/activity/{run_id}/undo."""
from __future__ import annotations

import time
from unittest.mock import MagicMock

from finmeta.engine.jobs import finish_run, get_job_log, get_run, init_db, start_run
from finmeta.engine.runs import (
    Manifest, RunFile, _sha256_file, backup, load_manifest, record, undo,
)

from test_activity_api import _client, ctx_factory  # noqa: F401 -- fixture


def _applied(ctx, tmp_path, run_id="run-1700000000-aaaaaa"):
    """An apply that overwrote poster.jpg and created logo.png."""
    media = tmp_path / "media"
    media.mkdir(exist_ok=True)
    poster, logo = media / "poster.jpg", media / "logo.png"
    poster.write_bytes(b"original")
    rel = backup(run_id, poster, config_dir=ctx.config_dir)
    poster.write_bytes(b"new poster")
    logo.write_bytes(b"new logo")
    record(Manifest(run_id=run_id, files=[
        RunFile(path=str(poster), status="overwrite", backup_relpath=rel,
                content_sha256=_sha256_file(poster)),
        RunFile(path=str(logo), status="create", content_sha256=_sha256_file(logo)),
    ]), config_dir=ctx.config_dir)
    init_db(ctx.db_path)
    start_run(ctx.db_path, run_id, "", action="apply", scope="all")
    finish_run(ctx.db_path, run_id, "ok", files_written=2)
    return run_id, poster, logo


def _wait(ctx, run_id):
    for _ in range(200):
        row = get_run(ctx.db_path, run_id)
        if ctx.active_run is None and row and row["status"] != "running":
            return row
        time.sleep(0.02)
    raise AssertionError("undo run never finished")


def _messages(ctx, run_id, level):
    return [e["message"] for e in get_job_log(ctx.db_path, run_id) if e["level"] == level]


def test_undo_restores_the_files_as_a_logged_run(ctx_factory, tmp_path):
    ctx = ctx_factory(dry_run=False)
    target, poster, logo = _applied(ctx, tmp_path)
    with _client(ctx) as client:
        before = client.get("/api/activity").json()["runs"][0]
        r = client.post(f"/api/activity/{target}/undo")
        assert r.status_code == 200, r.text
        job = r.json()["job_id"]
        row = _wait(ctx, job)
        runs = {x["run_id"]: x for x in client.get("/api/activity").json()["runs"]}
        assert client.post(f"/api/activity/{job}/retry").status_code == 422

    assert poster.read_bytes() == b"original"
    assert not logo.exists()
    assert (row["action"], row["scope"], row["status"]) == ("undo", f"run:{target}", "ok")
    assert row["files_written"] == 2
    assert before["undoable"] is True
    assert (runs[job]["undoable"], runs[job]["retryable"]) == (False, False)


def test_undo_reports_what_it_could_not_put_back(ctx_factory, tmp_path):
    ctx = ctx_factory(dry_run=False)
    target, poster, logo = _applied(ctx, tmp_path)
    logo.write_bytes(b"changed by someone else")
    for bk in (ctx.config_dir / "backups" / target).rglob("poster.jpg"):
        bk.unlink()                      # as after backup retention cleanup
    with _client(ctx) as client:
        job = client.post(f"/api/activity/{target}/undo").json()["job_id"]
        _wait(ctx, job)

    assert logo.read_bytes() == b"changed by someone else"
    assert poster.read_bytes() == b"new poster"
    warnings = " | ".join(_messages(ctx, job, "warn"))
    assert str(logo) in warnings and str(poster) in warnings


def test_undo_is_refused_under_dry_run(ctx_factory, tmp_path):
    ctx = ctx_factory(dry_run=True)
    target, poster, logo = _applied(ctx, tmp_path)
    with _client(ctx) as client:
        r = client.post(f"/api/activity/{target}/undo")
    assert r.status_code == 409 and "dry_run" in r.json()["detail"]
    assert poster.read_bytes() == b"new poster" and logo.exists()


def test_undo_refuses_unknown_busy_and_unrecorded_runs(ctx_factory, tmp_path):
    ctx = ctx_factory(dry_run=False)
    target, poster, _ = _applied(ctx, tmp_path)
    init_db(ctx.db_path)
    start_run(ctx.db_path, "no-record", "", action="apply", scope="all")
    finish_run(ctx.db_path, "no-record", "ok", files_written=1)
    with _client(ctx) as client:
        assert client.post("/api/activity/nope/undo").status_code == 404
        # No manifest: never guess from backups alone.
        assert client.post("/api/activity/no-record/undo").status_code == 409
        assert ctx.claim_run("busy")
        assert client.post(f"/api/activity/{target}/undo").status_code == 409
    assert poster.read_bytes() == b"new poster"


def test_undo_makes_the_media_server_read_the_files_again(ctx_factory, tmp_path, monkeypatch):
    ctx = ctx_factory(dry_run=False)
    target, poster, logo = _applied(ctx, tmp_path)
    nfo = poster.parent / "movie.nfo"
    nfo.write_bytes(b"<movie/>")
    m = load_manifest(target, config_dir=ctx.config_dir)
    for f in m.files:
        f.item_id = "mov1"
    m.files.append(RunFile(path=str(nfo), status="create", kind="metadata", item_id="mov2",
                           content_sha256=_sha256_file(nfo)))
    record(m, config_dir=ctx.config_dir)
    jf = MagicMock()
    monkeypatch.setattr(ctx, "make_jellyfin", lambda *a, **k: jf)
    with _client(ctx) as client:
        job = client.post(f"/api/activity/{target}/undo").json()["job_id"]
        assert _wait(ctx, job)["status"] == "ok"

    assert [c.args[0] for c in jf.refresh_item.call_args_list] == ["mov1", "mov2"]
    # Finmeta's own <lockdata> locked the movie: a locked item never re-reads.
    jf.unlock_item.assert_called_once_with("mov2")


def test_undo_survives_a_media_server_that_is_down(ctx_factory, tmp_path, monkeypatch):
    ctx = ctx_factory(dry_run=False)
    target, poster, _ = _applied(ctx, tmp_path)
    m = load_manifest(target, config_dir=ctx.config_dir)
    m.files[0].item_id = "mov1"
    record(m, config_dir=ctx.config_dir)
    jf = MagicMock()
    jf.refresh_item.side_effect = RuntimeError("connection refused")
    monkeypatch.setattr(ctx, "make_jellyfin", lambda *a, **k: jf)
    with _client(ctx) as client:
        job = client.post(f"/api/activity/{target}/undo").json()["job_id"]
        assert _wait(ctx, job)["status"] == "ok"
    assert poster.read_bytes() == b"original"
    assert "connection refused" in " ".join(_messages(ctx, job, "warn"))


def test_one_unwritable_file_does_not_stop_the_rest(ctx_factory, tmp_path, monkeypatch):
    ctx = ctx_factory(dry_run=False)
    target, poster, logo = _applied(ctx, tmp_path)

    def _replace(src, dst):
        raise PermissionError(13, "Permission denied", str(dst))
    monkeypatch.setattr("finmeta.engine.runs.os.replace", _replace)
    result = undo(target, config_dir=ctx.config_dir)

    assert poster.read_bytes() == b"new poster"      # never half-written
    assert result.failed and str(poster) in result.failed[0]
    assert not logo.exists()
    assert [p.name for p in poster.parent.iterdir()] == ["poster.jpg"]   # no temp file left


def test_the_run_list_never_reads_the_write_history(ctx_factory, tmp_path, monkeypatch):
    """The page polls every few seconds while history.jsonl only grows."""
    ctx = ctx_factory(dry_run=False)
    init_db(ctx.db_path)
    start_run(ctx.db_path, "run-1-a", "", action="apply", scope="all")
    finish_run(ctx.db_path, "run-1-a", "error")

    def _boom(*a, **k):
        raise AssertionError("read history.jsonl")
    monkeypatch.setattr("finmeta.engine.runs._manifest_from_history", _boom)
    with _client(ctx) as client:
        assert client.get("/api/activity").json()["runs"][0]["undoable"] is False
