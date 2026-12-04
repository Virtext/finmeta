"""Executor: apply a WritePlan to disk + Jellyfin (SPEC §10, override O5).

Order of operations:
  1. Refuse when ``cfg.dry_run`` is true.
  2. Back up every existing file that will be overwritten.
  3. Atomic file writes (temp + rename, mode 0644, readable by uid 99).
  4. API actions (collections / playlists, idempotent).
  5. Per-item refresh.
  6. Poll until ImageTags / ThemeSongs reflect the change (timeout).
  7. Write manifest (runs.record) + job log (SQLite).

The executor is pure logic: every dependency is injected.
"""
from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from finmeta.config.models import Config, MovieLibrary, TvLibrary
from finmeta.engine.jobs import (
    DEFAULT_DB_PATH, _utcnow, finish_run, init_db, log, log_many, start_run,
)
from finmeta.engine.nfo import (
    DEFAULT_MOVIE_FIELDS, DEFAULT_TV_FIELDS,
    movie_nfo, nfo_owned_elsewhere, tvshow_nfo,
)
from finmeta.engine import collection_poster, managed_collections, trash
from finmeta.engine.diff import _sha256_file
from finmeta.engine.net import fetch_bytes
from finmeta.engine.overlay import OVERLAID_KINDS, prune_overlay_cache, read_overlay_cache
from finmeta.engine.plan import ApiAction, FileWrite, ItemPlan, WritePlan
from finmeta.engine.runs import (
    DEFAULT_CONFIG_DIR, Manifest, RunFile, backup, prune_runs_dir, record,
)
from finmeta.jellyfin_client.client import JellyfinClient
from finmeta.sources.tmdb import TmdbClient

logger = logging.getLogger("finmeta.executor")


class DryRunRefused(RuntimeError):
    """Raised when ``cfg.dry_run`` is true and an apply is attempted."""

    def __init__(self, plan_path: str = "") -> None:
        msg = "dry_run is true; run 'finmeta plan' first, then set dry_run: false"
        if plan_path:
            msg += f"; plan written to {plan_path}"
        super().__init__(msg)


@dataclass
class ApplyResult:
    run_id: str
    files_written: int = 0
    files_unchanged: int = 0
    api_calls: int = 0
    errors: List[str] = field(default_factory=list)


# -- content fetching -------------------------------------------------------

def _field_locks(item_id: str, config_dir=None) -> Dict[str, Any]:
    """Same field locks plan_builder used, so the written NFO matches the planned hash."""
    from finmeta.api.overrides import field_locks_for
    return field_locks_for(config_dir, item_id)


def _nfo_bytes(item: ItemPlan, cfg: Config, tmdb: TmdbClient, config_dir=None) -> bytes:
    """Re-generate NFO bytes for a 'generated' FileWrite.

    Must use the SAME library ``plan_builder`` resolved this item against
    (``item.library``), not just "the first configured library of the
    right media type" (audit 2026-11-11 "B4"). In any install with two
    movie libraries (or two TV libraries) configuring different
    ``metadata.fields``, re-deriving by type picked whichever library
    happened to be first in config for every item of that type -- so the
    regenerated NFO bytes disagreed with what the plan hashed for every
    item in the OTHER library, which then failed the apply's hash check
    and silently skipped the write (``kind == "metadata"`` is not
    http-sourced, so a mismatch there takes the "never write that"
    branch, not the "source changed" one). The exact same class of bug
    was already found and fixed once in
    ``routes_candidates._default_candidates_provider``; this was the
    second copy of the rule, missed.
    """
    language = cfg.language
    lib = cfg.libraries.get(item.library) if item.library else None
    if lib is None:
        # No library recorded on the plan (an older cached plan.json from
        # before this field existed, or a test's own hand-built ItemPlan)
        # -- fall back to the previous best-effort guess rather than
        # crashing, same degrade-gracefully pattern as every other
        # optional/missing field in this codebase.
        for lc in cfg.libraries.values():
            if item.media_type == "movie" and isinstance(lc, MovieLibrary):
                lib = lc
                break
            if item.media_type == "tvshow" and isinstance(lc, TvLibrary):
                lib = lc
                break
    _default = (DEFAULT_MOVIE_FIELDS if item.media_type == "movie"
                else DEFAULT_TV_FIELDS)
    fields = (lib.metadata.fields if lib else None) or _default
    if item.media_type == "movie":
        details = tmdb.movie_details(item.tmdb_id, language=language)
        return movie_nfo(details, item.tmdb_id, fields, locked=_field_locks(item.item_id, config_dir))
    else:
        details = tmdb.tv_details(item.tmdb_id, language=language)
        return tvshow_nfo(details, item.tmdb_id, fields, locked=_field_locks(item.item_id, config_dir))


def _fetch_content(
    fw: FileWrite,
    item: ItemPlan,
    cfg: Config,
    tmdb: TmdbClient,
    *,
    config_dir: Path = DEFAULT_CONFIG_DIR,
) -> bytes:
    """Return the bytes to write for one FileWrite.

    An overlaid poster's ``source_ref`` points at the plain (un-overlaid)
    original -- O7 needs that for future re-renders, not the overlaid bytes
    themselves -- so it is checked first against the overlay cache (by its
    own content_sha256, written at plan-build time by
    ``engine.overlay.overlay_file_write``). A cache miss falls through to the
    normal source_ref fetch, same as any other file kind.
    """
    cached = read_overlay_cache(fw.content_sha256, config_dir=config_dir)
    if cached is not None:
        return cached
    if fw.source_ref == "generated":
        return _nfo_bytes(item, cfg, tmdb, config_dir)
    if fw.source_ref.startswith(("http://", "https://")):
        return fetch_bytes(fw.source_ref)
    p = Path(fw.source_ref)
    if p.is_file():
        return p.read_bytes()
    raise FileNotFoundError(f"source_ref not found: {fw.source_ref}")


# -- write containment (audit 2026-11-11 "B6") ------------------------------

def _write_allowed(target: Path, cfg: Config) -> bool:
    """True when ``target`` resolves inside one of ``cfg.path_mappings``'
    local roots -- the only places Finmeta is ever supposed to write.

    Defense in depth, not the primary mechanism: every ``FileWrite.
    target_path`` is already built by ``engine.paths``/``PathMapper.
    translate`` from a configured mapping, so this should always hold.
    It is not a guarantee -- ``engine.paths.show_dir``'s ``.parent.parent``
    heuristic once wrote posters and NFOs into the top of the whole media
    share for a dotted show-folder name (reported live 2026-10-25, fixed
    separately), and a stored candidate override used to reach a
    ``FileWrite.target_path`` with no path validation at all (fixed
    separately, "A1") -- so the plan's own contents are not an
    unconditionally trustworthy source for what gets written where.
    CLAUDE.md §5 and docs/ARCHITECTURE.md both promise this containment to
    the operator; this is what actually enforces it.
    """
    try:
        resolved = target.resolve()
    except OSError:
        return False
    for m in cfg.path_mappings:
        local = getattr(m, "local", None)
        if not local:
            continue
        try:
            base = Path(local).resolve()
        except OSError:
            continue
        if resolved == base or base in resolved.parents:
            return True
    return False


# -- atomic write -----------------------------------------------------------

def _atomic_write(target: Path, content: bytes) -> None:
    """Write ``content`` to ``target`` atomically (temp + fsync + rename, mode 0644)."""
    from finmeta.api.atomic import write_bytes_atomic  # lazy: finmeta.api imports the engine
    write_bytes_atomic(target, content, 0o644)


def _maybe_lock_artwork(fw: FileWrite, item_id: str, config_dir: Path,
                        *, heal: bool = False) -> None:
    """S9d5: on an image kind's first successful write/upload, pin the
    candidate it used (``fw.meta["lock_ref"]``/``"lock_sha256"``, set by
    ``engine.plan_builder``/``engine.overlay.overlay_file_write``) so later
    runs never re-query TMDb/fanart for this item+kind again -- only a
    manual override or an explicit "re-pick" (``OverrideStore.clear_lock``,
    via ``POST /api/items/{id}/reshuffle``) changes it after that.

    Never overwrites an existing lock (that is the whole point -- "first
    run locks it"), except with ``heal``: the same image's lock carries a hash
    that neither its source nor the file on disk has. Best-effort: any failure is swallowed, same safety
    pattern as the other overrides.db helpers in ``engine.plan_builder``.
    """
    season = fw.meta.get("season")
    kind = fw.kind if season is None else f"{fw.kind}:{season}"
    if season is None and fw.kind not in ("poster", "backdrop", "logo", "landscape"):
        return
    if fw.meta.get("season_reset"):  # the pick was taken back: nothing left to hold on to
        try:
            from finmeta.api.overrides import OverrideStore
            OverrideStore(Path(config_dir) / "overrides.db").clear_lock(item_id, kind)
        except Exception:
            logger.warning("artwork lock clear failed for %s/%s", item_id, kind, exc_info=True)
        return
    ref = fw.meta.get("lock_ref")
    sha = fw.meta.get("lock_sha256")
    if not ref or not sha:
        return
    try:
        from finmeta.api.overrides import OverrideStore
        store = OverrideStore(Path(config_dir) / "overrides.db")
        lock = store.get_lock(item_id, kind)
        if (lock is None or (heal and lock["ref"] == ref)
                or (season is not None and lock["ref"] != ref)):  # a new pick replaces the old
            store.set_lock(item_id, kind, str(ref), str(sha))
    except Exception:
        logger.warning("artwork lock write failed for %s/%s", item_id, kind, exc_info=True)


# -- API actions (idempotent) -------------------------------------------------

class CollectionNotManaged(Exception):
    """A same-named Jellyfin collection exists that Finmeta did not create (N3)."""


def _remember(created: object, managed: Set[str]) -> None:
    cid = created.get("Id") if isinstance(created, dict) else None
    if cid:
        managed.add(cid)


def _poster_sig(action: ApiAction) -> str:
    """What Finmeta would put on this collection; a change means "redraw ours"."""
    parts = [collection_poster.DESIGN_VERSION, action.name, action.poster_kometa_url,
             action.poster_url, action.poster_logo_url, action.poster_kicker, action.poster_accent]
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()[:16]


def _fetch_image(url: str, what: str) -> Optional[bytes]:
    try:
        data = fetch_bytes(url)
        return data if collection_poster.is_image(data) else None
    except Exception as exc:  # fall back to the next source
        logger.info("%s fetch failed (%s): %s", what, url, exc)
        return None


def _collection_poster_bytes(action: ApiAction, name: str) -> Tuple[bytes, str]:
    for url, what in ((action.poster_kometa_url, "Kometa poster"),
                      (action.poster_url, "TMDb collection poster")):
        data = _fetch_image(url, what) if url else None
        if data:
            return data, collection_poster.is_image(data) or "image/jpeg"
    logo = _fetch_image(action.poster_logo_url, "logo") if action.poster_logo_url else None
    if logo:
        return collection_poster.logo_poster(logo, name), "image/jpeg"
    return (collection_poster.generated_poster(name, action.poster_kicker, action.poster_accent),
            "image/jpeg")


def _ensure_collection_posters(actions: Sequence[ApiAction], jf: JellyfinClient,
                               managed: Set[str], config_dir: Path) -> Tuple[int, List[str]]:
    """Give every Finmeta-managed collection from this run a poster if it has
    none yet (operator 2026-11-30), or redraw one FINMETA set when the design or
    source changed (2026-12-01; managed_collections.load_posters). A poster set by
    anyone else -- the user's upload, Jellyfin -- is never replaced.
    Returns (API calls made, warning messages)."""
    wanted = {a.name: a for a in actions if a.kind == "collection"}
    if not wanted:
        return 0, []
    records = managed_collections.load_posters(config_dir)
    uploaded: Dict[str, str] = {}
    warnings: List[str] = []
    for coll in jf.get_collections():
        action = wanted.get(coll.name)
        if action is None or coll.id not in managed:
            continue
        sig, tag, rec = _poster_sig(action), coll.image_tags.get("Primary"), records.get(coll.id)
        if tag and not (rec and rec.get("tag") == tag and rec.get("sig") != sig):
            continue  # someone else's poster, or ours and still current
        try:
            data, ctype = _collection_poster_bytes(action, coll.name)
            jf.upload_image(coll.id, "Primary", data, ctype)
            uploaded[coll.id] = sig
        except Exception as exc:
            warnings.append(f"collection poster upload failed for {coll.name!r}: {exc}")
    if uploaded:  # remember the tags Jellyfin gave our uploads
        for coll in jf.get_collections():
            if coll.id in uploaded and coll.image_tags.get("Primary"):
                records[coll.id] = {"tag": coll.image_tags["Primary"], "sig": uploaded[coll.id]}
        managed_collections.save_posters(config_dir, records)
    return len(uploaded), warnings  # uploads; the re-listing is not counted


def _apply_api_action(action: ApiAction, jf: JellyfinClient, managed: Set[str]) -> int:
    """Execute one ApiAction idempotently. Returns the number of API calls made.

    ``managed`` holds the ids of collections Finmeta owns (see
    engine.managed_collections); it is updated in place on create/delete. A
    same-named collection NOT in it is never modified (CollectionNotManaged).
    """
    calls = 0
    if action.kind == "collection":
        found = jf.get_collection_by_name(action.name)
        if found is not None and found.id not in managed:
            raise CollectionNotManaged(
                f"collection {action.name!r} exists on the media server but was not created by "
                "Finmeta -- left untouched (Collections page: 'Let Finmeta manage')")
    if action.kind == "collection" and action.action == "sync":
        # S9f2: full membership reconciliation, used by preset collections.
        # Unlike the "create" branch below (additive-only), this removes
        # members that no longer belong and deletes the Jellyfin collection
        # outright once it would have zero members (e.g. a seasonal preset
        # outside its active month) instead of leaving an empty collection
        # behind -- recreated automatically next time add_ids is non-empty.
        existing = found
        wanted = set(action.add_ids)
        if existing is None:
            if wanted:
                _remember(jf.create_collection(action.name, action.add_ids), managed)
                calls += 1
        else:
            if not wanted:
                jf.delete_collection(existing.id)
                managed.discard(existing.id)
                calls += 1
            else:
                current = {it.id for it in jf.get_items(parent_id=existing.id, recursive=False)}
                remove_ids = current - wanted
                add_ids = wanted - current
                if remove_ids:
                    jf.remove_from_collection(existing.id, list(remove_ids))
                    calls += 1
                if add_ids:
                    jf.add_to_collection(existing.id, list(add_ids))
                    calls += 1
    elif action.kind == "collection":
        existing = found
        if existing is None and action.action == "create":
            if action.add_ids:
                _remember(jf.create_collection(action.name, action.add_ids), managed)
                calls += 1
        elif existing is not None:
            cid = existing.id
            if action.remove_ids:
                jf.remove_from_collection(cid, action.remove_ids)
                calls += 1
            if action.add_ids:
                jf.add_to_collection(cid, action.add_ids)
                calls += 1
    elif action.kind == "playlist":
        existing = jf.get_playlist_by_name(action.name)
        if existing is None and action.action == "create":
            if action.add_ids:
                jf.create_playlist(action.name, action.add_ids)
                calls += 1
        elif existing is not None:
            pid = existing.id
            if action.remove_ids:
                jf.remove_from_playlist(pid, action.remove_ids)
                calls += 1
            if action.add_ids:
                jf.add_to_playlist(pid, action.add_ids)
                calls += 1
    return calls


def reread_movie_nfo(jf: JellyfinClient, item_id: str, *, refresh: bool = True) -> None:
    """Make Jellyfin read a movie's Finmeta movie.nfo again.

    A locked item never re-reads its NFO, and Finmeta's own ``<lockdata>``
    locks every movie it writes (2799 of 2849 on the public server,
    2026-11-28). So: unlock, refresh metadata only (images untouched), and
    the NFO's ``<lockdata>`` locks it again. Only for an NFO Finmeta owns --
    unlocking a lock the user set would otherwise stick.
    """
    jf.unlock_item(item_id)
    if refresh:
        jf.refresh_item(item_id, image_refresh_mode="Default")


# -- poll for refresh -------------------------------------------------------

_POLL_SAMPLE = 25


def _image_sig(it) -> Dict[str, str]:
    """ImageTags plus the backdrop tags -- a backdrop-only write changes only
    BackdropImageTags, so polling ImageTags alone always hit the timeout."""
    backdrops = getattr(it, "backdrop_image_tags", None)
    if not backdrops:
        return it.image_tags
    return {**(it.image_tags or {}), "Backdrop": ",".join(backdrops)}


def _poll_refresh(
    jf: JellyfinClient,
    item_ids: Sequence[str],
    theme_song_ids: Sequence[str],
    *,
    poll_interval: float = 2.0,
    timeout: float = 120.0,
    pre_tags: Optional[Dict[str, Dict[str, str]]] = None,
) -> bool:
    """Poll until ImageTags are set for item_ids and ThemeSongs exist for
    theme_song_ids. Returns True when all checks pass, False on timeout.

    ``pre_tags`` (2026-10-25, operator-reported "every apply with an image
    change takes ~2 extra minutes"): the baseline ImageTag to compare
    against, captured by the CALLER before it triggers the refresh. Must not
    be captured in here -- Jellyfin's single-item ``/Items/{id}/Refresh``
    commonly completes synchronously (the tag is already updated by the time
    that HTTP call returns), so capturing the baseline after the refresh (as
    this function used to do internally) reads the ALREADY-NEW tag as the
    baseline -- the tag then never looks like it "changed" and every apply
    with a real image write burned the full ``timeout`` for no reason, even
    though the write had already succeeded. ``None`` (the default) falls
    back to capturing it here for any caller that genuinely polls before
    triggering its own refresh elsewhere.

    Bounded (audit 2026-11-11 "C2"): this used to re-check EVERY id on EVERY
    round regardless of whether it had already settled, and never broke out
    of a round's loop on the first still-unsettled id -- a library-wide
    apply touching 1000 posters could issue up to ``timeout / poll_interval``
    × 1000 ``get_item`` calls to confirm one boolean. Settled ids are now
    dropped from the working set the moment they're confirmed, so a later
    round only re-checks what's actually still pending, and a round's
    sub-loop stops at the first id that isn't settled yet -- the round has
    already failed at that point, so there is nothing to learn from checking
    the rest. Returns exactly the same True/False this always did.

    The working sets are ``dict``s used purely for their insertion-ordered,
    O(1)-removal membership (there are no values) -- a plain ``set`` would
    work just as well functionally, but its iteration order is unspecified,
    which would make "stops at the first unsettled id" unverifiable from
    the outside."""
    deadline = time.monotonic() + timeout
    if pre_tags is None:
        # Capture the set of items that already have image tags (should be
        # none after a clean bootstrap, but be safe).
        pre_tags = {}
        for iid in item_ids:
            try:
                it = jf.get_item(iid)
                pre_tags[iid] = _image_sig(it)
            except Exception:
                pre_tags[iid] = {}

    remaining_images: Dict[str, None] = dict.fromkeys(item_ids)
    remaining_songs: Dict[str, None] = dict.fromkeys(theme_song_ids)

    while True:
        for iid in list(remaining_images):
            try:
                it = jf.get_item(iid)
                # Empty dict = Jellyfin has no image for the item yet (what
                # ImageTags=None used to mean before it was typed as a dict).
                sig = _image_sig(it)
                if sig and sig != pre_tags.get(iid):
                    del remaining_images[iid]
                else:
                    break  # round already failed -- rest can wait for next round
            except Exception:
                break
        if not remaining_images:
            for iid in list(remaining_songs):
                try:
                    if jf.get_theme_songs(iid):
                        del remaining_songs[iid]
                    else:
                        break
                except Exception:
                    break
        if not remaining_images and not remaining_songs:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_interval)


# -- main entry point ---------------------------------------------------------

def apply_plan(
    plan: WritePlan,
    run_id: str,
    cfg: Config,
    jf: JellyfinClient,
    tmdb: TmdbClient,
    *,
    config_dir: Path = DEFAULT_CONFIG_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    poll_timeout: float = 120.0,
    plan_path: str = "",
) -> ApplyResult:
    """Apply a WritePlan: backups, file writes, API actions, refresh, poll,
    manifest + job log. Returns an :class:`ApplyResult`.

    Raises :class:`DryRunRefused` when ``cfg.dry_run`` is true.
    """
    if cfg.dry_run:
        raise DryRunRefused(plan_path)

    init_db(db_path)
    plan_sha = hashlib.sha256(plan.to_json().encode()).hexdigest()[:16]
    start_run(db_path, run_id, plan_sha)
    log(db_path, run_id, "info", f"apply started plan_sha={plan_sha}")

    result = ApplyResult(run_id=run_id)
    manifest = Manifest(run_id=run_id)

    # -- 1+2: backups + atomic file writes ----------------------------------
    for item in plan.items:
        # Audit 2026-11-11 "C4": the routine "wrote ..." line below used to
        # be its own log() call (one INSERT+COMMIT) per file -- a 1000-file
        # apply was 1000 of them just for this. Batched per item instead
        # (log_many, one transaction) and flushed once the item's files are
        # done; error/warning lines stay immediate (rare, and worth seeing
        # live) via the usual log().
        item_log_entries: List[Tuple[str, str, str]] = []
        for fw in item.files:
            if fw.kind == "metadata" and nfo_owned_elsewhere(Path(fw.target_path)):
                # Another tool wrote it after the plan was built -- its NFO now.
                log(db_path, run_id, "info",
                    f"skipped {fw.target_path}: NFO owned by another tool")
                result.files_unchanged += 1
                continue
            if fw.status == "unchanged":
                result.files_unchanged += 1
                # S9d5: the on-disk/Jellyfin content already matches this
                # FileWrite's candidate -- safe (and necessary) to (re-)lock
                # here too, not just on an actual write. Otherwise a re-pick
                # that happens to resolve back to the same bytes (e.g.
                # best_rated, which reshuffle can't change) would leave the
                # item permanently unlocked -- "unchanged" never reaching the
                # write branch below where locking normally happens.
                _maybe_lock_artwork(fw, item.item_id, config_dir)
                continue
            # Fetch content
            try:
                content = _fetch_content(fw, item, cfg, tmdb, config_dir=config_dir)
            except Exception as exc:
                msg = f"fetch failed for {fw.target_path}: {exc}"
                logger.warning(msg)
                result.errors.append(msg)
                log(db_path, run_id, "error", msg)
                continue
            # Validate hash
            actual_sha = hashlib.sha256(content).hexdigest()
            source_changed = actual_sha != fw.content_sha256
            if source_changed:
                # A plain (un-badged) poster plans its clean base's own hash.
                rendered = (fw.kind in OVERLAID_KINDS and "season" not in fw.meta
                            and fw.content_sha256 != fw.meta.get("lock_sha256"))
                if rendered or not fw.source_ref.startswith(
                        ("http://", "https://")):
                    # An overlaid poster's bytes come from the render cache;
                    # a mismatch here means the cache entry is gone and
                    # `content` is the UN-overlaid original -- writing it
                    # would strip the badges. Never write that.
                    msg = (f"hash mismatch for {fw.target_path}: "
                           f"expected={fw.content_sha256[:12]}… actual={actual_sha[:12]}…")
                    logger.warning(msg)
                    result.errors.append(msg)
                    log(db_path, run_id, "warn", msg)
                    continue
                # A plain copy from a URL: `content` came through
                # engine.net.fetch_bytes, so it is a VERIFIED-complete body
                # from the very source this FileWrite names. The planned
                # hash disagreeing with it means the plan's own download was
                # the bad one (a short read -- ~360 backdrops/logos per run
                # were lost to this before fetch_bytes existed) or the source
                # changed since. Either way the freshly verified bytes are
                # the better answer than skipping the write.
                if "lock_sha256" in fw.meta:
                    fw.meta["lock_sha256"] = actual_sha
                if _sha256_file(Path(fw.target_path)) == actual_sha:
                    # Nothing to write: only the plan's hash was wrong.
                    fw.status = "unchanged"
                    result.files_unchanged += 1
                    _maybe_lock_artwork(fw, item.item_id, config_dir, heal=True)
                    continue
                msg = (f"source changed since plan for {fw.target_path}: "
                       f"planned={fw.content_sha256[:12]}… actual={actual_sha[:12]}…"
                       f" — writing the verified source bytes")
                logger.warning(msg)
                log(db_path, run_id, "warn", msg)

            target = Path(fw.target_path)
            if not _write_allowed(target, cfg):
                msg = (f"write refused for {fw.target_path}: outside every "
                       "path_mappings local root")
                logger.error(msg)
                result.errors.append(msg)
                log(db_path, run_id, "error", msg)
                continue
            is_overwrite = target.is_file()
            rel = backup(run_id, target, config_dir=config_dir) if is_overwrite else None
            try:
                _atomic_write(target, content)
            except Exception as exc:
                msg = f"write failed for {fw.target_path}: {exc}"
                logger.error(msg)
                result.errors.append(msg)
                log(db_path, run_id, "error", msg)
                continue
            status = "overwrite" if is_overwrite else "create"
            manifest.files.append(RunFile(
                path=str(target), status=status,
                backup_relpath=rel,
                # audit 2026-11-11 "B3": what undo() compares the CURRENT
                # on-disk content against before touching this path.
                # actual_sha is the hash of the bytes just written (not
                # necessarily fw.content_sha256 -- the "source changed
                # since plan" branch above can write verified-but-
                # different bytes than the plan originally hashed).
                content_sha256=actual_sha,
                kind=fw.kind,
                base_ref=(fw.meta or {}).get("lock_ref"),
                base_sha256=(fw.meta or {}).get("lock_sha256"),
            ))
            # Audit 2026-11-11 "B2": persist the manifest after EVERY write,
            # not only once at the very end (step 7). A manifest written
            # once at the end means an interrupted run -- a container
            # restart, an OOM kill, an operator stop mid-apply -- leaves
            # config/backups/<run_id>/ full of correct originals with NO
            # manifest naming them, so `finmeta undo` (load_manifest) raises
            # FileNotFoundError and nothing can be restored, despite the
            # backups being right there. A whole-manifest rewrite is cheap
            # (one small JSON file); doing it once per file keeps the
            # on-disk manifest always a true prefix of what has actually
            # happened, so undo can recover everything completed so far no
            # matter when the run stops.
            record(manifest, config_dir=config_dir, durable=False)
            result.files_written += 1
            item_log_entries.append(
                (_utcnow(), "info", f"wrote {status} {fw.kind} {target}"))
            # The lock follows the bytes now on disk, or the next plan rewrites them.
            _maybe_lock_artwork(fw, item.item_id, config_dir, heal=source_changed)
        log_many(db_path, run_id, item_log_entries)

    # -- 3: API actions -----------------------------------------------------
    managed = managed_collections.load(config_dir) if plan.api_actions else set()
    for action in plan.api_actions:
        before = set(managed)
        try:
            n = _apply_api_action(action, jf, managed)
            result.api_calls += n
            manifest.api_actions.append(action.model_dump())
            record(manifest, config_dir=config_dir)  # keep the manifest complete (B2)
            log(db_path, run_id, "info",
                f"api {action.action} {action.kind} {action.name!r} calls={n}")
        except CollectionNotManaged as exc:
            logger.warning("%s", exc)
            log(db_path, run_id, "warn", str(exc))
        except Exception as exc:
            msg = f"api action failed {action.name!r}: {exc}"
            logger.error(msg)
            result.errors.append(msg)
            log(db_path, run_id, "error", msg)
        if managed != before:
            managed_collections.update(config_dir, add=managed - before,
                                       remove=before - managed)
    if plan.api_actions:
        try:
            n, warns = _ensure_collection_posters(plan.api_actions, jf, managed, config_dir)
        except Exception as exc:  # listing failed; posters are cosmetic
            n, warns = 0, [f"collection posters skipped: {exc}"]
        result.api_calls += n
        for w in warns:
            logger.warning("%s", w)
            log(db_path, run_id, "warn", w)

    # -- 4+5: per-item refresh + poll --------------------------------------
    # Only refresh/poll items that actually had an image or theme-song file
    # written in this run. A no-op apply (every FileWrite status ==
    # "unchanged") must not refresh or poll (no 120s timeout).
    image_items: List[str] = []
    theme_items: List[str] = []
    nfo_movies: List[str] = []
    for item in plan.items:
        # Only files actually written this run (status != "unchanged") matter.
        written = [fw for fw in item.files if fw.status != "unchanged"]
        if item.media_type == "movie" and any(fw.kind == "metadata" for fw in written):
            nfo_movies.append(item.item_id)
        image_writes = [fw for fw in written
                        if fw.kind in ("poster", "backdrop", "logo", "landscape")]
        has_theme = any(fw.kind == "theme_song" for fw in written)
        if image_writes:
            image_items.append(item.item_id)
        if has_theme:
            theme_items.append(item.item_id)
        image_items.extend(fw.meta["refresh_item_id"] for fw in written
                           if fw.meta.get("refresh_item_id"))

    # Baseline ImageTags, captured BEFORE the refresh calls below -- see
    # _poll_refresh's docstring for why this must happen first, not inside
    # _poll_refresh after the (often-synchronous) refresh already ran.
    pre_image_tags: Dict[str, Dict[str, str]] = {}
    for iid in image_items:
        try:
            pre_image_tags[iid] = _image_sig(jf.get_item(iid))
        except Exception:
            pre_image_tags[iid] = {}

    refreshed = dict.fromkeys(image_items + theme_items)  # ordered: poll checks in refresh order
    for iid in nfo_movies:
        try:
            # Unlock before the image refresh below too, or it skips the new NFO.
            reread_movie_nfo(jf, iid, refresh=iid not in refreshed)
            log(db_path, run_id, "info", f"re-read nfo {iid}")
        except Exception as exc:
            logger.warning("nfo re-read failed for %s: %s", iid, exc)

    for iid in refreshed:
        try:
            jf.refresh_item(iid)
            log(db_path, run_id, "info", f"refresh {iid}")
        except Exception as exc:
            logger.warning("refresh failed for %s: %s", iid, exc)

    if image_items or theme_items:
        # Jellyfin works its refresh queue far slower than 120s for thousands
        # of items; confirming the first ones (refresh order) proves it is
        # picking the writes up without warning on every big run.
        settled = _poll_refresh(
            jf, image_items[:_POLL_SAMPLE], theme_items[:_POLL_SAMPLE], timeout=poll_timeout,
            pre_tags=pre_image_tags,
        )
        if not settled:
            log(db_path, run_id, "warn",
                f"poll timeout: ImageTags/ThemeSongs not confirmed after {poll_timeout:.0f}s")

    # -- 6: servers that can keep a provider image over a refreshed sidecar (Silo)
    if "pin_local_images" in getattr(jf, "capabilities", ()):
        for item in plan.items:
            files = {fw.kind: Path(fw.target_path).name for fw in item.files
                     if fw.status != "unchanged" and fw.kind in ("poster", "backdrop", "logo")}
            if not files:
                continue
            try:
                n = jf.pin_local_images(item.item_id, files)
                result.api_calls += n
                if n:
                    log(db_path, run_id, "info", f"pinned {n} local image(s) {item.item_id}")
            except Exception as exc:
                logger.warning("pinning local images failed for %s: %s", item.item_id, exc)

    # -- 7: manifest + job log ---------------------------------------------
    record(manifest, config_dir=config_dir)
    # S9d5: trash + retention (CLAUDE.md §4.1) -- best-effort, never fails
    # an otherwise-successful apply.
    try:
        swept = trash.sweep_if_due(config_dir, cfg.backup_retention_days)
        pruned_runs = prune_runs_dir(config_dir, cfg.backup.keep_runs)
        pruned_cache = prune_overlay_cache(config_dir)
        from finmeta.api.overrides import OverrideStore
        from finmeta.engine.overlay import prune_clean_bases
        pruned_cache += prune_clean_bases(
            config_dir, OverrideStore(Path(config_dir) / "overrides.db").lock_shas())
        if swept["moved_to_trash"] or swept["purged"] or pruned_runs or pruned_cache:
            log(db_path, run_id, "info",
                f"backup trash: moved={swept['moved_to_trash']} purged={swept['purged']}"
                f" runs_pruned={pruned_runs} overlay_cache_pruned={pruned_cache}")
    except Exception as exc:
        logger.warning("backup trash sweep failed: %s", exc)
    try:  # S15: duplicate videos older than RETENTION_DAYS leave the trash for good
        from finmeta.engine.dup_trash import purge_expired
        if n := purge_expired(config_dir):
            log(db_path, run_id, "info", f"duplicate trash: purged {n} expired entr(y/ies)")
    except Exception as exc:
        logger.warning("duplicate trash purge failed: %s", exc)
    status = "ok" if not result.errors else "partial"
    finish_run(
        db_path, run_id, status,
        files_written=result.files_written,
        files_unchanged=result.files_unchanged,
        api_calls=result.api_calls,
    )
    log(db_path, run_id, "info",
        f"apply finished status={status} written={result.files_written} "
        f"unchanged={result.files_unchanged} api={result.api_calls} errors={len(result.errors)}")
    return result


__all__ = ["ApplyResult", "DryRunRefused", "apply_plan"]
