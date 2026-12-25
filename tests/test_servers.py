"""3.0: several media servers at once. Each has its own folder, database and address."""
from __future__ import annotations

import json
import threading
import time

import pytest
import yaml
from fastapi.testclient import TestClient

from finmeta.api import create_app
from finmeta.engine import alerts
from finmeta.engine.jobs import finish_run, init_db, start_run
from finmeta.engine.plan import FileWrite, ItemPlan, WritePlan
from test_activity_api import ctx_factory  # noqa: F401 -- fixture

NEW = {"name": "Living room", "type": "emby", "url": "http://emby:8096", "api_key": "emby-secret-key"}


@pytest.fixture
def main(ctx_factory, monkeypatch):  # noqa: F811
    for env in ("TMDB_KEY", "FANART_KEY", "OMDB_KEY", "MDBLIST_KEY"):  # never a real key from the environment
        monkeypatch.delenv(env, raising=False)
    return ctx_factory(dry_run=False)


@pytest.fixture
def client(main):
    with TestClient(create_app(main), base_url="http://finmeta") as c:
        yield c


def _add(client, **kw):
    r = client.post("/api/servers", json={**NEW, **kw})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _run(ctx, run_id):
    init_db(ctx.db_path)
    start_run(ctx.db_path, run_id, "", action="plan", scope="all")
    finish_run(ctx.db_path, run_id, "ok")


def _wrote(ctx, run_id, *paths):
    d = ctx.config_dir / "runs" / run_id
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps(
        {"run_id": run_id, "files": [{"path": p, "status": "create"} for p in paths]}))


def _plan(*paths):
    return WritePlan(items=[ItemPlan(item_id="1", item_name="x", media_type="movie", tmdb_id=1, matched_by="provider_id",
                                     files=[FileWrite(target_path=p, kind="poster", source_ref="s", content_sha256="0")
                                            for p in paths])])


def test_one_server_is_the_normal_case(client):
    rows = client.get("/api/servers").json()
    assert rows["current"] == "main"
    assert [(s["id"], s["path"], s["type"], s["name"]) for s in rows["servers"]] == [("main", "/", "jellyfin", "Jellyfin")]


def test_a_new_server_gets_its_own_folder_settings_and_key(client, main):
    before = main._config_path.read_text()
    main.secrets.set("tmdb_key", "tmdb-secret")
    main.secrets.set("ntfy_token", "tk_other")
    sid = _add(client)
    assert sid == "living-room"
    folder = main.config_dir / "servers" / sid
    doc = yaml.safe_load((folder / "config.yml").read_text())
    assert doc["dry_run"] is True and doc["server"]["type"] == "emby"
    assert "emby-secret-key" not in (folder / "config.yml").read_text()
    assert not doc.get("libraries") and not doc.get("path_mappings")
    assert main._config_path.read_text() == before
    ctx = client.app.state.servers.get(sid)
    assert ctx.resolve_secret("emby_api_key") == "emby-secret-key"
    assert ctx.resolve_secret("tmdb_key") == "tmdb-secret"
    assert ctx.secrets.get("ntfy_token") is None
    assert (folder / "secrets.yml").stat().st_mode & 0o077 == 0


def test_a_second_jellyfin_does_not_get_the_first_ones_key_from_the_environment(client):
    # JELLYFIN_API_KEY is set by the fixture and wins over Settings for the main server.
    sid = _add(client, type="jellyfin", api_key="second-key")
    assert client.app.state.servers.get(sid).resolve_secret("jellyfin_api_key") == "second-key"


def test_an_address_decides_the_server(client, main):
    sid = _add(client)
    _run(main, "run-1-main")
    _run(client.app.state.servers.get(sid), "run-2-emby")
    ids = lambda base: [r["run_id"] for r in client.get(f"{base}/api/activity").json()["runs"]]  # noqa: E731
    assert ids("") == ["run-1-main"] and ids(f"/s/{sid}") == ["run-2-emby"]
    assert client.get(f"/s/{sid}/api/servers").json()["current"] == sid
    assert client.get(f"/s/{sid}/api/libraries").json()["dry_run"] is True
    assert client.get("/api/libraries").json()["dry_run"] is False


@pytest.mark.parametrize("path", ["/s/nope/api/libraries", "/s/%2e%2e/api/libraries", "/s//api/libraries",
                                  "/s/living-room/s/living-room/api/libraries"])
def test_an_unknown_server_is_not_the_main_one(client, path):
    _add(client)
    assert client.get(path).status_code == 404


def test_the_login_covers_every_server_and_none_is_open(client, monkeypatch):
    sid = _add(client)
    monkeypatch.delenv("FINMETA_AUTH")
    for path in ("/api/servers", f"/s/{sid}/api/servers", f"/s/{sid}/api/config", "/s/nope/api/config"):
        assert client.get(path).status_code in (401, 404), path
    assert client.get(f"/s/{sid}/api/config").status_code == 401
    assert client.post("/api/auth/setup", json={"password": "long enough"}).status_code == 200
    # A new server must not offer a second first-run setup.
    assert client.get(f"/s/{sid}/api/auth/status").json()["has_password"] is True
    assert client.post(f"/s/{sid}/api/auth/setup", json={"password": "other password"}).status_code != 200
    client.post("/api/auth/login", json={"username": "admin", "password": "long enough"})
    assert client.get("/api/config").status_code == 200
    assert client.get(f"/s/{sid}/api/config").status_code == 200


def test_the_webhook_address_belongs_to_the_server(client):
    sid = _add(client)
    url = client.post(f"/s/{sid}/api/webhooks/jellyfin/regenerate").json()["url"]
    assert url.startswith(f"http://finmeta/s/{sid}/api/webhooks/jellyfin/")
    token = url.rsplit("/", 1)[1]
    assert client.post(f"/api/webhooks/jellyfin/{token}", json={}).status_code == 404
    assert client.post(f"/s/{sid}/api/webhooks/jellyfin/{token}", json={}).status_code != 404


def test_both_can_run_at_the_same_time(client, main):
    ctx = client.app.state.servers.get(_add(client))
    assert main.claim_run("a") and ctx.claim_run("b")
    rows = {s["id"]: s["active"] for s in client.get("/api/servers").json()["servers"]}
    assert rows == {"main": True, "living-room": True}


def test_servers_are_there_after_a_restart_and_a_broken_one_does_not_stop_the_rest(client, main):
    _add(client)
    broken = _add(client, name="Broken")
    (main.config_dir / "servers" / broken / "config.yml").write_text("server: [")
    with TestClient(create_app(main)) as again:
        rows = {s["id"]: s for s in again.get("/api/servers").json()["servers"]}
        assert set(rows) == {"main", "living-room", "broken"}
        assert rows["broken"]["error"] and not rows["living-room"]["error"]
        assert again.get("/s/broken/api/libraries").status_code == 404


def test_the_schedules_of_every_server_run(client, main):
    ctx = client.app.state.servers.get(_add(client))
    assert ctx.scheduler is not None and ctx.scheduler is not main.scheduler


@pytest.mark.parametrize("bad", [{"name": " "}, {"url": "ftp://x"}, {"url": ""}, {"type": "plex"}, {"name": "x" * 41}])
def test_bad_input_leaves_nothing_behind(client, main, bad):
    assert client.post("/api/servers", json={**NEW, **bad}).status_code in (400, 422)
    root = main.config_dir / "servers"
    assert not root.exists() or not list(root.iterdir())


def test_names_that_clash_get_their_own_folder(client):
    assert _add(client) == "living-room"
    assert _add(client) == "living-room-2"
    assert _add(client, name="Main") != "main"
    assert _add(client, name="../../etc") == "etc"
    assert _add(client, name="東京") == "server"


def test_a_server_can_be_renamed(client):
    sid = _add(client)
    for s, name in ((sid, "Bedroom"), ("main", "Upstairs")):
        assert client.put(f"/api/servers/{s}", json={"name": name}).status_code == 200
    assert [s["name"] for s in client.get("/api/servers").json()["servers"]] == ["Upstairs", "Bedroom"]


def test_removing_a_server_keeps_its_folder(client, main):
    sid = _add(client)
    ctx = client.app.state.servers.get(sid)
    ctx.claim_run("busy")
    assert client.delete(f"/api/servers/{sid}").status_code == 409
    ctx.release_run("busy")
    r = client.delete(f"/api/servers/{sid}")
    assert r.status_code == 200
    assert (main.config_dir / r.json()["moved_to"] / "config.yml").is_file()
    assert client.get(f"/s/{sid}/api/libraries").status_code == 404
    assert _add(client) != sid  # open handles to the old folder's databases must not be reused
    assert client.delete("/api/servers/main").status_code == 400
    assert client.delete("/api/servers/nope").status_code == 404


def test_a_file_one_server_wrote_is_left_alone_by_the_others(client, main):
    ctx = client.app.state.servers.get(_add(client))
    _wrote(main, "run-1-a", "/m/a/poster.jpg")
    _wrote(ctx, "run-2-b", "/m/b/poster.jpg")
    for c, mine in ((main, "/m/b/poster.jpg"), (ctx, "/m/a/poster.jpg")):
        plan = c.leave_foreign_files(_plan("/m/a/poster.jpg", "/m/b/poster.jpg", "/m/c/poster.jpg"))
        assert mine not in [f.target_path for f in plan.items[0].files]
        assert len(plan.items[0].files) == 2
        assert [w.count for w in plan.provider_warnings] == [1]
        assert len(c.leave_foreign_files(plan).provider_warnings) == 1


def test_a_file_both_have_written_belongs_to_the_first_server(client, main):
    ctx = client.app.state.servers.get(_add(client))
    _wrote(main, "run-1-a", "/m/a/poster.jpg")
    _wrote(ctx, "run-2-b", "/m/a/poster.jpg")
    assert len(main.leave_foreign_files(_plan("/m/a/poster.jpg")).items[0].files) == 1
    assert len(ctx.leave_foreign_files(_plan("/m/a/poster.jpg")).items[0].files) == 0


def test_a_removed_server_owns_nothing(client, main):
    sid = _add(client)
    _wrote(client.app.state.servers.get(sid), "run-2-b", "/m/a/poster.jpg")
    client.delete(f"/api/servers/{sid}")
    assert len(main.leave_foreign_files(_plan("/m/a/poster.jpg")).items[0].files) == 1


def test_two_servers_never_write_at_the_same_time(client, main, monkeypatch):
    """The second apply must see what the first one wrote."""
    from finmeta.api import run_service
    main.secrets.set("tmdb_key", "fake")
    ctx = client.app.state.servers.get(_add(client))
    ctx.put_config(ctx.config_text().replace("dry_run: true", "dry_run: false"))
    seen, inside, most = {}, [], []

    def fake_apply(plan, run_id, cfg, jf, tmdb, *, config_dir, db_path, plan_path):
        inside.append(1)
        most.append(len(inside))
        time.sleep(0.2)
        files = [f.target_path for ip in plan.items for f in ip.files]
        seen[config_dir.name] = files
        if files:
            d = config_dir / "runs" / run_id
            d.mkdir(parents=True)
            (d / "manifest.json").write_text(json.dumps(
                {"files": [{"path": p, "status": "create"} for p in files]}))
        inside.pop()
        finish_run(db_path, run_id, "ok")

    monkeypatch.setattr(run_service, "apply_plan", fake_apply)
    for c in (main, ctx):
        monkeypatch.setattr(c, "_plan_builder", lambda *a, **k: _plan("/m/a/poster.jpg"))
    ts = [threading.Thread(target=run_service._do_apply, args=(c, f"run-9-{i}", c.config, None, None))
          for i, c in enumerate((main, ctx))]
    [t.start() for t in ts]
    [t.join(20) for t in ts]
    assert max(most) == 1
    assert sorted(map(len, seen.values())) == [0, 1]


def test_alerts_and_service_status_stay_with_their_server(client, main):
    from finmeta import providers
    ctx = client.app.state.servers.get(_add(client))
    jf = ctx.make_jellyfin()
    jf._unreachable(OSError("x"))
    jf.close()
    unread = lambda c: [a["kind"] for a in alerts.listing(c.db_path)["items"]]  # noqa: E731
    assert unread(ctx) == ["server_unreachable"] and unread(main) == []
    providers._status_cache.clear()
    calls = []
    real = providers._TESTS["jellyfin"]
    providers._TESTS["jellyfin"] = lambda c: calls.append(c) or {"ok": c is main}
    try:
        assert providers.cached_test(main, "jellyfin")["ok"] is True
        assert providers.cached_test(ctx, "jellyfin")["ok"] is False
        assert calls == [main, ctx]
    finally:
        providers._TESTS["jellyfin"] = real
        providers._status_cache.clear()


def test_a_backup_holds_one_server_only(client, main):
    _add(client)
    import io
    import zipfile
    r = client.get("/api/backup/export")
    assert r.status_code == 200
    assert not [n for n in zipfile.ZipFile(io.BytesIO(r.content)).namelist() if "servers" in n]
