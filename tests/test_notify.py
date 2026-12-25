"""2.4: notification center (ntfy, Discord, Gotify, e-mail)."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import httpx
import pytest
import respx

from finmeta.config.models import NotificationsConfig
from finmeta.engine import jobs, notify, scan_store
from finmeta.engine.notify import Message
from tests.test_api import _new_context


def _ncfg(**kw):
    return NotificationsConfig.model_validate(kw)


def _cfg(**events):
    return SimpleNamespace(notifications=_ncfg(events=events))


MSG = Message("Finmeta: test", "hello", urgent=True)


# --- channels ---------------------------------------------------------------

@respx.mock
def test_ntfy_posts_json_to_server_root_with_token():
    route = respx.post("https://ntfy.example/").mock(return_value=httpx.Response(200))
    with httpx.Client() as c:
        notify.send(_ncfg(ntfy={"enabled": True, "url": "https://ntfy.example/finmeta"}),
                    "ntfy", "tk_abc", MSG, c)
    req = route.calls.last.request
    assert json.loads(req.content) == {"topic": "finmeta", "title": "Finmeta: test",
                                       "message": "hello", "priority": 4, "tags": ["warning"]}
    assert req.headers["Authorization"] == "Bearer tk_abc"


@respx.mock
def test_discord_posts_content():
    url = "https://discord.com/api/webhooks/1/x"
    route = respx.post(url).mock(return_value=httpx.Response(204))
    with httpx.Client() as c:
        notify.send(_ncfg(), "discord", url, MSG, c)
    assert json.loads(route.calls.last.request.content) == {"content": "**Finmeta: test**\nhello",
                                                              "allowed_mentions": {"parse": []}}


@respx.mock
def test_gotify_posts_message_with_key():
    route = respx.post("http://gotify:80/message").mock(return_value=httpx.Response(200))
    with httpx.Client() as c:
        notify.send(_ncfg(gotify={"enabled": True, "url": "http://gotify:80/"}),
                    "gotify", "AppTok", MSG, c)
    req = route.calls.last.request
    assert req.headers["X-Gotify-Key"] == "AppTok"
    assert json.loads(req.content)["priority"] == 8


@respx.mock
def test_http_error_raises():
    respx.post("http://gotify/message").mock(return_value=httpx.Response(401))
    with httpx.Client() as c, pytest.raises(RuntimeError, match="HTTP 401"):
        notify.send(_ncfg(gotify={"url": "http://gotify"}), "gotify", "t", MSG, c)


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://x/y", "gopher://x", "", "http://"])
def test_non_http_urls_are_refused(url):
    with httpx.Client() as c, pytest.raises(ValueError):
        notify.send(_ncfg(ntfy={"url": url}), "ntfy", None, MSG, c)
    with httpx.Client() as c, pytest.raises(ValueError):
        notify.send(_ncfg(), "discord", url or None, MSG, c)


class FakeSMTP:
    sent: list = []

    def __init__(self, host, port, timeout=None, context=None):
        self.calls = [("connect", host, port, timeout)]
        FakeSMTP.last = self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        self.calls.append(("starttls",))

    def login(self, user, pw):
        self.calls.append(("login", user, pw))

    def send_message(self, m):
        self.calls.append(("send", m["Subject"], m["To"], m.get_content().strip()))


def test_email_starttls_login_and_send(monkeypatch):
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    notify.send(_ncfg(email={"host": "smtp.x", "port": 587, "username": "u",
                             "from_addr": "f@x", "to": ["a@x", "b@x"]}),
                "email", "pw", MSG)
    assert FakeSMTP.last.calls == [("connect", "smtp.x", 587, notify.TIMEOUT_S), ("starttls",),
                                   ("login", "u", "pw"),
                                   ("send", "Finmeta: test", "a@x, b@x", "hello")]


def test_email_ssl_no_login(monkeypatch):
    monkeypatch.setattr(notify.smtplib, "SMTP_SSL", FakeSMTP)
    notify.send(_ncfg(email={"host": "smtp.x", "port": 465, "security": "ssl",
                             "from_addr": "f@x", "to": ["a@x"]}), "email", None, MSG)
    assert [c[0] for c in FakeSMTP.last.calls] == ["connect", "send"]


def test_email_incomplete_is_refused():
    with pytest.raises(ValueError, match="recipient"):
        notify.send(_ncfg(email={"host": "smtp.x", "from_addr": "f@x"}), "email", None, MSG)


@respx.mock
def test_send_all_only_enabled_and_never_raises():
    respx.post("https://ntfy.example/").mock(return_value=httpx.Response(500))
    ncfg = _ncfg(ntfy={"enabled": True, "url": "https://ntfy.example/t"},
                 discord={"enabled": False}, gotify={"enabled": True, "url": "http://g"})
    with httpx.Client() as c:
        out = notify.send_all(ncfg, lambda name: None, MSG, c)
    assert out == {"ntfy": "HTTP 500", "gotify": "no Gotify app token saved under Secrets"}


# --- which runs are worth a message -----------------------------------------

def _run(db, run_id, action, status, scope="lib:Movies", written=0, errors=()):
    jobs.init_db(db)
    jobs.start_run(db, run_id, "", action=action, scope=scope)
    for e in errors:
        jobs.log(db, run_id, "error", e)
    jobs.finish_run(db, run_id, status, files_written=written)


def test_failed_run_message(tmp_path):
    db = tmp_path / "jobs.db"
    _run(db, "r1", "apply", "error", errors=["first", "disk full"])
    m = notify.message_for_run(_cfg(), db, "r1")
    assert m.urgent and m.title == "Finmeta: apply failed"
    assert "library Movies" in m.body and "Last error: disk full" in m.body
    assert notify.message_for_run(_cfg(run_failed=False), db, "r1") is None


def test_a_run_that_only_partly_worked_is_told(tmp_path):
    db = tmp_path / "jobs.db"
    _run(db, "r1", "apply", "partial", written=3, errors=["write failed"])
    m = notify.message_for_run(_cfg(), db, "r1")
    assert m.title == "Finmeta: apply finished with errors"
    assert "wrote 3 file(s)" in m.body and "write failed" in m.body
    assert notify.message_for_run(_cfg(run_failed=False), db, "r1") is None


def test_apply_changes_vs_no_changes_vs_refused(tmp_path):
    db = tmp_path / "jobs.db"
    _run(db, "w", "apply", "ok", written=12)
    _run(db, "z", "apply", "ok", written=0)
    _run(db, "x", "apply", "refused")
    assert notify.message_for_run(_cfg(), db, "w").title == "Finmeta: apply wrote 12 file(s)"
    assert notify.message_for_run(_cfg(), db, "z") is None
    assert notify.message_for_run(_cfg(), db, "x") is None
    assert notify.message_for_run(_cfg(apply_changes=False), db, "w") is None


def test_webhook_apply_is_a_new_title(tmp_path):
    db = tmp_path / "jobs.db"
    _run(db, "h", "apply", "ok", scope="item:abc", written=3)
    m = notify.message_for_run(_cfg(), db, "h", webhook=True, item_name="Example Show")
    assert m.title == "Finmeta: new title processed"
    assert m.body == "Example Show: 3 file(s) written."
    assert notify.message_for_run(_cfg(webhook_items=False), db, "h", webhook=True) is None


def _finding(item, code, severity):
    from finmeta.engine.scan_store import Finding
    return Finding(library="Movies", item_id=item, item_name="", media_type="movie",
                   check_code=code, severity=severity)


def test_scan_counts_only_new_findings(tmp_path):
    db = tmp_path / "jobs.db"
    for sid, found in (("s1", [("a", "x.one", "error")]),
                       ("s2", [("a", "x.one", "error"), ("b", "x.two", "warning"),
                               ("c", "x.two", "warning"), ("d", "x.three", "info")])):
        jobs.init_db(db)
        jobs.start_run(db, sid, "", action="scan", scope="lib:Movies")
        scan_store.start_scan(db, sid, library="Movies")
        scan_store.add_findings(db, sid, [_finding(*f) for f in found])
        scan_store.finish_scan(db, sid, "ok")
        jobs.finish_run(db, sid, "ok")
    scan_store.ignore_findings(db, "s2", [r["id"] for r in scan_store.list_findings(db, "s2")[0]
                                          if r["item_id"] == "d"])
    assert scan_store.new_finding_counts(db, "s2") == {"warning": 2}
    m = notify.message_for_run(_cfg(), db, "s2")
    assert m.title == "Finmeta: scan found 2 new issue(s)" and "2 warning" in m.body
    assert scan_store.new_finding_counts(db, "s1") == {"error": 1}  # first scan: all new


# --- wiring: finish_run -> listener -> channels -------------------------------

def test_listener_failure_never_fails_finish_run(tmp_path):
    db = tmp_path / "jobs.db"
    jobs.set_finish_listener(db, lambda *a: 1 / 0)
    try:
        _run(db, "r", "apply", "ok")
        assert jobs.get_run(db, "r")["status"] == "ok"
    finally:
        jobs.set_finish_listener(db, None)


def test_context_sends_on_finished_run(tmp_config, monkeypatch):
    ctx = _new_context(tmp_config)
    sent = []
    monkeypatch.setattr(ctx, "send_notification", lambda cfg, msg, channels=None: sent.append(msg))
    monkeypatch.setattr(notify, "enabled_channels", lambda ncfg: ["ntfy"])
    ctx.webhook_runs.add("r9")
    _run(ctx.db_path, "r9", "apply", "ok", scope="lib:Movies", written=2)
    for _ in range(100):
        if sent:
            break
        time.sleep(0.02)
    assert [m.title for m in sent] == ["Finmeta: new title processed"]
    assert "r9" not in ctx.webhook_runs


def test_no_channel_enabled_sends_nothing(tmp_config, monkeypatch):
    ctx = _new_context(tmp_config)
    monkeypatch.setattr(ctx, "_notify_run", lambda *a: pytest.fail("must not run"))
    _run(ctx.db_path, "q", "apply", "error")


@respx.mock
def test_test_route_and_status(tmp_config, monkeypatch):
    from fastapi.testclient import TestClient
    from finmeta.api.app import create_app
    ctx = _new_context(tmp_config)
    ctx.secrets.set("gotify_token", "SECRET-GOTIFY-TOKEN")
    cfg_file = tmp_config / "config.yml"
    cfg_file.write_text(cfg_file.read_text()
                        + "notifications:\n  gotify:\n    url: http://gotify.lan\n")
    ctx.reload()
    route = respx.post("http://gotify.lan/message").mock(return_value=httpx.Response(200))
    with TestClient(create_app(ctx)) as c:
        r = c.post("/api/notifications/test", json={"channel": "gotify"})
        assert r.json() == {"ok": True, "error": None}
        assert route.calls.last.request.headers["X-Gotify-Key"] == "SECRET-GOTIFY-TOKEN"
        assert c.get("/api/notifications/status").json()["channels"]["gotify"]["ok"] is True
        assert c.post("/api/notifications/test", json={"channel": "pigeon"}).status_code == 404
        r = c.post("/api/notifications/test", json={"channel": "discord"})
        assert r.json()["ok"] is False and "Discord webhook URL" in r.json()["error"]
