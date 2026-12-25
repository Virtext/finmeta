"""In-app alert storage (the bell). Four kinds only; text is redacted by the caller-supplied hook."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path

from finmeta.engine.jobs import _conn, _utcnow

KINDS = ("run_failed", "key_rejected", "server_unreachable", "config_error")
PRUNE_DAYS = 90

_log = logging.getLogger(__name__)
_sink: tuple[Path, Callable[[str], str] | None] | None = None


def set_sink(db_path: Path | None, redact: Callable[[str], str] | None = None) -> None:
    """Where :func:`record` writes; None turns recording off."""
    global _sink
    if db_path is None:
        _sink = None
        return
    _sink = (Path(db_path), redact)
    try:
        init(Path(db_path))
    except Exception:  # add/list init lazily; a bad db must not stop startup
        _log.warning("alerts init failed", exc_info=True)


def record(kind: str, key: str, title: str, detail: str = "", link: str | None = None,
           sink: tuple[Path, Callable[[str], str] | None] | None = None) -> None:
    """Best-effort add() to ``sink`` (default: the first server's); never raises, no-op without one."""
    sink = sink or _sink
    if sink is None:
        return None
    try:
        add(sink[0], kind, key, title, detail, link, sink[1])
    except Exception:  # noqa: BLE001 - an alert must never break its caller
        _log.debug("alert not recorded: %s", key, exc_info=True)
    return None


def init(db_path: Path) -> None:
    with _conn(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS alerts (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                kind     TEXT NOT NULL,
                key      TEXT NOT NULL,
                title    TEXT NOT NULL,
                detail   TEXT NOT NULL DEFAULT '',
                link     TEXT,
                first_at TEXT NOT NULL,
                last_at  TEXT NOT NULL,
                count    INTEGER NOT NULL DEFAULT 1,
                read     INTEGER NOT NULL DEFAULT 0
            )
            """
        )


def add(
    db_path: Path,
    kind: str,
    key: str,
    title: str,
    detail: str = "",
    link: str | None = None,
    redact: Callable[[str], str] | None = None,
) -> int:
    if kind not in KINDS:
        raise ValueError(f"unknown alert kind: {kind}")
    if redact is not None:
        title, detail = redact(title), redact(detail)
    now = _utcnow()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=PRUNE_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    init(db_path)
    with _conn(db_path) as conn:
        conn.execute("DELETE FROM alerts WHERE read = 1 AND last_at < ?", (cutoff,))
        row = conn.execute("SELECT id FROM alerts WHERE key = ? AND read = 0", (key,)).fetchone()
        if row:
            conn.execute(
                "UPDATE alerts SET count = count + 1, last_at = ?, title = ?, detail = ?, link = ? WHERE id = ?",
                (now, title, detail, link, row[0]),
            )
            return int(row[0])
        cur = conn.execute(
            "INSERT INTO alerts (kind, key, title, detail, link, first_at, last_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (kind, key, title, detail, link, now, now),
        )
        return int(cur.lastrowid)


def listing(db_path: Path, limit: int = 50) -> dict:
    init(db_path)
    with _conn(db_path) as conn:
        unread = conn.execute("SELECT COUNT(*) FROM alerts WHERE read = 0").fetchone()[0]
        rows = conn.execute(
            "SELECT id, kind, title, detail, link, first_at, last_at, count, read FROM alerts "
            "ORDER BY last_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    cols = ("id", "kind", "title", "detail", "link", "first_at", "last_at", "count", "read")
    items = [dict(zip(cols, r, strict=True)) for r in rows]
    for it in items:
        it["read"] = bool(it["read"])
    return {"unread": int(unread), "items": items}


def mark_read(db_path: Path, ids: Sequence[int] | None = None) -> int:
    init(db_path)
    with _conn(db_path) as conn:
        if ids is None:
            cur = conn.execute("UPDATE alerts SET read = 1 WHERE read = 0")
        else:
            ids = list(ids)
            if not ids:
                return 0
            marks = ",".join("?" * len(ids))
            cur = conn.execute(f"UPDATE alerts SET read = 1 WHERE read = 0 AND id IN ({marks})", ids)  # noqa: S608 - placeholders only
        return cur.rowcount
