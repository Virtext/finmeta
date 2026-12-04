import pytest

from finmeta.engine import alerts
from finmeta.engine.jobs import _conn


def _add(db, key="k1", kind="server_unreachable", **kw):
    return alerts.add(db, kind, key, "Title", **kw)


def test_repeated_unread_alert_is_merged(tmp_path):
    db = tmp_path / "j.db"
    for _ in range(3):
        _add(db, "server_unreachable:jellyfin")
    out = alerts.listing(db)
    assert len(out["items"]) == 1
    assert out["items"][0]["count"] == 3
    assert out["unread"] == 1


def test_read_alert_coming_back_is_new(tmp_path):
    db = tmp_path / "j.db"
    _add(db)
    alerts.mark_read(db)
    _add(db)
    out = alerts.listing(db)
    assert len(out["items"]) == 2
    assert out["unread"] == 1
    assert out["items"][0]["read"] is False


def test_mark_read_by_id(tmp_path):
    db = tmp_path / "j.db"
    id1 = _add(db, "a")
    _add(db, "b")
    assert alerts.mark_read(db, [id1]) == 1
    assert alerts.listing(db)["unread"] == 1


def test_old_read_alerts_are_pruned(tmp_path):
    db = tmp_path / "j.db"
    read_id = _add(db, "a")
    unread_id = _add(db, "b")
    old = "2000-01-01T00:00:00Z"
    with _conn(db) as conn:
        conn.execute("UPDATE alerts SET last_at = ? WHERE id IN (?, ?)", (old, read_id, unread_id))
    alerts.mark_read(db, [read_id])
    _add(db, "c")
    ids = {i["id"] for i in alerts.listing(db)["items"]}
    assert read_id not in ids
    assert unread_id in ids


def test_text_is_redacted(tmp_path):
    db = tmp_path / "j.db"
    _add(db, detail="api_key=SECRET1", redact=lambda s: s.replace("SECRET1", "***"))
    assert "SECRET1" not in alerts.listing(db)["items"][0]["detail"]


def test_unknown_kind_rejected(tmp_path):
    with pytest.raises(ValueError):
        alerts.add(tmp_path / "j.db", "nope", "k", "t")


# -- Task 2: hooks that record alerts ------------------------------------------------


@pytest.fixture
def sink(tmp_path):
    db = tmp_path / "j.db"
    alerts.set_sink(db)
    yield db
    alerts.set_sink(None)


def test_jellyfin_401_records_key_rejected(sink):
    import httpx
    import respx

    from finmeta.jellyfin_client.client import JellyfinClient, JellyfinError

    with respx.mock:
        respx.get("http://jf.test/System/Info/Public").mock(return_value=httpx.Response(401))
        with pytest.raises(JellyfinError):
            JellyfinClient("http://jf.test", token="t").system_info()
    items = alerts.listing(sink)["items"]
    assert [(i["kind"], i["title"], i["link"]) for i in items] == [
        ("key_rejected", "Media server rejected the API key", "#/settings")]
    with _conn(sink) as conn:
        assert conn.execute("SELECT key FROM alerts").fetchone()[0] == "key_rejected:jellyfin"


def test_silo_unreachable_records_once_per_unread(sink):
    import httpx
    import respx

    from finmeta.jellyfin_client.silo import SiloClient

    with respx.mock:
        respx.get("http://silo.test/api/v2/system/info").mock(side_effect=httpx.ConnectError("x"))
        c = SiloClient("http://silo.test", api_url="http://silo.test", token="t")
        for _ in range(2):
            with pytest.raises(httpx.ConnectError):
                c._v2_send("GET", "/system/info")
    items = alerts.listing(sink)["items"]
    assert len(items) == 1
    assert items[0]["count"] == 2
    assert items[0]["kind"] == "server_unreachable"
    assert items[0]["detail"] == "ConnectError"
    with _conn(sink) as conn:
        assert conn.execute("SELECT key FROM alerts").fetchone()[0] == "server_unreachable:silo"


def test_tmdb_401_records_key_rejected(sink):
    import httpx
    import respx

    from finmeta.sources.tmdb import TmdbClient, TmdbError

    with respx.mock:
        respx.get(url__startswith="https://api.themoviedb.org/3/").mock(
            return_value=httpx.Response(401))
        with pytest.raises(TmdbError):
            TmdbClient("k", min_interval=0).movie_details(1)
    items = alerts.listing(sink)["items"]
    assert [i["title"] for i in items] == ["TMDb rejected the API key"]
    assert items[0]["kind"] == "key_rejected"


def test_failed_run_records_run_failed(tmp_path, monkeypatch, sink):
    from finmeta.api.state import AppContext
    from finmeta.engine import jobs

    monkeypatch.setenv("FINMETA_AUTH", "off")
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    cfg_file = cfg_dir / "config.yml"
    cfg_file.write_text("dry_run: true\nserver:\n  url: http://fake:8096\nlibraries: {}\n")
    ctx = AppContext(str(cfg_file), config_dir=str(cfg_dir),
                     db_path=str(cfg_dir / "jobs.db"),
                     overrides_path=str(cfg_dir / "overrides.db"))
    db = cfg_dir / "jobs.db"
    jobs.init_db(db)
    jobs.start_run(db, "r1", action="apply", scope="library:Movies")
    jobs.log(db, "r1", "error", "boom api_key=X")
    jobs.finish_run(db, "r1", "error")
    items = alerts.listing(db)["items"]
    assert [i["title"] for i in items] == ["Run failed"]
    assert items[0]["kind"] == "run_failed"
    assert items[0]["link"] == "#/activity"
    assert "boom" not in items[0]["detail"]
    assert "1 error" in items[0]["detail"]
    assert "apply" in items[0]["detail"]
    del ctx



def test_repeated_run_failures_merge_per_action_and_scope(tmp_path, monkeypatch, sink):
    from finmeta.api.state import AppContext
    from finmeta.engine import jobs

    monkeypatch.setenv("FINMETA_AUTH", "off")
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    cfg_file = cfg_dir / "config.yml"
    cfg_file.write_text("dry_run: true\nserver:\n  url: http://fake:8096\nlibraries: {}\n")
    ctx = AppContext(str(cfg_file), config_dir=str(cfg_dir),
                     db_path=str(cfg_dir / "jobs.db"),
                     overrides_path=str(cfg_dir / "overrides.db"))
    db = cfg_dir / "jobs.db"
    jobs.init_db(db)
    for rid, scope in (("r1", "library:Movies"), ("r2", "library:Movies"), ("r3", "library:Shows")):
        jobs.start_run(db, rid, action="apply", scope=scope)
        jobs.finish_run(db, rid, "error")
    items = alerts.listing(db)["items"]
    counts = sorted((i["detail"], i["count"]) for i in items)
    assert counts == [("apply · library:Movies", 2), ("apply · library:Shows", 1)]
    del ctx

def test_config_error_on_reload_records_alert(tmp_path, monkeypatch):
    from finmeta.api.state import AppContext

    monkeypatch.setenv("FINMETA_AUTH", "off")
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    cfg_file = cfg_dir / "config.yml"
    cfg_file.write_text("dry_run: true\nserver:\n  url: http://fake:8096\nlibraries: {}\n")
    try:
        ctx = AppContext(str(cfg_file), config_dir=str(cfg_dir),
                         db_path=str(cfg_dir / "jobs.db"),
                         overrides_path=str(cfg_dir / "overrides.db"))
        cfg_file.write_text("dry_run: [unterminated\n")
        ok, _ = ctx.reload()
        assert ok is False
        items = alerts.listing(cfg_dir / "jobs.db")["items"]
        assert [i["kind"] for i in items] == ["config_error"]
        assert items[0]["title"] == "Config could not be loaded"
    finally:
        alerts.set_sink(None)


def test_record_never_raises(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db gone")

    monkeypatch.setattr(alerts, "add", boom)
    alerts.set_sink(tmp_path / "x.db")
    try:
        assert alerts.record("config_error", "config_error", "T") is None
    finally:
        alerts.set_sink(None)


def test_no_sink_is_noop():
    alerts.set_sink(None)
    assert alerts.record("config_error", "config_error", "T") is None


def _route_client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from finmeta.api import AppContext, create_app

    monkeypatch.setenv("FINMETA_AUTH", "off")
    d = tmp_path / "config"
    d.mkdir()
    (d / "config.yml").write_text(
        "dry_run: true\nserver:\n  url: http://fake:8096\nlibraries: {}\n")
    ctx = AppContext(str(d / "config.yml"), config_dir=str(d),
                     db_path=str(d / "jobs.db"),
                     overrides_path=str(d / "overrides.db"))
    return TestClient(create_app(ctx)), d / "jobs.db"


def test_alerts_routes_list_and_mark_read(tmp_path, monkeypatch):
    c, db = _route_client(tmp_path, monkeypatch)
    with c:
        _add(db, "a")
        _add(db, "b")
        assert c.get("/api/alerts").json()["unread"] == 2
        assert c.post("/api/alerts/read", json={"ids": None}).json() == {"marked": 2}
        assert c.get("/api/alerts").json()["unread"] == 0
        assert c.post("/api/alerts/read", json={"ids": ["x"]}).status_code == 422


def test_whats_new_route(tmp_path, monkeypatch):
    import finmeta

    c, _ = _route_client(tmp_path, monkeypatch)
    with c:
        body = c.get("/api/whats-new").json()
    assert body["current"] == finmeta.__version__
    assert isinstance(body["versions"], list)


def test_whats_new_without_changelog(tmp_path, monkeypatch):
    from finmeta.engine import whats_new

    monkeypatch.setattr(whats_new, "changelog_path", lambda: None)
    c, _ = _route_client(tmp_path, monkeypatch)
    with c:
        r = c.get("/api/whats-new")
    assert r.status_code == 200
    assert r.json()["versions"] == []
