"""Outbound notifications (2.4): ntfy, Discord, Gotify, e-mail.

One message per finished run, never one per item (``message_for_run``). Every
channel call has a timeout, http(s) only, no redirects (same SSRF posture as
``arr/base.py``). Callers run this off the run's thread and swallow errors: a
notification that fails must never fail the run that triggered it.
"""
from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

import httpx

from finmeta.engine import jobs, scan_store

CHANNELS = ("ntfy", "discord", "gotify", "email")
SECRET_FOR = {"ntfy": "ntfy_token", "discord": "discord_webhook_url",
              "gotify": "gotify_token", "email": "smtp_password"}
TIMEOUT_S = 10.0


@dataclass
class Message:
    title: str
    body: str
    urgent: bool = False


def _check_url(url: str, what: str) -> str:
    p = urlparse(url or "")
    if p.scheme not in ("http", "https") or not p.netloc:
        raise ValueError(f"{what} URL must be http:// or https:// with a host")
    return url


def _post(client: httpx.Client, url: str, **kw: Any) -> None:
    r = client.post(url, **kw)
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}")


def send_ntfy(ch: Any, token: Optional[str], msg: Message, client: httpx.Client) -> None:
    # JSON publishing (POST to the server root) so titles need no header encoding.
    p = urlparse(_check_url(ch.url, "ntfy"))
    base, _, topic = p.path.rstrip("/").rpartition("/")
    if not topic:
        raise ValueError("ntfy URL needs a topic, e.g. https://ntfy.sh/my-finmeta")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    _post(client, f"{p.scheme}://{p.netloc}{base}/", headers=headers, json={
        "topic": topic, "title": msg.title, "message": msg.body,
        "priority": 4 if msg.urgent else 3, "tags": ["warning" if msg.urgent else "clapper"]})


def send_discord(url: Optional[str], msg: Message, client: httpx.Client) -> None:
    if not url:
        raise ValueError("no Discord webhook URL saved under Secrets")
    _post(client, _check_url(url, "Discord webhook"),
          # No pings: titles/paths in the body could contain @everyone.
          json={"content": f"**{msg.title}**\n{msg.body}"[:2000], "allowed_mentions": {"parse": []}})


def send_gotify(ch: Any, token: Optional[str], msg: Message, client: httpx.Client) -> None:
    if not token:
        raise ValueError("no Gotify app token saved under Secrets")
    _post(client, _check_url(ch.url, "Gotify").rstrip("/") + "/message",
          headers={"X-Gotify-Key": token},
          json={"title": msg.title, "message": msg.body, "priority": 8 if msg.urgent else 5})


def send_email(ch: Any, password: Optional[str], msg: Message) -> None:
    if not (ch.host and ch.from_addr and ch.to):
        raise ValueError("e-mail needs an SMTP host, a sender and at least one recipient")
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = msg.title, ch.from_addr, ", ".join(ch.to)
    m.set_content(msg.body)
    tls = ssl.create_default_context()
    if ch.security == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(ch.host, ch.port, timeout=TIMEOUT_S, context=tls)
    else:
        server = smtplib.SMTP(ch.host, ch.port, timeout=TIMEOUT_S)
    with server as s:
        if ch.security == "starttls":
            s.starttls(context=tls)
        if ch.username:
            s.login(ch.username, password or "")
        s.send_message(m)


def send(ncfg: Any, channel: str, secret: Optional[str], msg: Message,
         client: Optional[httpx.Client] = None) -> None:
    """Send ``msg`` through one channel; raises on any failure."""
    if channel == "email":
        send_email(ncfg.email, secret, msg)
        return
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT_S, follow_redirects=False)
    try:
        if channel == "ntfy":
            send_ntfy(ncfg.ntfy, secret, msg, client)
        elif channel == "discord":
            send_discord(secret, msg, client)
        elif channel == "gotify":
            send_gotify(ncfg.gotify, secret, msg, client)
        else:
            raise ValueError(f"unknown channel {channel!r}")
    finally:
        if own:
            client.close()


def enabled_channels(ncfg: Any) -> list:
    return [c for c in CHANNELS if getattr(ncfg, c).enabled]


def send_all(ncfg: Any, get_secret: Callable[[str], Optional[str]], msg: Message,
             client: Optional[httpx.Client] = None) -> Dict[str, Optional[str]]:
    """Every enabled channel; ``{channel: error or None}``. Never raises."""
    out: Dict[str, Optional[str]] = {}
    for ch in enabled_channels(ncfg):
        try:
            send(ncfg, ch, get_secret(SECRET_FOR[ch]), msg, client)
            out[ch] = None
        except Exception as exc:  # noqa: BLE001 -- reported per channel, never raised
            out[ch] = str(exc) or type(exc).__name__
    return out


def _scope_text(scope: Optional[str], item_name: Optional[str]) -> str:
    if not scope or scope == "all":
        return "all libraries"
    if scope.startswith("lib:"):
        return f"library {scope[4:]}"
    return item_name or "one item"


def message_for_run(cfg: Any, db_path: Path, run_id: str, *, webhook: bool = False,
                    item_name: Optional[str] = None) -> Optional[Message]:
    """The one message a finished run is worth, or None (event off / nothing to say)."""
    ev = cfg.notifications.events
    run = jobs.get_run(db_path, run_id)
    if not run:
        return None
    action, status = run.get("action") or "run", run.get("status")
    where = _scope_text(run.get("scope"), item_name)
    if status == "error":
        if not ev.run_failed:
            return None
        errors = [e["message"] for e in jobs.get_job_log(db_path, run_id) if e["level"] == "error"]
        body = f"The {action} run for {where} failed."
        if errors:
            body += f"\nLast error: {errors[-1]}"
        return Message(f"Finmeta: {action} failed", body, urgent=True)
    written = int(run.get("files_written") or 0)
    if status == "partial":
        if not ev.run_failed:
            return None
        errors = [e["message"] for e in jobs.get_job_log(db_path, run_id) if e["level"] == "error"]
        return Message(f"Finmeta: {action} finished with errors",
                       f"The {action} run for {where} wrote {written} file(s), but not everything went well."
                       + (f"\n{len(errors)} error(s), the last one: {errors[-1]}" if errors else ""))
    if status != "ok":
        return None
    if action == "apply" and written:
        if webhook:
            if ev.webhook_items:
                return Message("Finmeta: new title processed",
                               f"{where}: {written} file(s) written.")
        elif ev.apply_changes:
            return Message(f"Finmeta: apply wrote {written} file(s)",
                           f"Apply for {where} finished: {written} file(s) written.")
        return None
    if action == "scan" and ev.scan_new_findings:
        counts = scan_store.new_finding_counts(db_path, run_id)
        total = sum(counts.values())
        if total:
            parts = ", ".join(f"{counts[s]} {s}" for s in ("error", "warning", "info") if counts.get(s))
            return Message(f"Finmeta: scan found {total} new issue(s)",
                           f"Health scan of {where}: {parts}. Open the Health page for details.")
    return None
