"""Manual candidate selection: SQLite store + plan application (SPEC §11).

A user can pick a specific artwork candidate for an item (or clear the
choice). Choices are persisted in ``overrides.db`` under the config dir and
applied on top of the computed WritePlan so the plan/preview reflects them.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from finmeta.engine import candidate_ref
from finmeta.engine.plan import FileWrite, ItemPlan, WritePlan
from finmeta.sqlite_conn import shared_connection

logger = logging.getLogger(__name__)

#: Every table this store owns, with its primary-key columns. The backup
#: bundle (SPEC_S11 §D1) walks this, so a new table cannot be silently left
#: out of a backup -- add it here and it is exported and restored.
_EXPORT_TABLES = {
    "overrides": ("item_id", "kind"),
    "reshuffle_counts": ("item_id", "kind"),
    "skip_kinds": ("item_id", "kind"),
    "artwork_locks": ("item_id", "kind"),
    "field_locks": ("item_id", "field"),
    "item_keys": ("item_id",),
    "id_fixes": ("item_id", "tmdb_id"),
}

#: Tables holding per-item state, moved to the stable key by ``register``:
#: (second key column, timestamp column deciding which of two merged rows
#: wins -- the newest, which the files on disk match; None keeps the stable row).
_ITEM_STATE_TABLES = {
    "overrides": ("kind", None),
    "reshuffle_counts": ("kind", None),
    "skip_kinds": ("kind", None),
    "artwork_locks": ("kind", "locked_at"),
    "field_locks": ("field", "locked_at"),
    "lock_mismatch": ("kind", "first_seen"),
}


def _move_to_key(conn: Any, item_id: str, key: str, *, raw_wins: bool) -> None:
    """Move ``item_id``'s state rows to ``key``. On a clash the newer row wins
    in timestamped tables; otherwise the raw row if ``raw_wins``, else the key's."""
    for table, (col, ts) in _ITEM_STATE_TABLES.items():
        # table/col/ts are hardcoded _ITEM_STATE_TABLES entries, never input.
        if ts or raw_wins:  # drop the key's row so the raw one moves
            newer = f" AND r.{ts} > k.{ts}" if ts else ""
            conn.execute(
                f"DELETE FROM {table} WHERE item_id=? AND {col} IN ("  # noqa: S608
                f"SELECT r.{col} FROM {table} r JOIN {table} k ON k.{col}=r.{col}"
                f" AND k.item_id=? WHERE r.item_id=?{newer})",
                (key, key, item_id))
        conn.execute(f"UPDATE OR IGNORE {table} SET item_id=? WHERE item_id=?",  # noqa: S608
                     (key, item_id))
        conn.execute(f"DELETE FROM {table} WHERE item_id=?", (item_id,))  # noqa: S608


def stable_key(media_type: str, tmdb_id: Any) -> str:
    return f"tmdb:{media_type}:{tmdb_id}"

_FILENAME_FOR_KIND = {
    "poster": "poster.jpg", "backdrop": "backdrop.jpg", "logo": "logo.png",
    "landscape": "landscape.jpg",
    "episode_thumb": "seasonNN-episodeNN.jpg", "theme_song": "theme.mp3",
}


def _content_sha256(source_ref: str, timeout: float = 30.0, *,
                    allowed_roots: Sequence = ()) -> str:
    """SHA-256 of a candidate ref (local file or remote URL).

    Routed through ``engine.candidate_ref`` (audit A1/B5): the override
    ``ref`` stored by ``PUT /api/items/{id}/candidates`` must never let an
    arbitrary host or local path (e.g. ``config/secrets.yml``) into a plan.
    A ref outside ``allowed_roots`` (or an unapproved remote host) raises
    ``RefNotAllowed``, which :func:`apply_overrides` treats as "do not touch
    this item's plan". A contained local ref that no longer exists hashes to
    empty (a stale candidate, not a policy violation).
    """
    if not source_ref.startswith(("http://", "https://")):
        p = candidate_ref.check_local(source_ref, allowed_roots)
        if not p.is_file():
            return hashlib.sha256(b"").hexdigest()
    return hashlib.sha256(
        candidate_ref.fetch(source_ref, timeout=timeout, allowed_roots=allowed_roots)
    ).hexdigest()


class OverrideStore:
    """SQLite store of per-item artwork state, keyed by (item key, kind).

    The item key is the stable ``tmdb:<media_type>:<id>`` once the plan
    builder has called :meth:`register` for a server item id, else the raw
    id. Media servers do not keep item ids (a server can hand the same movie a
    new id, and switching server changes all of them).
    Every method takes the server's item id and resolves it here.
    """

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _conn(self) -> sqlite3.Connection:
        """The shared WAL connection for ``self.db_path`` (audit C4). Used as
        ``with self._conn() as conn:`` -- sqlite3's context manager only
        commits or rolls back on exit, it never closes."""
        return shared_connection(self.db_path)

    def _init(self) -> None:
        with self._conn() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS overrides (
                    item_id TEXT NOT NULL,
                    kind    TEXT NOT NULL,
                    ref     TEXT NOT NULL,
                    source  TEXT,
                    PRIMARY KEY (item_id, kind)
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS reshuffle_counts (
                    item_id TEXT NOT NULL,
                    kind    TEXT NOT NULL,
                    count   INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (item_id, kind)
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS skip_kinds (
                    item_id TEXT NOT NULL,
                    kind    TEXT NOT NULL,
                    PRIMARY KEY (item_id, kind)
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS artwork_locks (
                    item_id   TEXT NOT NULL,
                    kind      TEXT NOT NULL,
                    ref       TEXT NOT NULL,
                    sha256    TEXT NOT NULL,
                    locked_at REAL NOT NULL,
                    PRIMARY KEY (item_id, kind)
                )"""
            )
            # 2.4 metadata field locks: the value Finmeta writes for this NFO field
            # instead of the source's (JSON). Finmeta-side only: never Jellyfin's
            # LockData/LockedFields (a whole-item lock breaks new episodes).
            conn.execute(
                """CREATE TABLE IF NOT EXISTS field_locks (
                    item_id   TEXT NOT NULL,
                    field     TEXT NOT NULL,
                    value     TEXT NOT NULL,
                    locked_at REAL NOT NULL,
                    PRIMARY KEY (item_id, field)
                )"""
            )
            # A locked image's download that did not match its lock: kept on
            # disk so the "seen again 10 minutes later" check survives restarts.
            conn.execute(
                """CREATE TABLE IF NOT EXISTS lock_mismatch (
                    item_id    TEXT NOT NULL,
                    kind       TEXT NOT NULL,
                    sha256     TEXT NOT NULL,
                    first_seen REAL NOT NULL,
                    PRIMARY KEY (item_id, kind)
                )"""
            )
            # 2.8: the right TMDb id for a title the server has wrong. Under the raw
            # server id: the stable key is made from the TMDb id this corrects.
            conn.execute(
                """CREATE TABLE IF NOT EXISTS id_fixes (
                    item_id   TEXT PRIMARY KEY,
                    server_id TEXT NOT NULL,
                    tmdb_id   TEXT NOT NULL
                )"""
            )
            # Server item id -> stable key (see the class docstring).
            conn.execute(
                """CREATE TABLE IF NOT EXISTS item_keys (
                    item_id TEXT PRIMARY KEY,
                    key     TEXT NOT NULL
                )"""
            )

    # -- stable item keys -------------------------------------------------------
    def key_for(self, item_id: str) -> str:
        """The key ``item_id``'s state is stored under (the id itself if unregistered)."""
        with self._conn() as conn:
            row = conn.execute("SELECT key FROM item_keys WHERE item_id=?", (item_id,)).fetchone()
        return row["key"] if row else item_id

    def register(self, item_id: str, media_type: str, tmdb_id: Any) -> str:
        """Point ``item_id`` at its title's stable key; returns the key.

        State still stored under the raw ``item_id`` (written before it was
        registered, i.e. after the server handed out this new id) moves to the
        key. Where the key already has a row, the newer one wins for
        timestamped tables (it matches the file on disk), the raw one otherwise.
        """
        if not item_id or tmdb_id is None:
            return item_id
        key = stable_key(media_type, tmdb_id)
        with self._conn() as conn:
            row = conn.execute("SELECT key FROM item_keys WHERE item_id=?", (item_id,)).fetchone()
            if row and row["key"] == key:
                return key
            conn.execute("INSERT OR REPLACE INTO item_keys (item_id, key) VALUES (?,?)",
                         (item_id, key))
            _move_to_key(conn, item_id, key, raw_wins=True)
        return key

    # -- corrected matches ------------------------------------------------------
    def id_fixes(self) -> Dict[str, Tuple[str, str]]:
        """``{item id: (the server's wrong TMDb id or "", the right one)}``."""
        with self._conn() as conn:
            return {r["item_id"]: (r["server_id"], r["tmdb_id"])
                    for r in conn.execute("SELECT * FROM id_fixes")}

    def set_id_fix(self, item_id: str, server_id: str, tmdb_id: Optional[str]) -> None:
        """Remember the right id for a title; ``None``, or the server's own id, forgets it."""
        with self._conn() as conn:
            conn.execute("DELETE FROM id_fixes WHERE item_id=?", (item_id,))
            if tmdb_id and tmdb_id != server_id:
                conn.execute("INSERT INTO id_fixes (item_id, server_id, tmdb_id) VALUES (?,?,?)",
                             (item_id, server_id, tmdb_id))

    def set(self, item_id: str, kind: str, ref: str, source: Optional[str] = None) -> None:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO overrides (item_id, kind, ref, source) VALUES (?,?,?,?)",
                (item_id, kind, ref, source),
            )

    def clear(self, item_id: str, kind: str) -> bool:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            cur = conn.execute(
                "DELETE FROM overrides WHERE item_id=? AND kind=?", (item_id, kind))
        return cur.rowcount > 0

    def get(self, item_id: str, kind: str) -> Optional[Dict[str, str]]:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            row = conn.execute(
                "SELECT ref, source FROM overrides WHERE item_id=? AND kind=?",
                (item_id, kind)).fetchone()
        return dict(row) if row else None

    def all_for(self, item_id: str) -> List[Dict[str, str]]:
        with self._conn() as conn:
            rows = conn.execute(  # reported under the caller's id, not the stored key
                "SELECT ? AS item_id, kind, ref, source FROM overrides WHERE item_id=?",
                (item_id, self.key_for(item_id))).fetchall()
        return [dict(r) for r in rows]

    def all_by_item(self, item_ids: List[str]) -> Dict[str, List[Dict[str, str]]]:
        out: Dict[str, List[Dict[str, str]]] = {}
        for iid in item_ids:
            rows = self.all_for(iid)
            if rows:
                out[iid] = rows
        return out

    # -- reshuffle counters -------------------------------------------------
    def increment_reshuffle(self, item_id: str, kind: str) -> int:
        """Bump the per-(item, kind) counter; returns the new value."""
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO reshuffle_counts (item_id, kind, count) VALUES (?,?,1)
                   ON CONFLICT(item_id, kind) DO UPDATE SET count = count + 1""",
                (item_id, kind))
            row = conn.execute(
                "SELECT count FROM reshuffle_counts WHERE item_id=? AND kind=?",
                (item_id, kind)).fetchone()
        return int(row["count"]) if row else 0

    def reshuffle_counts(self, item_id: str) -> Dict[str, int]:
        """All per-kind counters for an item ({} when none)."""
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT kind, count FROM reshuffle_counts WHERE item_id=?",
                (item_id,)).fetchall()
        return {r["kind"]: int(r["count"]) for r in rows}

    # -- per-row plan handlers: skip a kind entirely -----------------------
    def set_skip(self, item_id: str, kind: str) -> None:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO skip_kinds (item_id, kind) VALUES (?,?)",
                (item_id, kind))

    def clear_skip(self, item_id: str, kind: str) -> bool:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            cur = conn.execute(
                "DELETE FROM skip_kinds WHERE item_id=? AND kind=?", (item_id, kind))
        return cur.rowcount > 0

    def skipped_kinds(self, item_id: str) -> List[str]:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT kind FROM skip_kinds WHERE item_id=?", (item_id,)).fetchall()
        return [r["kind"] for r in rows]

    def skipped_by_item(self, item_ids: List[str]) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        for iid in item_ids:
            kinds = self.skipped_kinds(iid)
            if kinds:
                out[iid] = kinds
        return out

    # -- artwork locks: pin the candidate picked on an item+kind's ---------
    # first successful apply, so later runs never re-query sources for it.
    def set_lock(self, item_id: str, kind: str, ref: str, sha256: str) -> None:
        import time
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO artwork_locks
                   (item_id, kind, ref, sha256, locked_at) VALUES (?,?,?,?,?)""",
                (item_id, kind, ref, sha256, time.time()))

    def get_lock(self, item_id: str, kind: str) -> Optional[Dict[str, object]]:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            row = conn.execute(
                "SELECT ref, sha256, locked_at FROM artwork_locks WHERE item_id=? AND kind=?",
                (item_id, kind)).fetchone()
        return dict(row) if row else None

    def clear_lock(self, item_id: str, kind: str) -> bool:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            cur = conn.execute(
                "DELETE FROM artwork_locks WHERE item_id=? AND kind=?", (item_id, kind))
        return cur.rowcount > 0

    def clear_poster_locks(self, item_ids: Sequence[str], keep_shas: Sequence[str] = ()) -> int:
        """Drop the poster and season-poster locks of ``item_ids`` that point at a
        local file; returns how many. Kept: a lock on a source URL (always a clean
        base) and one whose base is in ``keep_shas`` (a stored clean copy), so the
        poster stays the same and nothing is downloaded or looked up again."""
        keep = set(keep_shas)
        n = 0
        keys = {self.key_for(i) for i in item_ids}
        with self._conn() as conn:
            for item_id in keys:
                rows = conn.execute(
                    "SELECT kind, sha256 FROM artwork_locks WHERE item_id=? AND "
                    "(kind='poster' OR kind LIKE 'season_poster%') "
                    "AND ref NOT LIKE 'http://%' AND ref NOT LIKE 'https://%'", (item_id,)).fetchall()
                for kind, sha in rows:
                    if sha not in keep:
                        n += conn.execute("DELETE FROM artwork_locks WHERE item_id=? AND kind=?",
                                          (item_id, kind)).rowcount
        return n

    def lock_shas(self) -> set:
        """SHA-256 of every artwork lock's clean base (stored bases to keep)."""
        with self._conn() as conn:
            return {r[0] for r in conn.execute("SELECT sha256 FROM artwork_locks")}

    # -- metadata field locks (2.4) -------------------------------------------
    def set_field_lock(self, item_id: str, field: str, value: Any) -> None:
        import json
        import time
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO field_locks (item_id, field, value, locked_at)"
                " VALUES (?,?,?,?)", (item_id, field, json.dumps(value), time.time()))

    def field_locks(self, item_id: str) -> Dict[str, Any]:
        """``{field: frozen value}`` for one item."""
        import json
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            rows = conn.execute("SELECT field, value FROM field_locks WHERE item_id=?",
                                (item_id,)).fetchall()
        return {r["field"]: json.loads(r["value"]) for r in rows}

    def clear_field_lock(self, item_id: str, field: str) -> bool:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM field_locks WHERE item_id=? AND field=?",
                               (item_id, field))
        return cur.rowcount > 0

    def get_mismatch(self, item_id: str, kind: str) -> Optional[Tuple[str, float]]:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            row = conn.execute(
                "SELECT sha256, first_seen FROM lock_mismatch WHERE item_id=? AND kind=?",
                (item_id, kind)).fetchone()
        return (row["sha256"], row["first_seen"]) if row else None

    def set_mismatch(self, item_id: str, kind: str, sha256: str, first_seen: float) -> None:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO lock_mismatch (item_id, kind, sha256, first_seen) "
                "VALUES (?,?,?,?)", (item_id, kind, sha256, first_seen))

    def clear_mismatch(self, item_id: str, kind: str) -> None:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            conn.execute("DELETE FROM lock_mismatch WHERE item_id=? AND kind=?", (item_id, kind))

    def locks_for_item(self, item_id: str) -> Dict[str, Dict[str, object]]:
        item_id = self.key_for(item_id)
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT kind, ref, sha256, locked_at FROM artwork_locks WHERE item_id=?",
                (item_id,)).fetchall()
        return {r["kind"]: {"ref": r["ref"], "sha256": r["sha256"], "locked_at": r["locked_at"]}
                for r in rows}


# -- plan application -------------------------------------------------------

    # -- backup / restore ---------------------------------------------------
    def export_all(self) -> Dict[str, List[Dict[str, Any]]]:
        """Every row of every table, as plain JSON-able dicts.

        These are the user's artwork decisions -- which candidate was
        picked, which image is locked, which kinds are skipped, how many times
        a poster was reshuffled. They live outside config.yml, so a
        config-only backup would quietly lose all of it.
        """
        out: Dict[str, List[Dict[str, Any]]] = {}
        with self._conn() as conn:
            for table in _EXPORT_TABLES:
                rows = conn.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608 -- table is a hardcoded _EXPORT_TABLES key, never user input
                out[table] = [dict(r) for r in rows]
        return out

    def import_all(self, data: Dict[str, List[Dict[str, Any]]],
                   mode: str = "merge") -> Dict[str, int]:
        """Restore exported rows. Returns ``{table: rows_written}``.

        ``merge`` (the default) upserts, so a lock made after the backup
        survives being restored over -- nothing is deleted. ``replace`` empties
        each table first, which is what you want when moving an install, not
        when undoing a mistake.

        Unknown tables, unknown columns and keyless rows are ignored rather
        than trusted: a bundle is a file the user may have hand-edited.
        """
        if mode not in ("merge", "replace"):
            raise ValueError(f"unknown mode {mode!r}")
        written: Dict[str, int] = {}
        with self._conn() as conn:
            for table, pk in _EXPORT_TABLES.items():
                rows = data.get(table) or []
                cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
                if mode == "replace":
                    conn.execute(f"DELETE FROM {table}")  # noqa: S608 -- table is a hardcoded _EXPORT_TABLES key, never user input
                count = 0
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    keep = {k: v for k, v in row.items() if k in cols}
                    if not all(keep.get(k) for k in pk):
                        continue
                    names = ", ".join(keep)
                    marks = ", ".join("?" for _ in keep)
                    # table is a hardcoded _EXPORT_TABLES key; names is column names
                    # filtered against cols (PRAGMA table_info of that same table),
                    # never raw input; values are bound params.
                    conn.execute(
                        f"INSERT OR REPLACE INTO {table} ({names}) VALUES ({marks})",  # noqa: S608
                        list(keep.values()))
                    count += 1
                written[table] = count
            # A bundle from before stable keys stores state under raw server ids
            # that item_keys already maps: move it, or every read misses it.
            # Merge keeps a key row made after the backup (raw_wins=False).
            imported = {r.get("item_id") for t in _ITEM_STATE_TABLES for r in (data.get(t) or [])
                        if isinstance(r, dict)}
            for iid in imported - {None}:
                row = conn.execute("SELECT key FROM item_keys WHERE item_id=?", (iid,)).fetchone()
                if row and row["key"] != iid:
                    _move_to_key(conn, iid, row["key"], raw_wins=(mode == "replace"))
        return written


def register_from_plans(config_dir: Path, db_path: Optional[Path] = None) -> int:
    """One-time move of state stored under raw server ids to stable keys.

    Before stable keys, everything was stored under the server's item id. The
    saved plans (``runs/plan-*.json``) say which title each id was; the
    newest plan naming an id wins (a server may give an old id to another
    title). Ids with no state, or in no plan, are left alone. Runs once per
    ``overrides.db`` (its ``user_version``); returns how many ids it moved.
    """
    store = OverrideStore(Path(db_path) if db_path else Path(config_dir) / "overrides.db")
    with store._conn() as conn:
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 1:
            return 0
        have = set()
        for table in _ITEM_STATE_TABLES:
            have |= {r[0] for r in conn.execute(f"SELECT DISTINCT item_id FROM {table}")}  # noqa: S608 -- hardcoded table name
    latest: Dict[str, Tuple[str, Any]] = {}
    for plan_file in sorted((Path(config_dir) / "runs").glob("plan-*.json")):
        try:
            items = json.loads(plan_file.read_text()).get("items") or []
        except (OSError, ValueError, AttributeError):
            logger.warning("stable keys: skipped unreadable %s", plan_file.name)
            continue
        for it in items:
            if isinstance(it, dict) and it.get("item_id") in have and it.get("tmdb_id") is not None:
                latest[it["item_id"]] = (it.get("media_type") or "movie", it["tmdb_id"])
    for item_id, (media_type, tmdb_id) in latest.items():
        store.register(item_id, media_type, tmdb_id)
    with store._conn() as conn:
        conn.execute("PRAGMA user_version = 1")
    logger.info("stable keys: moved state of %d item id(s) to TMDb keys", len(latest))
    return len(latest)


def apply_overrides(plan: WritePlan, overrides_by_item: Dict[str, List[Dict[str, str]]],
                    *, allowed_roots: Sequence = ()) -> WritePlan:
    """Replace/append FileWrites in ``plan`` per stored override (mutates items).

    Each override carries a ``ref``; the FileWrite for that kind is pointed at
    the ref with a freshly computed content hash. Existing FileWrites (and thus
    their ``target_path``) are reused when present so the plan stays in sync.

    Because an override swaps ``source_ref`` + ``content_sha256``, the affected
    FileWrites no longer match their on-disk bytes; the changed items are
    re-annotated so their ``status`` reflects the new content (SPEC §10).

    ``allowed_roots`` (audit A1/B5): forwarded to :func:`_content_sha256`.
    A ref outside policy raises ``RefNotAllowed`` and the override is skipped
    for this run, like any other unreachable candidate.
    """
    from finmeta.engine.diff import annotate_items

    changed_items: List[ItemPlan] = []
    for item in plan.items:
        ovs = overrides_by_item.get(item.item_id)
        if not ovs:
            continue
        item_changed = False
        by_kind = {fw.kind: fw for fw in item.files}
        for ov in ovs:
            kind, ref = ov["kind"], ov["ref"]
            # season posters: plan_builder._season_posters already did these
            if not ref or kind.startswith("season_poster"):
                continue
            existing = by_kind.get(kind)
            if existing is not None and existing.meta.get("overridden"):
                # plan_builder already folded this override into the candidate
                # selection (meta["overridden"]) so the overlay renders on top
                # of it; re-hashing the plain ref here would discard the
                # overlay. Checked via meta, not source_ref==ref: source_ref
                # points at the backup after the first apply (O7).
                continue
            try:
                sha = _content_sha256(ref, allowed_roots=allowed_roots)
            except Exception:
                logger.debug("apply_overrides: content hash failed for ref %r, skipping", ref,
                             exc_info=True)
                continue
            if existing is not None:
                existing.source_ref = ref
                existing.content_sha256 = sha
                item_changed = True
            else:
                # Rare: a kind not in the base plan. Reuse a sibling's dir.
                base = None
                for fw in item.files:
                    if fw.target_path:
                        base = Path(fw.target_path).parent
                        break
                target = (base / _FILENAME_FOR_KIND.get(kind, f"{kind}.jpg")) if base else None
                if target is None:
                    continue
                fw = FileWrite(target_path=str(target), kind=kind,  # type: ignore[arg-type]
                               source_ref=ref, content_sha256=sha, status="create")
                item.files.append(fw)
                by_kind[kind] = fw
                item_changed = True
        if item_changed:
            changed_items.append(item)
    # The overridden FileWrites now point at different bytes; re-stamp status
    # (create/update/unchanged) against disk so the executor and preview agree.
    if changed_items:
        annotate_items(changed_items)
    return plan


def _skip_key(fw: FileWrite) -> str:
    """One season's poster is skipped on its own, not the whole kind."""
    return f"{fw.kind}:{fw.meta['season']}" if "season" in fw.meta else fw.kind


def apply_skips(plan: WritePlan, skipped_by_item: Dict[str, List[str]]) -> WritePlan:
    """Drop FileWrites for kinds the user skipped per row.

    A skipped kind is removed from the item's plan entirely (no file written,
    preview shows no row). Re-stamps status so counts stay honest.
    """
    from finmeta.engine.diff import annotate_items

    changed_items: List[ItemPlan] = []
    for item in plan.items:
        kinds = set(skipped_by_item.get(item.item_id) or [])
        if not kinds:
            continue
        before = len(item.files)
        item.files = [fw for fw in item.files if _skip_key(fw) not in kinds]
        if len(item.files) != before:
            changed_items.append(item)
    if changed_items:
        annotate_items(changed_items)
    return plan


__all__ = ["OverrideStore", "apply_overrides", "apply_skips", "_content_sha256", "field_locks_for"]


def field_locks_for(config_dir: Optional[Path], item_id: str) -> Dict[str, Any]:
    """Metadata field locks for one item, read by plan_builder AND executor so
    the planned NFO hash and the written NFO agree. Errors are NOT swallowed:
    an NFO built without a lock would silently overwrite the user's value."""
    db = Path(config_dir) / "overrides.db" if config_dir is not None else None
    if db is None or not db.is_file():
        return {}
    return OverrideStore(db).field_locks(item_id)
