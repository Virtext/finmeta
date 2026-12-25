"""Build a WritePlan from config + Jellyfin + sources (SPEC §10).

This is the core engine: it ties together matching, resolution, NFO
generation, and the diff to produce a complete WritePlan.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from contextlib import nullcontext
from datetime import datetime, timedelta
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import quote


from finmeta.config.models import Config, MovieLibrary, TvLibrary
from finmeta.engine import candidate_ref
from finmeta.engine.diff import annotate_status
from finmeta.engine.matching import MatchResult, match_item
from finmeta.engine.nfo import (
    DEFAULT_MOVIE_FIELDS, DEFAULT_TV_FIELDS,
    movie_nfo, nfo_owned_elsewhere, nfo_sha256, tvshow_nfo,
)
from finmeta.engine.paths import (
    movie_dir as _movie_dir,
    show_dir as _show_dir,
)
from finmeta.engine.plan import (
    ApiAction, FileWrite, ItemPlan, UnmatchedItem, WritePlan,
)
from finmeta.engine.badges import overlay_values, format_rating_value
from finmeta.engine.format_rules import detect_all, streams_to_dicts
from finmeta.engine.overlay import OverlaidBaseError, overlay_file_write, read_clean_base
from finmeta.sources.mdblist import MdblistClient
from finmeta.engine.style_presets import ELEMENT_KEYS
from finmeta.engine.resolution import collect_candidates
from finmeta.engine.artwork_selection import (
    effective_selection, select_candidate,
)
from finmeta.engine.runs import DEFAULT_CONFIG_DIR, find_original_backup
from finmeta.engine.tv_status import STATUS_LABELS, TvStatus
from finmeta.engine.collection_presets import (
    FRANCHISE_MIN_ITEMS, KNOWN_PRESETS, KOMETA_IMAGES_BASE, PRESET_ALIASES, RENAMED_COLLECTIONS,
    RETIRED_PRESETS,
    SEASONAL_CALENDAR,
    is_holiday_active_now,
)
from finmeta.engine.collection_poster import tmdb_poster_url
from finmeta.jellyfin_client.client import JellyfinClient
from finmeta.jellyfin_client.mappings import PathMapper
from finmeta.jellyfin_client.types import Item
from finmeta.sources.candidate import Candidate
from finmeta.sources.tmdb import TmdbClient
from finmeta.sources.wikidata_awards import award_winner_tmdb_ids

logger = logging.getLogger("finmeta.engine")

def _resolved_format_cats(format_rules: Optional[Dict[str, list]]) -> Dict[str, list]:
    """K9 category rules: profile/global overrides merged onto the built-in defaults."""
    from finmeta.engine.format_rules import default_format_rules
    cats = default_format_rules()
    if isinstance(format_rules, dict):
        for k in list(cats.keys()):
            v = format_rules.get(k)
            if v:
                cats[k] = [dict(r) for r in v]
    return cats


def _item_format_counts(
    streams: List[Dict[str, Any]], format_rules: Optional[Dict[str, list]],
    det: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Per-category winning rule key for one item's media streams (K9).

    Returns e.g. {"dynamic_range": "dovi_hdr10", "resolution": "res_4k"}; a
    category with no enabled-rule match maps to the empty string (no badge). Compact
    enough to store on the poster FileWrite and aggregate into the plan report.
    ``det`` lets a caller that already ran ``detect_all`` (e.g. to build the
    overlay renderer's ``k9m``) pass it straight in instead of recomputing it.
    """
    if det is None:
        det = detect_all(streams_to_dicts(streams), _resolved_format_cats(format_rules))
    out: Dict[str, str] = {}
    for cat in ("dynamic_range", "resolution", "audio"):
        d = det.get(cat)
        out[cat] = str(d["key"]) if d else ""
    return out


def _aggregate_format_counts(files: List[FileWrite]) -> Dict[str, str]:
    """Merge per-poster format_counts into one item-level {category: key}.

    First non-empty value per category wins across an item's poster files.
    Empty-string values mean no enabled rule matched that category.
    """
    out: Dict[str, str] = {}
    for fw in files:
        fc = (fw.meta or {}).get("format_counts") or {}
        if not isinstance(fc, dict):
            continue
        for cat, val in fc.items():
            if cat not in out:
                out[cat] = val
    return out

def _content_sha256(source_ref: str, *, allowed_roots: Sequence = ()) -> str:
    """Compute the SHA-256 of the content a FileWrite will produce.

    ``allowed_roots`` (audit A1/B5): a stored manual override lands in
    ``resolved`` unvalidated, so its ref is checked against
    ``engine.candidate_ref`` here; an out-of-policy ref raises and every
    caller skips the write.
    """
    if source_ref == "generated":
        # Should not be called for generated content; caller passes the hash directly
        raise ValueError("generated content must pass hash explicitly")
    if source_ref.startswith(("http://", "https://")):
        return hashlib.sha256(
            candidate_ref.fetch(source_ref, allowed_roots=allowed_roots)
        ).hexdigest()
    p = candidate_ref.check_local(source_ref, allowed_roots)
    if p.is_file():
        return hashlib.sha256(p.read_bytes()).hexdigest()
    return hashlib.sha256(b"").hexdigest()


_HASH_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="artwork-hash")


def _start_hashes(resolved: Dict[str, Candidate], skip: Set[str], locked: Set[str],
                  item_id: str, config_dir: Optional[Path],
                  allowed_roots: Sequence) -> Dict[str, "Future[str]"]:
    """Hash of each of an item's images, downloading side by side.

    A ``locked`` (and not overridden) remote image is not downloaded at all:
    its URL never changes content, so the lock's hash is the answer. That also
    keeps the image CDN's occasional wrong bytes for a URL out of the plan.
    """
    out: Dict[str, "Future[str]"] = {}
    for kind, cand in resolved.items():
        if kind in skip:
            continue
        sha = (_lock_sha256(item_id, kind, config_dir)
               if kind in locked and cand.ref.startswith("http") else None)
        if sha:
            out[kind] = Future()
            out[kind].set_result(sha)
        else:
            out[kind] = _HASH_POOL.submit(_content_sha256, cand.ref, allowed_roots=allowed_roots)
    return out


# {(item id, kind): (wrong hash, first seen)} -- see _locked_bytes_ok.
_LOCK_MISMATCH: Dict[Tuple[str, str], Tuple[str, float]] = {}
_LOCK_MISMATCH_SETTLE = 600.0


def _locked_bytes_ok(item_id: str, kind: str, data: bytes, lock_sha: str,
                     config_dir=None) -> bool:
    """False while a locked image's download may just be a bad CDN minute.

    The same wrong hash again ten minutes later means the lock itself was
    recorded from bytes the CDN no longer serves; then the bytes are fine.
    The sighting lives in overrides.db (so it survives restarts) and the lock
    is healed to the new hash so it stops coming back.
    """
    sha = hashlib.sha256(data).hexdigest()
    db = Path(config_dir) / "overrides.db" if config_dir is not None else None
    store = None
    if db is not None and db.is_file():
        from finmeta.api.overrides import OverrideStore
        store = OverrideStore(db)
    if sha == lock_sha:
        if store:
            store.clear_mismatch(item_id, kind)
        _LOCK_MISMATCH.pop((item_id, kind), None)
        return True
    seen = store.get_mismatch(item_id, kind) if store else _LOCK_MISMATCH.get((item_id, kind))
    if seen is None or seen[0] != sha:
        if store:
            store.set_mismatch(item_id, kind, sha, time.time())
        else:
            _LOCK_MISMATCH[(item_id, kind)] = (sha, time.time())
        return False
    if time.time() - seen[1] < _LOCK_MISMATCH_SETTLE:
        return False
    lock = store.get_lock(item_id, kind) if store else None
    if lock:
        store.set_lock(item_id, kind, str(lock["ref"]), sha)
        store.clear_mismatch(item_id, kind)
    return True


def _candidate_bytes(source_ref: str, timeout: float = 30.0, *,
                     allowed_roots: Sequence = ()) -> bytes:
    """Fetch the raw bytes of a candidate (local file or remote URL).

    Same ``allowed_roots`` policy as :func:`_content_sha256` -- see its
    docstring.
    """
    if source_ref.startswith(("http://", "https://")):
        return candidate_ref.fetch(source_ref, timeout=timeout, allowed_roots=allowed_roots)
    p = candidate_ref.check_local(source_ref, allowed_roots)
    if p.is_file():
        return p.read_bytes()
    return b""


def _fetch_item_streams(
    item: Item, jf: JellyfinClient, media_type: str,
) -> List[Dict[str, Any]]:
    """Raw media streams for the item the badges describe.

    SAME raw-stream source (``JellyfinClient.get_item_media_streams_raw``) as
    the preview path -> preview badges always equal plan/apply badges. Raw
    dicts keep every field K9 detection needs (DisplayTitle, IsForced,
    ChannelLayout, ColorTransfer). A series has no streams of its own, so its
    first episode stands in for the whole show.
    """
    target_id = (_first_episode_id(jf, item.id) if media_type == "tvshow" else None) or item.id
    return list(jf.get_item_media_streams_raw(target_id))


def _first_episode_id(jf: JellyfinClient, series_id: str) -> Optional[str]:
    """A series has no streams of its own; its first episode stands in for it."""
    first_ep = jf.get_items_page(
        parent_id=series_id, recursive=True, include_item_types=["Episode"],
        sort_by=["ParentIndexNumber", "IndexNumber"], sort_order="Ascending", limit=1,
    ).items
    return first_ep[0].id if first_ep else None


def rating_values_from(computed_values: Dict[str, Any]) -> Dict[str, str]:
    """``compute_ratings()["values"]`` as the renderer's ``rating_<key>`` strings."""
    return {f"rating_{k}": format_rating_value(k, v)
            for k, v in computed_values.items() if v is not None}


def overlay_inputs(
    streams: List[Dict[str, Any]], format_rules: Optional[Dict[str, list]], *,
    vote: Optional[float], status_label: Optional[str], network: Optional[str],
    trending_rank: Optional[int] = None, rating_values: Optional[Dict[str, str]] = None,
    item_path: Optional[str] = None,
) -> tuple:
    """``(values, k9m, filename, det)`` for the renderer -- shared by apply and
    the editor preview so the two can't drift apart."""
    values = dict(overlay_values(streams, vote, categories_rules=format_rules,
                                 status_label=status_label, trending_rank=trending_rank,
                                 network=network))
    values.update(rating_values or {})
    det = detect_all(streams_to_dicts(streams), _resolved_format_cats(format_rules))
    k9m = {"resolution": det.get("resolution"), "hdr": det.get("dynamic_range"), "audio": det.get("audio")}
    # filename_regex pack categories match the media FILE's name (scene tags
    # like "DV"/"TrueHD.7.1.Atmos"), never the clean display title.
    filename = Path(item_path).stem if item_path else ""
    return values, k9m, filename, det


def _overlay_poster(
    item: Item, cand: Candidate, overlay_names: List[str], target: Path,
    jf: JellyfinClient, details: Optional[Dict[str, Any]],
    media_type: str, config_dir: Optional[Path], style_doc: dict,
    format_rules: Optional[Dict[str, list]] = None,
    streams: Optional[List[Dict[str, Any]]] = None,
    packs_profile: Optional[dict] = None,
    logo_packs: Optional[List[str]] = None,
    assets_root: Optional[str] = None,
    status_label: Optional[str] = None,
    status_key: Optional[str] = None,
    trending_rank: Optional[int] = None,
    is_override: bool = False,
    rating_values: Optional[Dict[str, str]] = None,
    allowed_roots: Sequence = (),
    kind: str = "poster",
) -> Optional[FileWrite]:
    """Build the overlaid-poster FileWrite for one item, or None on failure.

    ``kind="season_poster"`` badges a season's poster (``_season_badge``) with
    the series' badges; it has no artwork lock of its own.

    The poster is always rendered from the original (backup if a prior run
    saved one, else the candidate) so re-runs never stack badges (O7) -- see
    ``overlay_file_write``'s docstring.

    Rendering uses ``engine.overlay_render.render_overlay_jpeg``, the same
    per-element layout engine as the editor preview, driven by ``style_doc``,
    so apply matches the preview exactly.

    ``rating_values``: the caller's K10 chain, pre-formatted as
    ``{"rating_imdb": "8.3", "rating_rt_critic": "92%", ...}`` (same convention
    as the preview endpoint). ``None`` renders no rating badges.
    """
    try:
        if streams is None:
            streams = _fetch_item_streams(item, jf, media_type)
    except Exception as exc:
        logger.warning("media-stream fetch failed for %s: %s", item.name, exc)
        streams = []
    vote = (details or {}).get("vote_average")
    networks = (details or {}).get("networks") or [] if media_type == "tvshow" else []
    network_name = networks[0].get("name") if networks else None
    values, k9m, filename, det = overlay_inputs(
        streams, format_rules, vote=vote, status_label=status_label, network=network_name,
        trending_rank=trending_rank, rating_values=rating_values, item_path=getattr(item, "path", None))
    item_fc = _item_format_counts(streams, format_rules, det=det)
    fw_target: Any = target
    from finmeta.engine.overlay_render import render_overlay_jpeg
    logo_packs = [p for p in (logo_packs or []) if p and p != "none"]

    render_inputs = {"style_doc": style_doc, "values": values, "k9m": k9m,
                     "packs_profile": packs_profile, "logo_packs": logo_packs,
                     "status_key": status_key, "filename": filename, "vote": vote,
                     "assets_root": assets_root}

    def _render(poster: bytes) -> bytes:
        return render_overlay_jpeg(
            poster, style_doc, values=values, config_dir=config_dir,
            assets_root=assets_root, logo_pack=logo_packs, status_key=status_key,
            packs_profile=packs_profile, k9m=k9m, filename=filename,
            rating_value=float(vote) if vote is not None else None,
            mark=_render_mark(hashlib.sha256(poster).hexdigest(), render_inputs),
        )

    lock_sha = _lock_sha256(item.id, "poster", config_dir) if kind == "poster" else None
    if lock_sha and not is_override:
        fw = _already_rendered(target, cand.ref, lock_sha, _render_mark(lock_sha, render_inputs),
                               config_dir)
        if fw is not None:  # the file on disk already is this exact render: no fetch, no render
            return _with_overlay_meta(fw, item_fc, overlay_names, values, k9m)

    # The locked clean base, kept locally since its first download: no fetch.
    stored = None if is_override else read_clean_base(lock_sha, config_dir=config_dir)
    try:
        poster_bytes = stored or _candidate_bytes(cand.ref, allowed_roots=allowed_roots)
    except Exception as exc:
        logger.warning("overlay poster read failed for %s: %s", item.name, exc)
        return None
    if not poster_bytes:
        logger.warning("empty poster bytes for overlay on %s; skipping overlay", item.name)
        return None
    if (stored is None and lock_sha and not is_override and cand.ref.startswith("http")
            and not _locked_bytes_ok(item.id, "poster", poster_bytes, lock_sha, config_dir)):
        backup = find_original_backup(target, config_dir=config_dir)
        if backup is None or hashlib.sha256(backup.read_bytes()).hexdigest() != lock_sha:
            logger.warning("poster source for %s is not the locked image (starts with %r); "
                           "leaving the poster as it is this time", item.name, poster_bytes[:12])
            return None
    try:
        fw = overlay_file_write(
            target_path=fw_target, candidate_bytes=poster_bytes, candidate_ref=cand.ref,
            render_fn=_render, config_dir=config_dir, is_override=is_override,
            clean_sha256=lock_sha, kind=kind,
        )
    except OverlaidBaseError as exc:
        logger.warning("poster for %s left as it is: %s", item.name, exc)
        return None
    return _with_overlay_meta(fw, item_fc, overlay_names, values, k9m)


def _with_overlay_meta(fw: FileWrite, item_fc, overlay_names, values, k9m) -> FileWrite:
    if item_fc:
        fw.meta["format_counts"] = item_fc
    # 2.4 "explain this title": which overlay elements were asked for and the
    # values they were drawn with (what the format rules detected).
    fw.meta["overlay"] = {
        "elements": list(overlay_names),
        "values": {k: str(v) for k, v in values.items() if v not in (None, "")},
        "detected": {k: str(v) for k, v in k9m.items() if v},
    }
    return fw


# Bump when the renderer draws differently for the same inputs (new pack images,
# layout changes): every poster's render key changes and it is drawn again.
# shortcut: pack/logo image files are not hashed into the key; editing one in
# place needs this bump (or a Rebuild) to reach posters already on disk.
RENDER_VERSION = 2  # 2: layout inside the centred 2:3 area


def _render_mark(base_sha: str, inputs: Dict[str, Any]) -> bytes:
    """``OVERLAY_MARK:<key>``: the key hashes the clean base and every render input."""
    from finmeta.engine.overlay import OVERLAY_MARK
    blob = json.dumps({"v": RENDER_VERSION, "base": base_sha, **inputs}, sort_keys=True, default=str)
    return OVERLAY_MARK + b":" + hashlib.sha256(blob.encode()).hexdigest().encode()


def _already_rendered(target: Path, ref: str, lock_sha: str, mark: bytes,
                      config_dir) -> Optional[FileWrite]:
    """A FileWrite for the poster on disk when it carries exactly ``mark``.

    Same render inputs and same clean base give the same image, so the plan
    reuses the file (status unchanged) instead of fetching the base and drawing
    it again."""
    from finmeta.engine.overlay import overlay_mark, read_overlay_cache, _write_overlay_cache
    if overlay_mark(Path(target)) != mark:
        return None
    try:
        data = Path(target).read_bytes()
    except OSError:
        return None
    digest = hashlib.sha256(data).hexdigest()
    if config_dir is not None and read_overlay_cache(digest, config_dir=config_dir) is None:
        _write_overlay_cache(digest, data, config_dir=Path(config_dir))  # the executor reads it from here
    return FileWrite(target_path=str(target), kind="poster", source_ref=ref, content_sha256=digest,
                     meta={"lock_ref": ref, "lock_sha256": lock_sha})


# -- ratings ----------------------------------------------------------------
# Canonical scale per rating field, whatever the provider: imdb/tmdb/trakt 0-10,
# rt_critic/rt_audience/metacritic 0-100, letterboxd 0-5. compute_ratings normalises
# provider values to it, then walks cfg.sources.field_sources in order (first value wins).
_RATING_SCALE: Dict[str, int] = {
    "imdb": 10, "tmdb": 10, "trakt": 10,
    "rt_critic": 100, "rt_audience": 100, "metacritic": 100,
    "letterboxd": 5,
}


def _to_scale(value: Any, key: str) -> Optional[float]:
    """Normalise a provider rating value to the field's canonical scale.

    Handles common string forms (``"94%"`` -> 94, ``"82/100"`` -> 82). Values
    that are already on the canonical scale pass through; a 0-5 value for a
    0-100 field is scaled up (Letterboxd-style), and a 0-10 value for a 0-100
    field is not rescaled (IMDb/TMDb style) — providers are expected to report
    on their native scale, so we only rescale the unambiguous small-range case.
    """
    if value is None:
        return None
    # Parse string forms first.
    s = str(value).strip() if not isinstance(value, (int, float)) else None
    if s is not None:
        pct = s.endswith("%")
        if pct:
            s = s[:-1].strip()
        if "/" in s:
            s = s.split("/", 1)[0].strip()
        try:
            f = float(s)
        except (ValueError, TypeError):
            return None
    else:
        try:
            f = float(value)
        except (ValueError, TypeError):
            return None

    scale = _RATING_SCALE.get(key, 10)
    if scale == 100 and f <= 5.0:
        # A 0-5 value reported against a 0-100 field (e.g. Letterboxd).
        f = f * 20.0
    return round(f, 1)


def compute_ratings(
    item: "Item",
    details: Optional[Dict[str, Any]],
    sources: Dict[str, object],
    cfg: Config,
) -> Dict[str, Dict[str, Optional[float]]]:
    """Compute per-field rating values AND their supplying source (K10).

    Walks the field_sources chain; the result records which enabled
    source supplied each value so the UI/report can show it::

        {"values": {"imdb": 8.5, ...}, "sources": {"imdb": "mdblist", ...}}

    A field with no value from any enabled source maps to ``None`` in both
    dicts (missing -> NO badge in apply; preview placeholders only when the
    editor's explicit "Sample data" toggle is on).
    """
    provider_ids = getattr(item, "provider_ids", None) or {}
    imdb_id = provider_ids.get("Imdb")

    # Memoize per provider for this call: one get_ratings() returns every
    # field, and a no-match isn't cached by the provider, so without this each
    # field re-tries the live call behind the client's 1s throttle.
    _call_memo: Dict[str, Optional[Dict[str, Any]]] = {}

    def _call(name: str) -> Optional[Dict[str, Any]]:
        if name in _call_memo:
            return _call_memo[name]
        client = sources.get(name)
        if client is None or not imdb_id:
            _call_memo[name] = None
            return None
        try:
            if isinstance(client, MdblistClient):  # MDBList needs movie|show in its URL
                vals = client.get_ratings(
                    imdb_id, "show" if getattr(item, "type", None) == "Series" else "movie")
            else:
                vals = client.get_ratings(imdb_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s ratings failed for %s: %s", name, getattr(item, "name", item), exc)
            vals = None
        result = vals if isinstance(vals, dict) else None
        _call_memo[name] = result
        return result

    def _fetch(name: str, key: str) -> Optional[float]:
        """Fetch ``key`` from provider ``name`` and normalise to the field scale."""
        vals = _call(name)
        if not vals:
            return None
        raw = vals.get(key)
        if raw is None:
            return None
        return _to_scale(raw, key)

    # jellyfin: from the item's own ratings (already on canonical scale).
    def _jellyfin(key: str) -> Optional[float]:
        if key == "imdb":
            return getattr(item, "community_rating", None)
        if key == "rt_critic":
            return getattr(item, "critic_rating", None)
        return None

    # tmdb: from the fetched details (vote_average is already 0-10).
    def _tmdb(key: str) -> Optional[float]:
        if key != "tmdb" or details is None:
            return None
        v = details.get("vote_average")
        if v is None:
            return None
        try:
            f = float(v)
        except (ValueError, TypeError):
            return None
        return round(f, 1) if f > 0 else None

    def _value_for(prov_name: str, key: str) -> Optional[float]:
        if prov_name == "jellyfin":
            return _jellyfin(key)
        if prov_name == "tmdb":
            return _tmdb(key)
        return _fetch(prov_name, key)

    values: Dict[str, Optional[float]] = {}
    sources_out: Dict[str, Optional[str]] = {}
    for field_name, provider_list in cfg.sources.field_sources.items():
        key = field_name.replace("rating_", "")
        value: Optional[float] = None
        source: Optional[str] = None
        for prov_name in provider_list:
            v = _value_for(prov_name, key)
            if v is not None:
                value = v
                source = prov_name
                break
        values[key] = value
        sources_out[key] = source

    return {"values": values, "sources": sources_out}


# -- per-item plan builders -------------------------------------------------

def _should_write_nfo(lib: Any, path: Path, item_name: str) -> bool:
    """Metadata on, and the NFO is missing or Finmeta's own.

    An NFO Sonarr/Radarr/Jellyfin wrote is theirs: overwriting it only
    starts a nightly tug-of-war (Sonarr rewrites its tvshow.nfo
    every day, Finmeta replaced it every night). Checked on disk -- no API
    call -- and skipping also saves the TMDb details fetch.
    """
    if not lib.metadata.enabled:
        return False
    if nfo_owned_elsewhere(path):
        logger.info("metadata for %s owned by another tool (%s) -- skipped",
                    item_name, path.name)
        return False
    return True


def _shared_movie_folders(items: Sequence[Item], jf: JellyfinClient, mapper: PathMapper,
                          whole_library: bool) -> Dict[str, List[Item]]:
    """Folders with more than one film in them, and those films.

    movie.nfo, poster.jpg and the rest are named after the folder, not the
    film: two films there would overwrite each other's files on every run.
    Several versions of ONE film are fine. ``whole_library`` False: ``items``
    is one title or one page, so the other films are asked for, but only when
    the folder has several videos.
    """
    from finmeta.engine.duplicates import VIDEO_EXTS, is_sample
    by_folder: Dict[str, Dict[str, Item]] = {}

    def add(it: Item) -> Optional[Path]:
        base = _movie_dir(it, mapper) if it.type == "Movie" else None
        if base is not None:
            by_folder.setdefault(str(base), {})[it.id] = it
        return base

    asked: Set[str] = set()
    for it in items:
        base = add(it)
        if whole_library or base is None or not it.parent_id or it.parent_id in asked:
            continue
        try:
            videos = sum(p.suffix.lower() in VIDEO_EXTS and not is_sample(p) for p in base.iterdir())
            if videos > 1:
                asked.add(it.parent_id)
                for other in jf.iter_items(parent_id=it.parent_id, recursive=False,
                                           include_item_types=["Movie"]):
                    add(other)
        except Exception:
            logger.debug("could not look for other films in %s", base, exc_info=True)

    def same_film(a: Item, b: Item) -> bool:
        if a.tmdb_id() and b.tmdb_id():
            return a.tmdb_id() == b.tmdb_id()
        return a.name.casefold() == b.name.casefold()

    mine = {it.id for it in items}
    out: Dict[str, List[Item]] = {}
    for folder, found in by_folder.items():
        first, *rest = found.values()
        if mine & found.keys() and not all(same_film(first, other) for other in rest):
            out[folder] = [first, *rest]
    return out


def _build_movie_plan(
    item: Item, match: MatchResult, cfg: Config, lib: MovieLibrary,
    mapper: PathMapper, tmdb: TmdbClient, jf: JellyfinClient,
    sources: Dict[str, object], language: Optional[str],
    lang_fallback: List[Optional[str]], config_dir: Optional[Path] = None,
    streams: Optional[List[Dict[str, Any]]] = None,
    warnings: Optional[List[Dict[str, object]]] = None,
    trending_index: Optional[Dict[int, int]] = None,
    library_name: Optional[str] = None,
    shared_folders: Iterable[str] = (),
) -> ItemPlan:
    """Build an ItemPlan for a matched movie (no files in ``shared_folders``)."""
    if match.tmdb_id is None:
        return ItemPlan(
            item_id=item.id, item_name=item.name,
            media_type="movie", tmdb_id=None, matched_by=None,
            library=library_name,
        )
    _register_key(item.id, "movie", match.tmdb_id, config_dir)

    files: List[FileWrite] = []
    base = _movie_dir(item, mapper)
    if base is None or str(base) in shared_folders:
        return ItemPlan(
            item_id=item.id, item_name=item.name,
            media_type="movie", tmdb_id=match.tmdb_id,
            matched_by=match.matched_by, library=library_name,
        )

    fields = lib.metadata.fields or DEFAULT_MOVIE_FIELDS
    # Audit A1/B5: the policy a candidate ref (including a stored manual
    # override) must stay inside; see candidate_ref.default_allowed_roots.
    allowed_roots = candidate_ref.default_allowed_roots(cfg, config_dir)

    # TMDb details (needed for the NFO and for the "rating" overlay badge).
    details: Optional[Dict[str, Any]] = None
    overlay_names = _profile_overlay_names(lib, cfg)
    write_nfo = _should_write_nfo(lib, base / "movie.nfo", item.name)
    if write_nfo or "rating" in overlay_names:
        try:
            details = tmdb.movie_details(match.tmdb_id, language=language)
        except Exception as exc:
            logger.warning("TMDb details failed for %s: %s", item.name, exc)

    # K10 rating chain, computed before the artwork loop so the values can
    # feed the overlay renderer's rating badges (see rating_values below).
    computed = compute_ratings(item, details, sources, cfg)
    rating_values = rating_values_from(computed["values"])

    # NFO
    if write_nfo and details is not None:
        try:
            nfo_bytes = movie_nfo(details, match.tmdb_id, fields,
                                  locked=_field_locks(item.id, config_dir),
                                  countries=cfg.age_rating_countries)
            files.append(FileWrite(
                target_path=str(base / "movie.nfo"),
                kind="metadata",
                source_ref="generated",
                content_sha256=nfo_sha256(nfo_bytes),
            ))
        except Exception as exc:
            logger.warning("NFO generation failed for %s: %s", item.name, exc)

    # Artwork
    artwork_kinds: List[str] = []
    art = lib.artwork
    for k in ("poster", "backdrop", "logo", "landscape"):
        if getattr(art, k, False):
            artwork_kinds.append(k)
    if lib.theme_song:
        artwork_kinds.append("theme_song")

    # Gather all ranked candidates, then pick per the selection preset.
    sel = _effective_selection(cfg, lib)
    # K7b: top-10 rank on a trending list with rank_overlay on, if any.
    trending_rank = (trending_index or {}).get(match.tmdb_id)
    # Locked image kinds skip source resolution entirely (no new
    # TMDb/fanart queries) -- the locked ref is used as-is.
    locked = _locked_candidates(item.id, artwork_kinds, config_dir)
    kinds_to_resolve = [k for k in artwork_kinds if k not in locked]
    art_lang, art_fallback = (_artwork_langs(tmdb, "movie", match.tmdb_id, details, language, lang_fallback)
                              if kinds_to_resolve else (language, lang_fallback))
    why: Dict[str, dict] = {}  # 2.4 "explain this title": why each image won
    resolved = _select_artwork(
        sources, cfg.sources.precedence, "movie", match.tmdb_id,
        kinds_to_resolve, language=art_lang, lang_fallback=art_fallback,
        warnings=warnings, item_id=item.id, sel=sel, config_dir=config_dir, why=why,
    )
    resolved.update(locked)
    overridden_kinds = _apply_candidate_overrides(resolved, item.id, artwork_kinds, config_dir)
    why.update({k: {"reason": "locked"} for k in locked})
    why.update({k: {"reason": "override"} for k in overridden_kinds})
    overlay_poster = bool(overlay_names) and not _overlay_skipped(item.id, config_dir)
    hashes = _start_hashes(resolved, {"poster"} if overlay_poster else set(),
                           set(locked) - overridden_kinds, item.id, config_dir, allowed_roots)
    filename_map = {
        "poster": "poster.jpg", "backdrop": "backdrop.jpg",
        "logo": "logo.png", "landscape": "landscape.jpg",
        "theme_song": "theme.mp3",
    }
    for kind, cand in resolved.items():
        fname = filename_map.get(kind, f"{kind}.jpg")
        if kind == "poster" and overlay_poster:
            fw = _overlay_poster(
                item, cand, list(overlay_names), base / fname, jf,
                details, "movie", config_dir, _apply_style_doc(lib, cfg, overlay_names),
                _profile_format_rules(lib, cfg), streams=streams,
                packs_profile=_profile_for(lib, cfg),
                logo_packs=list(getattr(cfg.overlays, "logo_packs", None) or []),
                assets_root=getattr(getattr(cfg.sources, "local", None), "path", None),
                trending_rank=trending_rank,
                is_override=kind in overridden_kinds,
                rating_values=rating_values,
                allowed_roots=allowed_roots,
            )
            if fw is not None:
                if kind in overridden_kinds:
                    fw.meta["overridden"] = True
                fw.meta["why"] = _why(cand, why.get(kind))
                files.append(fw)
            continue
        try:
            sha = hashes[kind].result()
        except Exception as exc:
            logger.warning("content hash failed for %s (%s): %s", item.name, kind, exc)
            continue
        meta: Dict[str, Any] = {"overridden": True} if kind in overridden_kinds else {}
        meta["why"] = _why(cand, why.get(kind))
        if kind in ("poster", "backdrop", "logo", "landscape"):
            meta["lock_ref"] = cand.ref
            meta["lock_sha256"] = sha
        files.append(FileWrite(
            target_path=str(base / fname),
            kind=kind,  # type: ignore[arg-type]
            source_ref=cand.ref,
            content_sha256=sha,
            meta=meta,
        ))

    format_counts = _aggregate_format_counts(files)
    return ItemPlan(
        item_id=item.id, item_name=item.name,
        media_type="movie", tmdb_id=match.tmdb_id,
        matched_by=match.matched_by, files=files, ratings=computed["values"],
        rating_sources=computed["sources"],
        format_counts=format_counts, library=library_name,
    )


def _build_tvshow_plan(
    item: Item, match: MatchResult, cfg: Config, lib: TvLibrary,
    mapper: PathMapper, tmdb: TmdbClient, jf: JellyfinClient,
    sources: Dict[str, object], language: Optional[str],
    lang_fallback: List[Optional[str]], config_dir: Optional[Path] = None,
    streams: Optional[List[Dict[str, Any]]] = None,
    warnings: Optional[List[Dict[str, object]]] = None,
    sonarr_index: Optional[Dict[str, Any]] = None,
    trending_index: Optional[Dict[int, int]] = None,
    library_name: Optional[str] = None,
) -> ItemPlan:
    """Build an ItemPlan for a matched TV series (show-level only)."""
    if match.tmdb_id is None:
        return ItemPlan(
            item_id=item.id, item_name=item.name,
            media_type="tvshow", tmdb_id=None, matched_by=None,
            library=library_name,
        )
    _register_key(item.id, "tvshow", match.tmdb_id, config_dir)

    files: List[FileWrite] = []
    base = _show_dir(item, mapper)
    if base is None:
        return ItemPlan(
            item_id=item.id, item_name=item.name,
            media_type="tvshow", tmdb_id=match.tmdb_id,
            matched_by=match.matched_by, library=library_name,
        )

    fields = lib.metadata.fields or DEFAULT_TV_FIELDS
    # Audit A1/B5: see the identical line in _build_movie_plan.
    allowed_roots = candidate_ref.default_allowed_roots(cfg, config_dir)

    # TMDb details (needed for the NFO, the "rating" overlay badge, and the
    # "network" badge -- TMDb's own `networks` field, TV shows only).
    details: Optional[Dict[str, Any]] = None
    overlay_names = _profile_overlay_names(lib, cfg)
    write_nfo = _should_write_nfo(lib, base / "tvshow.nfo", item.name)
    season_badges = bool(overlay_names) and getattr(lib.artwork, "season_badges", False)
    if write_nfo or season_badges or "rating" in overlay_names or "network" in overlay_names:
        try:
            details = tmdb.tv_details(match.tmdb_id, language=language)
        except Exception as exc:
            logger.warning("TMDb tv_details failed for %s: %s", item.name, exc)

    # K10 rating chain, computed here so the overlay rating badges get real
    # values on apply (see the movie builder).
    computed = compute_ratings(item, details, sources, cfg)
    rating_values = rating_values_from(computed["values"])

    # NFO
    if write_nfo and details is not None:
        try:
            nfo_bytes = tvshow_nfo(details, match.tmdb_id, fields,
                                   locked=_field_locks(item.id, config_dir),
                                   countries=cfg.age_rating_countries)
            files.append(FileWrite(
                target_path=str(base / "tvshow.nfo"),
                kind="metadata",
                source_ref="generated",
                content_sha256=nfo_sha256(nfo_bytes),
            ))
        except Exception as exc:
            logger.warning("tvshow NFO failed for %s: %s", item.name, exc)

    # K7a: TV show status from Sonarr (used by the "status" overlay
    # element below and by status-based collections in _build_api_actions).
    tv_status_obj = _tv_status_for_item(
        item, sonarr_index, config_dir, recent_days=cfg.status_overlay.recent_days,
        date_style=cfg.status_overlay.date_style)

    # Artwork
    artwork_kinds: List[str] = []
    art = lib.artwork
    for k in ("poster", "backdrop", "logo"):
        if getattr(art, k, False):
            artwork_kinds.append(k)
    if lib.theme_song:
        artwork_kinds.append("theme_song")

    sel = _effective_selection(cfg, lib)
    trending_rank = (trending_index or {}).get(match.tmdb_id)
    locked = _locked_candidates(item.id, artwork_kinds, config_dir)
    kinds_to_resolve = [k for k in artwork_kinds if k not in locked]
    art_lang, art_fallback = (_artwork_langs(tmdb, "tv", match.tmdb_id, details, language, lang_fallback)
                              if kinds_to_resolve else (language, lang_fallback))
    why: Dict[str, dict] = {}  # 2.4 "explain this title": why each image won
    resolved = _select_artwork(
        sources, cfg.sources.precedence, "tv", match.tmdb_id,
        kinds_to_resolve, language=art_lang, lang_fallback=art_fallback,
        warnings=warnings, item_id=item.id, sel=sel, config_dir=config_dir, why=why,
    )
    resolved.update(locked)
    overridden_kinds = _apply_candidate_overrides(resolved, item.id, artwork_kinds, config_dir)
    why.update({k: {"reason": "locked"} for k in locked})
    why.update({k: {"reason": "override"} for k in overridden_kinds})
    overlay_poster = bool(overlay_names) and not _overlay_skipped(item.id, config_dir)
    hashes = _start_hashes(resolved, {"poster"} if overlay_poster else set(),
                           set(locked) - overridden_kinds, item.id, config_dir, allowed_roots)
    filename_map = {
        "poster": "poster.jpg", "backdrop": "backdrop.jpg",
        "logo": "logo.png", "theme_song": "theme.mp3",
    }
    overlay_kw: Dict[str, Any] = dict(
        details=details, media_type="tvshow", config_dir=config_dir,
        style_doc=_apply_style_doc(lib, cfg, overlay_names) if overlay_poster else {},
        format_rules=_profile_format_rules(lib, cfg), streams=streams,
        packs_profile=_profile_for(lib, cfg),
        logo_packs=list(getattr(cfg.overlays, "logo_packs", None) or []),
        assets_root=getattr(getattr(cfg.sources, "local", None), "path", None),
        status_label=tv_status_obj.label if tv_status_obj else None,
        status_key=tv_status_obj.status if tv_status_obj else None,
        trending_rank=trending_rank, rating_values=rating_values, allowed_roots=allowed_roots,
    )
    for kind, cand in resolved.items():
        fname = filename_map.get(kind, f"{kind}.jpg")
        if kind == "poster" and overlay_poster:
            fw = _overlay_poster(item, cand, list(overlay_names), base / fname, jf,
                                 is_override=kind in overridden_kinds, **overlay_kw)
            if fw is not None:
                if kind in overridden_kinds:
                    fw.meta["overridden"] = True
                fw.meta["why"] = _why(cand, why.get(kind))
                files.append(fw)
            continue
        try:
            sha = hashes[kind].result()
        except Exception as exc:
            logger.warning("content hash failed for %s (%s): %s", item.name, kind, exc)
            continue
        meta: Dict[str, Any] = {"overridden": True} if kind in overridden_kinds else {}
        meta["why"] = _why(cand, why.get(kind))
        if kind in ("poster", "backdrop", "logo", "landscape"):
            meta["lock_ref"] = cand.ref
            meta["lock_sha256"] = sha
        files.append(FileWrite(
            target_path=str(base / fname),
            kind=kind,  # type: ignore[arg-type]
            source_ref=cand.ref,
            content_sha256=sha,
            meta=meta,
        ))

    season_files = (_season_posters(item, base, jf, config_dir, allowed_roots)
                    if getattr(art, "season_posters", False) else [])
    badge, keep = None, None
    if season_badges and overlay_poster and _still_airing(details):
        badge, keep = _season_badge(
            item, base, jf, tmdb, match.tmdb_id, language, lang_fallback, resolved.get("poster"),
            config_dir, lambda cand, target, ovr: _overlay_poster(
                item, cand, list(overlay_names), target, jf, is_override=ovr,
                kind="season_poster", **overlay_kw))
    if badge is not None:  # the badged poster replaces that season's plain pick
        season_files = [fw for fw in season_files
                        if fw.meta.get("season") != badge.meta["badge_season"]]
        season_files.append(badge)
    files.extend(season_files)
    files.extend(_season_badge_cleanup(
        item, base, keep, jf, tmdb, match.tmdb_id, language, lang_fallback,
        resolved.get("poster"), config_dir, allowed_roots))

    format_counts = _aggregate_format_counts(files)
    return ItemPlan(
        item_id=item.id, item_name=item.name,
        media_type="tvshow", tmdb_id=match.tmdb_id,
        matched_by=match.matched_by, files=files, ratings=computed["values"],
        rating_sources=computed["sources"],
        format_counts=format_counts, library=library_name,
        tv_status=tv_status_obj.status if tv_status_obj else None,
        tv_status_date=tv_status_obj.date if tv_status_obj else None,
    )


SEASON_KIND_PREFIX = "season_poster:"


def season_of_kind(kind: str) -> Optional[int]:
    """Season number in an override/lock key such as ``season_poster:3``."""
    num = kind[len(SEASON_KIND_PREFIX):] if kind.startswith(SEASON_KIND_PREFIX) else ""
    return int(num) if num.isdecimal() else None


def season_poster_stem(number: int) -> str:
    """Jellyfin's own name for a season's poster in the show folder."""
    return "season-specials-poster" if number == 0 else f"season{number:02d}-poster"


def _season_target(base: Path, number: int) -> Path:
    """A season's poster file in the show folder. Jellyfin prefers .png over
    .jpg, so an existing .png has to be the target."""
    stem = season_poster_stem(number)
    target = base / f"{stem}.png"
    return target if target.is_file() else base / f"{stem}.jpg"


def _season_of_file(name: str) -> Optional[int]:
    """Season number of a ``seasonNN-poster``/``season-specials-poster`` file name."""
    if name.lower() in ("season-specials-poster.jpg", "season-specials-poster.png"):
        return 0
    m = re.match(r"season(\d+)-poster\.(jpg|png)$", name, re.IGNORECASE)
    return int(m.group(1)) if m else None


def jellyfin_seasons(jf: JellyfinClient, series_id: str) -> List[Item]:
    """The seasons a series actually has in Jellyfin, specials last."""
    rows = jf.get_items_page(parent_id=series_id, recursive=True,
                             include_item_types=["Season"]).items
    by_number = {r.index_number: r for r in reversed(rows) if r.index_number is not None}
    return sorted(by_number.values(), key=lambda r: (r.index_number == 0, r.index_number))


def _season_posters(item: Item, base: Path, jf: JellyfinClient,
                    config_dir: Optional[Path], allowed_roots: Sequence) -> List[FileWrite]:
    """The season posters the operator picked by hand, written without badges.

    Nothing is chosen automatically: a season without a pick is left alone.
    A pick taken back restores what was there before the first one.
    """
    db = Path(config_dir) / "overrides.db" if config_dir is not None else None
    if db is None or not db.is_file():
        return []
    from finmeta.api.overrides import OverrideStore
    store = OverrideStore(db)
    picks = {season_of_kind(o["kind"]): o["ref"] for o in store.all_for(item.id)}
    locks = {season_of_kind(k): lock for k, lock in store.locks_for_item(item.id).items()}
    out: List[FileWrite] = []
    for number in sorted((picks.keys() | locks.keys()) - {None}):
        target = _season_target(base, number)
        ref, lock = picks.get(number), locks.get(number)
        try:
            if ref:
                known = lock and lock["ref"] == ref and ref.startswith("http")
                sha = str(lock["sha256"]) if known else _content_sha256(ref, allowed_roots=allowed_roots)
                meta = {"season": number, "lock_ref": ref, "lock_sha256": sha}
            else:
                backup = find_original_backup(target, config_dir=config_dir)
                if backup is None:
                    continue
                ref = str(backup)
                sha = hashlib.sha256(backup.read_bytes()).hexdigest()
                meta = {"season": number, "season_reset": True}
        except Exception as exc:
            logger.warning("season %s poster failed for %s: %s", number, item.name, exc)
            continue
        out.append(FileWrite(target_path=str(target), kind="season_poster",
                             source_ref=ref, content_sha256=sha, meta=meta))
    if out:
        try:
            ids = {s.index_number: s.id for s in jellyfin_seasons(jf, item.id)}
        except Exception as exc:
            logger.warning("season lookup failed for %s: %s", item.name, exc)
            ids = {}
        for fw in out:
            if ids.get(fw.meta["season"]):
                fw.meta["refresh_item_id"] = ids[fw.meta["season"]]
    return out


#: TMDb ``status`` values of a show that still gets new episodes.
_AIRING_STATUSES = ("Returning Series", "In Production", "Planned", "Pilot")


def _still_airing(details: Optional[Dict[str, Any]]) -> bool:
    d = details or {}
    return bool(d.get("in_production")) or d.get("status") in _AIRING_STATUSES


def _season_held(item_id: str, config_dir: Optional[Path]) -> set:
    """Seasons with a manual pick or its lock: ``_season_posters`` owns their file."""
    db = Path(config_dir) / "overrides.db" if config_dir is not None else None
    if db is None or not db.is_file():
        return set()
    from finmeta.api.overrides import OverrideStore
    store = OverrideStore(db)
    return ({season_of_kind(o["kind"]) for o in store.all_for(item_id)}
            | {season_of_kind(k) for k in store.locks_for_item(item_id)}) - {None}


def _season_pick(item_id: str, number: int, config_dir: Optional[Path]) -> Optional[str]:
    db = Path(config_dir) / "overrides.db" if config_dir is not None else None
    if db is None or not db.is_file():
        return None
    from finmeta.api.overrides import OverrideStore
    return next((o["ref"] for o in OverrideStore(db).all_for(item_id)
                 if season_of_kind(o["kind"]) == number and o.get("ref")), None)


def _season_base_ref(target: Optional[Path], number: int, tmdb: TmdbClient, tmdb_id: int,
                     language: Optional[str], lang_fallback: List[Optional[str]],
                     series_poster: Optional[Candidate], config_dir: Optional[Path]) -> Optional[str]:
    """The clean image to badge for a season: its own poster file, else TMDb's
    poster for that season, else the series poster's clean candidate."""
    from finmeta.engine.overlay import overlay_mark
    if target is not None and target.is_file():
        if overlay_mark(target) is None:
            return str(target)
        bk = find_original_backup(target, config_dir=config_dir) if config_dir is not None else None
        if bk is not None and overlay_mark(bk) is None:
            return str(target)  # overlay_file_write renders from that original backup (O7)
    try:
        found = tmdb.season_images(tmdb_id, number, language=language,
                                   language_fallback=lang_fallback, kinds=("poster",))
    except Exception as exc:  # TMDb numbers its seasons differently, or lacks this one
        logger.info("no TMDb poster for tv/%s season %s: %s", tmdb_id, number, exc)
        found = []
    if found:
        return found[0].ref
    return series_poster.ref if series_poster is not None else None


def _season_badge(item: Item, base: Path, jf: JellyfinClient, tmdb: TmdbClient, tmdb_id: int,
                  language: Optional[str], lang_fallback: List[Optional[str]],
                  series_poster: Optional[Candidate], config_dir: Optional[Path],
                  render: Callable[[Candidate, Path, bool], Optional[FileWrite]],
                  ) -> Tuple[Optional[FileWrite], Optional[Path]]:
    """Badge the poster of the season a still-airing show is in now
    (``artwork.season_badges``). Returns the FileWrite and its target.

    Why: a newly added episode's card in "Recently added" shows its SEASON's
    poster, not the badged series poster -- jellyfin-web asks for
    ``preferParentPoster`` (the episode's ``ParentPrimaryImageItemId``), Silo
    sends ``season_poster_url``. Only the newest season, so it costs one file
    per airing show instead of one per season (operator, 2026-12-12; badging
    every season was turned down 2026-11-23). ``_season_badge_cleanup`` takes
    the badges off again when the show moves on.
    """
    try:
        seasons = [s for s in jellyfin_seasons(jf, item.id) if s.index_number]
    except Exception as exc:
        logger.warning("season lookup failed for %s: %s", item.name, exc)
        return None, None
    if not seasons:
        return None, None
    season = max(seasons, key=lambda s: s.index_number or 0)
    number = int(season.index_number or 0)
    target = _season_target(base, number)
    pick = _season_pick(item.id, number, config_dir)
    ref = pick or _season_base_ref(target, number, tmdb, tmdb_id, language, lang_fallback,
                                   series_poster, config_dir)
    if not ref:
        return None, target
    cand = Candidate(kind="season_poster", source="tmdb" if ref.startswith("http") else "local",
                     ref=ref, lang=None, score=1.0)
    fw = render(cand, target, bool(pick))
    if fw is not None:
        # No "season" key: that marks a plain pick (lock per season, never rendered).
        fw.meta["badge_season"] = number
        fw.meta["refresh_item_id"] = season.id
    return fw, target


def _season_badge_cleanup(item: Item, base: Path, keep: Optional[Path], jf: JellyfinClient,
                          tmdb: TmdbClient, tmdb_id: int, language: Optional[str],
                          lang_fallback: List[Optional[str]], series_poster: Optional[Candidate],
                          config_dir: Optional[Path], allowed_roots: Sequence) -> List[FileWrite]:
    """Take Finmeta's badges off season posters that no longer get them: an
    older season, an ended show, or ``season_badges`` turned off.

    Puts back the original from before Finmeta's first write. A file Finmeta
    created itself gets its clean base back instead.
    """
    from finmeta.engine.overlay import overlay_mark
    try:
        paths = sorted(p for p in base.iterdir() if _season_of_file(p.name) is not None)
    except OSError:
        return []
    held: Optional[set] = None
    out: List[FileWrite] = []
    for path in paths:
        if path == keep or not path.is_file() or overlay_mark(path) is None:
            continue
        number = int(_season_of_file(path.name) or 0)
        held = _season_held(item.id, config_dir) if held is None else held
        if number in held:
            continue
        bk = find_original_backup(path, config_dir=config_dir) if config_dir is not None else None
        try:
            if bk is not None and overlay_mark(bk) is None:
                ref, sha = str(bk), hashlib.sha256(bk.read_bytes()).hexdigest()
            else:
                # shortcut: the executor cannot delete a file, so one Finmeta created
                # gets its clean base back; add a delete status if that ever matters.
                ref = _season_base_ref(None, number, tmdb, tmdb_id, language,
                                       lang_fallback, series_poster, config_dir)
                if not ref:
                    continue
                sha = _content_sha256(ref, allowed_roots=allowed_roots)
        except Exception as exc:
            logger.warning("season %s badge removal failed for %s: %s", number, item.name, exc)
            continue
        out.append(FileWrite(target_path=str(path), kind="season_poster", source_ref=ref,
                             content_sha256=sha, meta={"season": number, "badge_restore": True}))
    if out:
        try:
            ids = {s.index_number: s.id for s in jellyfin_seasons(jf, item.id)}
        except Exception as exc:
            logger.warning("season lookup failed for %s: %s", item.name, exc)
            ids = {}
        for fw in out:
            if ids.get(fw.meta["season"]):
                fw.meta["refresh_item_id"] = ids[fw.meta["season"]]
    return out


def _tv_status_for_item(
    item: Item, sonarr_index: Optional[Dict[str, Any]], config_dir: Optional[Path],
    *, recent_days: int = 14, date_style: str = "relative",
) -> Optional[TvStatus]:
    """K7a: compute this show's TvStatus, or None (no match / no Sonarr
    configured / any failure). Best-effort -- status is a nice-to-have
    overlay element, never worth failing a plan build over."""
    if not sonarr_index:
        return None
    tvdb_id = (item.provider_ids or {}).get("Tvdb")
    if not tvdb_id:
        return None
    entry = sonarr_index.get(str(tvdb_id))
    if entry is None:
        return None
    client, series_row = entry
    try:
        from finmeta.engine.tv_status import compute_tv_status
        episodes = client.episodes(series_row["id"])
        return compute_tv_status(series_row, episodes, recent_days=recent_days, date_style=date_style)
    except Exception as exc:
        logger.warning("Sonarr status lookup failed for %s: %s", item.name, exc)
        return None


# {(url, api key): (time.monotonic(), rows)} -- see build_sonarr_index(max_age=).
_SONARR_ROWS: Dict[Tuple[str, str], Tuple[float, List[Dict[str, Any]]]] = {}
SONARR_ROWS_TTL = 300.0
_SONARR_LOCK = threading.Lock()


def _close_sonarr_clients(index: Dict[str, Any]) -> None:
    for client in {id(c): c for c, _ in index.values()}.values():
        try:
            client.close()
        except Exception:  # noqa: S110 -- best-effort connection close, nothing to act on
            pass


def build_sonarr_index(cfg: Config, secrets, *, max_age: float = 0.0,
                       need: Optional[str] = None, failed: Optional[List[str]] = None) -> Dict[str, Any]:
    """One {tvdbId (str): (SonarrClient, series_row)} index across every
    enabled Sonarr instance with a resolvable API key, built once per plan
    build since GET /api/v3/series returns everything in one call.
    ``secrets`` is anything with ``.get(name) -> Optional[str]``; ``None``
    means no Sonarr lookups (status overlays/collections produce nothing).

    The caller closes every client in the returned index (see ``build_plan``).

    ``max_age`` (seconds) lets an interactive caller (one opened title, the
    overlay preview) reuse a recent series list: that call takes 2-4 s on a
    large Sonarr and ``?tvdbId=`` is no faster. ``need`` is a tvdbId that must
    be found; a reused list without it (a show added since) is fetched again.
    ``failed`` collects the names of the instances that did not answer.
    """
    index: Dict[str, Any] = {}
    reused = False
    if secrets is None:
        return index
    from finmeta.arr.sonarr import SonarrClient
    for inst in cfg.media_apps.sonarr:
        if not inst.enabled:
            continue
        key = secrets.get(inst.api_key)
        if not key:
            continue
        try:
            client = SonarrClient(inst.url, api_key=key, timeout=inst.timeout,
                                  verify_ssl=inst.verify_ssl)
            # An interactive caller waits for a fetch already under way
            # (warm_sonarr) instead of starting a second one.
            with _SONARR_LOCK if max_age else nullcontext():
                cached = _SONARR_ROWS.get((inst.url, key))
                if cached is not None and time.monotonic() - cached[0] < max_age:
                    rows = cached[1]
                    reused = True
                else:
                    rows = client.series()
                    _SONARR_ROWS[(inst.url, key)] = (time.monotonic(), rows)
            for row in rows:
                tvdb_id = row.get("tvdbId")
                if tvdb_id:
                    index.setdefault(str(tvdb_id), (client, row))
        except Exception as exc:
            logger.warning("Sonarr instance %r unreachable for status lookups: %s", inst.name, exc)
            if failed is not None:
                failed.append(inst.name)
    if reused and need and need not in index:
        _close_sonarr_clients(index)
        return build_sonarr_index(cfg, secrets)
    return index


def warm_sonarr(cfg: Config, secrets) -> None:
    """Fetch Sonarr's series list in the background (opening a TV library), so
    the first title clicked there does not wait for it."""
    def _run() -> None:
        _close_sonarr_clients(build_sonarr_index(cfg, secrets, max_age=SONARR_ROWS_TTL))

    if any(inst.enabled for inst in cfg.media_apps.sonarr):
        threading.Thread(target=_run, name="warm-sonarr", daemon=True).start()


def build_trending_data(cfg: Config, secrets):
    """K7b: fetch every configured MDBList trending list once per plan build.

    Returns ``[(TrendingListConfig, [MdblistListItem])]``, for
    ``_build_api_actions`` and ``trending_ranks``.

    Best-effort per list: a failed fetch is logged and contributes nothing.
    ``secrets`` as in ``build_sonarr_index``; ``None`` or no saved key ->
    empty.
    """
    fetched: List[Any] = []
    if secrets is None or not cfg.trending.lists:
        return fetched
    if not cfg.sources.mdblist.enabled:
        return fetched
    api_key = secrets.get("mdblist_key")
    if not api_key:
        return fetched
    from finmeta.sources.mdblist_lists import fetch_list_items
    for lst in cfg.trending.lists:
        if not lst.url or not lst.url.strip():
            continue
        try:
            items = fetch_list_items(lst.url, api_key, limit=lst.limit)
        except Exception as exc:
            logger.warning("trending list fetch failed (%r): %s", lst.url, exc)
            continue
        fetched.append((lst, items))
    return fetched


def _rows_for(items: Iterable[Any], media_type: str) -> List[Any]:
    """The rows of an MDBList list that can be a ``media_type`` ("movie" |
    "tvshow"): on TMDb a movie and a show can have the same id."""
    kind = "movie" if media_type == "movie" else "show"
    return [it for it in items if it.tmdb_id and it.media_type in (kind, None)]


def trending_ranks(fetched: List[Any], media_type: str) -> Dict[int, int]:
    """``{tmdb_id: rank}`` of the top 10 on every list with ``rank_overlay`` on
    (the first list in config order wins an id); feeds ``trending_rank``."""
    ranks: Dict[int, int] = {}
    for lst, items in fetched:
        for it in _rows_for(items, media_type) if lst.rank_overlay else ():
            if it.rank <= 10:
                ranks.setdefault(it.tmdb_id, it.rank)
    return ranks


def fetch_seasonal_mdblist_items(cfg: Config, secrets) -> List[Any]:
    """Fetch the MDBList URL the Christmas holiday in SEASONAL_CALENDAR uses
    (same prerequisites as build_trending_data). Skipped outside Christmas's
    window and when Adaptive Seasonal Collections is off, so no network work
    the rest of the year.
    """
    from finmeta.engine.collection_presets import SEASONAL_CALENDAR, is_holiday_active_now

    if "adaptive_seasonal" not in cfg.collection_presets:
        return []
    christmas = next(h for h in SEASONAL_CALENDAR if h.id == "christmas")
    if not is_holiday_active_now(christmas):
        return []
    if secrets is None or not cfg.sources.mdblist.enabled:
        return []
    api_key = secrets.get("mdblist_key")
    if not api_key:
        return []
    from finmeta.sources.mdblist_lists import fetch_list_items
    try:
        return fetch_list_items(christmas.mdblist_url, api_key)  # all rows: 641 on 2026-12-03
    except Exception as exc:
        logger.warning("seasonal mdblist fetch failed (%r): %s", christmas.mdblist_url, exc)
        return []


def _effective_selection(cfg: Config, lib_cfg):
    """Global artwork_selection + per-library override."""
    return effective_selection(
        cfg.artwork_selection.model_dump(),
        (lib_cfg.artwork_selection.model_dump()
         if getattr(lib_cfg, "artwork_selection", None) else None),
    )


def _artwork_langs(tmdb, media_type, tmdb_id, details, language, lang_fallback):
    """(language, fallback) for artwork ranking: the title's own original language
    first, then the configured language + fallbacks. A Swedish show gets Swedish
    art before English without the operator configuring anything per title."""
    if details is None:
        try:
            fetch = tmdb.movie_details if media_type == "movie" else tmdb.tv_details
            details = fetch(tmdb_id, language=language)  # same cache key as the NFO fetch
        except Exception as exc:
            logger.debug("original_language lookup failed for tmdb %s: %s", tmdb_id, exc)
            details = None
    orig = details.get("original_language") if isinstance(details, dict) else None
    if not orig:
        return language, lang_fallback
    return orig, [language, *(lang_fallback or [])]


def _select_artwork(sources, precedence, media_type, tmdb_id, kinds, *,
                    language=None, lang_fallback=None, warnings=None,
                    item_id: str = "", sel: Optional[dict] = None,
                    config_dir=None, why: Optional[Dict[str, dict]] = None) -> Dict[str, Any]:
    """Gather all ranked candidates per kind and pick one via the
    configured preset (best_rated default; random_top_n deterministic).
    ``why`` (2.4) receives, per kind, the preset and the winner's rank."""
    from finmeta.api.overrides import OverrideStore  # noqa: F401  (counter may be absent)
    sel = sel or {"preset": "best_rated", "top_n": 3}
    by_kind = collect_candidates(
        sources, precedence, media_type, tmdb_id, kinds,
        language=language, lang_fallback=lang_fallback, warnings=warnings,
    )
    reshuffles = _reshuffle_counts(item_id, config_dir)
    out: Dict[str, Any] = {}
    for kind, ranked in by_kind.items():
        if not ranked:
            continue
        cand = select_candidate(
            ranked, preset=sel["preset"], top_n=sel["top_n"],
            item_id=item_id, kind=kind,
            reshuffle_count=reshuffles.get(kind, 0),
            prefs=[language, *(lang_fallback or [])] if language else list(lang_fallback or []) or None,
        )
        if cand is not None:
            out[kind] = cand
            if why is not None:
                why[kind] = {"reason": sel["preset"], "rank": ranked.index(cand) + 1,
                             "of": len(ranked), "reshuffles": reshuffles.get(kind, 0)}
                if sel["preset"] == "random_top_n":
                    why[kind]["top_n"] = sel["top_n"]
    return out


def _why(cand: Any, reason: Optional[dict]) -> Dict[str, Any]:
    """2.4 "explain this title": the winning candidate plus why it won (plan meta)."""
    out: Dict[str, Any] = {"source": cand.source, "lang": cand.lang,
                           "width": cand.width, "height": cand.height, "score": cand.score}
    out.update(reason or {})
    return out


def _overlay_skipped(item_id: str, config_dir=None) -> bool:
    """Has the user skipped the 'overlay' kind for this item (skip-kinds API)?

    False on any failure or missing store. Checked at build time, not as a
    post-filter like other skip kinds: the overlay is baked into the poster's
    bytes, so skipping it means building a plain poster instead.
    """
    try:
        if config_dir is None:
            return False
        from pathlib import Path as _P
        db = _P(config_dir) / "overrides.db"
        if not db.is_file():
            return False
        from finmeta.api.overrides import OverrideStore
        return "overlay" in OverrideStore(db).skipped_kinds(item_id)
    except Exception:
        return False


def _apply_candidate_overrides(resolved: Dict[str, Any], item_id: str,
                               kinds: List[str], config_dir=None) -> set:
    """Fold any stored manual candidate override into ``resolved`` BEFORE
    files are built, so an overridden poster still goes through the overlay
    compositor like an auto-selected one. Returns the set of overridden kinds
    (callers mark ``meta["overridden"]`` so ``api.overrides.apply_overrides``
    leaves those FileWrites alone). Best-effort: any failure leaves
    ``resolved`` untouched.
    """
    overridden: set = set()
    try:
        if config_dir is None:
            return overridden
        from pathlib import Path as _P
        db = _P(config_dir) / "overrides.db"
        if not db.is_file():
            return overridden
        from finmeta.api.overrides import OverrideStore
        store = OverrideStore(db)
        for kind in kinds:
            ov = store.get(item_id, kind)
            if ov and ov.get("ref"):
                # Candidate.source is Literal["tmdb","fanart","local"]; an
                # override's stored source may be absent/other -- "tmdb" is
                # just provenance here, never used to decide how to fetch
                # cand.ref (that's always a plain URL/path read).
                src = ov.get("source")
                if src not in ("tmdb", "fanart", "local", "folder"):
                    src = "tmdb"
                resolved[kind] = Candidate(
                    kind=kind, source=src,
                    ref=ov["ref"], lang=None, width=None, height=None, score=0.0,
                )
                overridden.add(kind)
    except Exception:
        logger.debug("_apply_candidate_overrides: overrides.db read failed for item %s, "
                     "proceeding without overrides", item_id, exc_info=True)
    return overridden


def _locked_candidates(item_id: str, kinds: List[str], config_dir=None) -> Dict[str, Candidate]:
    """Pre-resolved candidates for kinds already locked (the first successful
    apply locks what was picked -- ``OverrideStore.set_lock``).

    Callers pass the result's keys to ``_select_artwork`` as kinds to SKIP:
    that is the "no new downloads" guarantee for a locked item+kind. Only a
    manual override (folded in later by ``_apply_candidate_overrides``) or an
    explicit re-pick (clears the lock) changes it. Best-effort: returns {} on
    any failure/missing store.
    """
    out: Dict[str, Candidate] = {}
    try:
        if config_dir is None:
            return out
        from pathlib import Path as _P
        db = _P(config_dir) / "overrides.db"
        if not db.is_file():
            return out
        from finmeta.api.overrides import OverrideStore
        store = OverrideStore(db)
        for kind in kinds:
            lock = store.get_lock(item_id, kind)
            if lock and lock.get("ref"):
                out[kind] = Candidate(
                    kind=kind, source="tmdb",
                    ref=str(lock["ref"]), lang=None, width=None, height=None, score=0.0,
                )
    except Exception:
        logger.debug("_locked_candidates: overrides.db read failed for item %s, "
                     "proceeding without locks", item_id, exc_info=True)
    return out


def _field_locks(item_id: str, config_dir=None) -> Dict[str, Any]:
    """2.4 metadata field locks (lazy import: engine must not import api at load)."""
    from finmeta.api.overrides import field_locks_for
    return field_locks_for(config_dir, item_id)


def _register_key(item_id: str, media_type: str, tmdb_id: Optional[int], config_dir=None) -> None:
    """Tie this server id to its title's TMDb key before any state lookup, so
    locks and picks survive the server handing out a new id (best-effort)."""
    try:
        db = Path(config_dir) / "overrides.db" if config_dir is not None else None
        if db is None or not db.is_file():
            return
        from finmeta.api.overrides import OverrideStore
        OverrideStore(db).register(item_id, media_type, tmdb_id)
    except Exception:
        logger.warning("stable key register failed for item %s", item_id, exc_info=True)


def _lock_sha256(item_id: str, kind: str, config_dir=None) -> Optional[str]:
    """SHA-256 of the clean base locked for item+kind, or None (best-effort)."""
    try:
        db = Path(config_dir) / "overrides.db" if config_dir is not None else None
        if db is None or not db.is_file():
            return None
        from finmeta.api.overrides import OverrideStore
        lock = OverrideStore(db).get_lock(item_id, kind)
        return str(lock["sha256"]) if lock and lock.get("sha256") else None
    except Exception:
        return None


def _reshuffle_counts(item_id: str, config_dir=None) -> Dict[str, int]:
    """Per-kind reshuffle counters from overrides.db (best effort).

    Reads the same overrides.db the API uses; returns {} when it is absent
    (e.g. CLI use or tests without a config dir), which keeps selection
    deterministic with counter 0.
    """
    try:
        if config_dir is None:
            return {}
        from pathlib import Path as _P
        db = _P(config_dir) / "overrides.db"
        if not db.is_file():
            return {}
        from finmeta.api.overrides import OverrideStore
        return OverrideStore(db).reshuffle_counts(item_id)
    except Exception:
        return {}


# -- top-level plan builder -------------------------------------------------



def _resolve_item_library(item: Item, jf: JellyfinClient, cfg: Config):
    """Find the library config that actually owns ``item``.

    Matches ``item.path`` against each Jellyfin library's configured
    ``locations`` (longest matching prefix wins, for nested locations).
    Returns ``(name, lib_cfg)``, or ``(None, None)`` when ``item.path`` is
    set but matches no configured library's locations (the caller must
    treat that as "couldn't resolve", never substitute an unrelated
    library). Falls back to the first configured library only when the item
    has no path at all (e.g. some test/mocked items).

    Path prefixes, not the parent_id chain: Jellyfin can insert an extra,
    differently-ID'd folder node above a library's items, so ancestor ids
    never match the VirtualFolders ItemId for some TV libraries.
    """
    if item.path:
        best_name: Optional[str] = None
        best_cfg = None
        best_len = -1
        for lib in jf.get_libraries():
            lc = cfg.libraries.get(lib.name)
            if lc is None:
                continue
            for loc in lib.locations:
                loc_norm = loc.rstrip("/")
                if item.path == loc_norm or item.path.startswith(loc_norm + "/"):
                    if len(loc_norm) > best_len:
                        best_name, best_cfg, best_len = lib.name, lc, len(loc_norm)
        if best_cfg is not None:
            return best_name, best_cfg
        # A real path matching no library's Locations (e.g. symlinked or
        # multi-mount libraries): never borrow an unrelated library's settings;
        # the caller treats (None, None) as "couldn't resolve".
        return None, None
    if cfg.libraries:
        fallback_name = list(cfg.libraries)[0]
        return fallback_name, cfg.libraries[fallback_name]
    raise ValueError("no library config found")


def _profile_for(lib_cfg, cfg: Config) -> Optional[dict]:
    """The named overlay profile dict for a library config (None when unset)."""
    name = getattr(lib_cfg, "overlay_profile", None)
    if not name:
        return None
    return (cfg.overlays.profiles or {}).get(name)


def _profile_overlay_names(lib_cfg, cfg: Config) -> List[str]:
    """Overlay element list for a library (K8/D2).

    No profile -> the library's own `overlays` list (v1 behavior preserved).
    Profile set -> its `elements` when present, else the library's `overlays`
    list. A profile named `none`-style empty elements disables overlays."""
    prof = _profile_for(lib_cfg, cfg)
    if prof is None:
        return list(getattr(lib_cfg, "overlays", []) or [])
    els = prof.get("elements")
    if els is not None:
        return [str(e) for e in els]
    return list(getattr(lib_cfg, "overlays", []) or [])


def _profile_style(lib_cfg, cfg: Config):
    """Style doc for a library's items: profile `style` merged over the global
    overlays.style (or just the global style when no profile/style override)."""
    base = cfg.overlays.style
    prof = _profile_for(lib_cfg, cfg)
    if not prof or "style" not in prof:
        return base
    from pydantic import TypeAdapter
    try:
        # The Overlays editor saves the richer OverlayStyleDoc shape; this
        # coarse engine.overlay style only knows position/margin/font_size/bg/
        # fg/radius. Translate what maps 1:1 and drop the rest rather than fail
        # validation and lose the whole style. The real apply renderer uses
        # ``_apply_style_doc`` instead, which keeps per-element overrides.
        raw = dict(prof.get("style") or {})
        if "base_position" in raw and "position" not in raw:
            raw["position"] = raw.pop("base_position")
        raw.pop("elements", None)
        raw.pop("ribbon_text", None)
        # status_colors is OverlayStyleDoc-only too (the editor always saves
        # it, even as {}); left in, validation fails and the profile's style is lost.
        raw.pop("status_colors", None)
        merged = dict(base.model_dump())
        merged.update(raw)
        return TypeAdapter(type(base)).validate_python(merged)
    except Exception as exc:
        logger.warning("library profile style invalid (%s); using global style", exc)
        return base


def _profile_style_doc(lib_cfg, cfg: Config) -> dict:
    """Full per-element style document (OverlayStyleDoc shape) for a library's
    profile: the global ``overlays.style`` fields translated into doc keys
    (``position`` -> ``base_position``, ``status_colors`` included),
    with the profile's own ``style`` document -- ``elements``/``ribbon_text``
    included -- merged on top when present. Unlike ``_profile_style`` above,
    this does NOT drop per-element layout; it's for the real apply renderer
    (``engine.overlay_render``), which understands the full document."""
    base = cfg.overlays.style.model_dump()
    doc: Dict[str, Any] = {}
    for k, v in base.items():
        if v is not None:
            doc["base_position" if k == "position" else k] = v
    prof = _profile_for(lib_cfg, cfg)
    if prof and "style" in prof:
        doc.update(dict(prof.get("style") or {}))
    return doc


def _apply_style_doc(lib_cfg, cfg: Config, overlay_names: Sequence[str]) -> dict:
    """Style document for a real apply render of one library's posters.

    Starts from ``_profile_style_doc`` (per-element offset/radius/colour/
    status_colors), but forces each element's ``enabled`` flag to match
    ``overlay_names`` (``_profile_overlay_names``), not the document's own
    flags: the style decides HOW an element looks, never WHICH elements render.
    """
    doc = _profile_style_doc(lib_cfg, cfg)
    elements = dict(doc.get("elements") or {})
    names = set(overlay_names)
    for key in ELEMENT_KEYS:
        el = dict(elements.get(key) or {})
        el["enabled"] = key in names
        elements[key] = el
    doc["elements"] = elements
    return doc


def _profile_format_rules(lib_cfg, cfg: Config) -> Optional[Dict[str, list]]:
    """Per-category K9 rules for a library: profile `format_rules` merged over
    the global overlays.format_rules; None means built-in defaults."""
    prof = _profile_for(lib_cfg, cfg)
    if not prof or "format_rules" not in prof:
        return cfg.overlays.format_rules or None
    out: Dict[str, list] = {k: [dict(r) for r in v] for k, v in (cfg.overlays.format_rules or {}).items()}
    for cat, rules in (prof.get("format_rules") or {}).items():
        out[cat] = [dict(r) for r in rules]
    return out or None


def _sorted_for_playlist(items: List[ItemPlan], sort: str,
                         details: Dict[tuple, Dict[str, Any]]) -> List[ItemPlan]:
    """Playlist order; an unknown ``sort`` means best rated first."""
    def of(ip: ItemPlan) -> Dict[str, Any]:
        return details.get((ip.media_type, ip.tmdb_id), {})
    if sort == "title":
        return sorted(items, key=lambda ip: ip.item_name.casefold())
    if sort in ("year_desc", "year_asc"):
        return sorted(items, key=lambda ip: of(ip).get("release_date") or "",
                      reverse=sort == "year_desc")
    return sorted(items, key=lambda ip: of(ip).get("vote_average") or 0,
                  reverse=sort != "rating_asc")


def _build_api_actions(
    cfg: Config,
    plan_items: List[ItemPlan],
    tmdb: TmdbClient,
    language: Optional[str],
    library_name: Optional[str] = None,
    trending_fetched: Optional[List[Any]] = None,
    seasonal_mdblist_fetched: Optional[List[Any]] = None,
    managed_names: Optional[Set[str]] = None,
    items_complete: bool = True,
    sonarr_complete: bool = True,
) -> List[ApiAction]:
    """Build ApiActions from config collections + playlists (O1).

    For ``list`` collections: match by explicit TMDb IDs.
    For ``filter`` collections/playlists: every rule set must match.
    ``tmdb_collection`` is skipped (the franchises preset covers it).
    ``trending_fetched`` (K7b) is ``build_trending_data``'s second
    return value: ``[(TrendingListConfig, [MdblistListItem])]``.
    ``seasonal_mdblist_fetched`` is ``fetch_seasonal_mdblist_items``'s
    return value: ``[MdblistListItem]`` for the Christmas holiday's MDBList
    source, or ``[]`` when not applicable.
    ``managed_names`` are the names of the Jellyfin collections Finmeta owns
    (``_managed_collection_names``); a preset unticked since is deleted.
    ``items_complete`` / ``sonarr_complete`` False: titles, or their Sonarr
    status, are missing from ``plan_items`` because a server did not answer.
    Nothing is removed from a collection on that.
    """
    from finmeta.config.models import (
        Filter, FilterCollection, ListCollection, TmdbCollection,
    )

    actions: List[ApiAction] = []
    # Preset ids as configured, old ids mapped to the preset that took them over.
    active = list(dict.fromkeys(PRESET_ALIASES.get(p, p) for p in cfg.collection_presets))

    # Pre-fetch TMDb details for filter matching (reuses cache).
    # Keyed by (media_type, tmdb_id): a movie and a show can share a TMDb id.
    details_cache: Dict[tuple, Dict[str, Any]] = {}
    # A failed lookup reads as "no genres/rating/studio": syncing on that would
    # empty or delete collections, so detail-based syncs are skipped this run.
    details_failed = False
    for ip in plan_items:
        if ip.tmdb_id is None or (ip.media_type, ip.tmdb_id) in details_cache:
            continue
        try:
            if ip.media_type == "movie":
                details_cache[(ip.media_type, ip.tmdb_id)] = tmdb.movie_details(ip.tmdb_id, language=language)
            else:
                details_cache[(ip.media_type, ip.tmdb_id)] = tmdb.tv_details(ip.tmdb_id, language=language)
        except Exception:
            details_failed = True
            logger.debug("collection filter: TMDb details fetch failed for tmdb_id=%s",
                         ip.tmdb_id, exc_info=True)
    if details_failed:
        logger.warning("TMDb details lookups failed: collections that depend on them "
                       "are left as they are this run")
    details_failed = details_failed or not items_complete

    # Same rule for the cast/crew lookups, but per collection: only the ones
    # that ask for people depend on them.
    people_failed = False

    def _any_of(wanted: Optional[List[str]], have: Iterable[Any]) -> bool:
        if not wanted:
            return True
        return bool({w.strip().lower() for w in wanted} & {str(h or "").lower() for h in have})

    def _matches(details: Dict[str, Any], flt, ip: Optional[ItemPlan] = None) -> bool:
        nonlocal people_failed
        if flt is None:
            return True
        if flt.year_from is not None or flt.year_to is not None:
            date_str = details.get("release_date") or details.get("first_air_date") or ""
            if not date_str:
                return False
            year = int(date_str[:4])
            if flt.year_from is not None and year < flt.year_from:
                return False
            if flt.year_to is not None and year > flt.year_to:
                return False
        if flt.min_rating is not None:
            if (details.get("vote_average") or 0) < flt.min_rating:
                return False
        for wanted, key in ((flt.genres, "genres"), (flt.studios, "production_companies"),
                            (flt.networks, "networks")):
            if not _any_of(wanted, (x.get("name") for x in details.get(key) or [])):
                return False
        if (flt.actors or flt.directors) and ip is not None:  # last: costs a request per title
            try:
                people = tmdb.people(ip.media_type, ip.tmdb_id)
            except Exception:
                people_failed = True
                logger.debug("cast lookup failed for tmdb_id=%s", ip.tmdb_id, exc_info=True)
                return False
            creators = [c.get("name") for c in details.get("created_by") or []]
            return (_any_of(flt.actors, people["cast"])
                    and _any_of(flt.directors, [*people["directors"], *creators]))
        return True

    def _select(items: Iterable[ItemPlan], flt, what: str) -> Optional[List[ItemPlan]]:
        """The items a rule picks, or None when a lookup it needs failed."""
        nonlocal people_failed
        people_failed = False
        picked = [ip for ip in items if ip.tmdb_id is not None and _matches(
            details_cache.get((ip.media_type, ip.tmdb_id), {}), flt, ip)]
        if people_failed:
            logger.warning("TMDb cast lookups failed: %s is left as it is this run", what)
            return None
        return picked

    # Collections. Membership is only fully reconciled ("sync": also removes
    # members, deletes when empty) on a full all-libraries run with
    # sync_mode=sync -- a scoped run (one library page, one item) only sees a
    # subset of the library, so it stays additive ("create") there.
    full_sync = library_name is None and cfg.sync_mode == "sync" and not details_failed
    for coll in cfg.collections:
        if library_name and coll.library != library_name:
            continue
        lib = cfg.libraries.get(coll.library)
        if lib is None or not getattr(lib, "enabled", False):
            continue  # disabled library: its items aren't in plan_items, don't empty the collection
        # On a full run plan_items spans every library; scoped runs carry
        # library=None on older/hand-built ItemPlans, so only filter when set.
        lib_items = [ip for ip in plan_items if ip.library in (None, coll.library)]
        add_ids: List[str] = []
        if isinstance(coll, ListCollection):
            for ip in lib_items:
                if ip.tmdb_id in coll.tmdb_ids:
                    add_ids.append(ip.item_id)
        elif isinstance(coll, FilterCollection):
            picked = _select(lib_items, coll.filter, f"collection {coll.name!r}")
            if picked is None:
                continue
            add_ids = [ip.item_id for ip in picked]
        elif isinstance(coll, TmdbCollection):
            continue  # v1: skip
        if full_sync:
            actions.append(ApiAction(
                action="sync", kind="collection",
                name=coll.name, add_ids=add_ids,
            ))
        elif add_ids:
            actions.append(ApiAction(
                action="create", kind="collection",
                name=coll.name, add_ids=add_ids,
            ))

    # Playlists: the best N of a whole library, so only on an all-libraries run
    # (a scoped run sees a part of it). Movies only: a server turns a show added
    # to a playlist into all of its episodes.
    for pl in cfg.playlists if library_name is None and not details_failed else []:
        lib = cfg.libraries.get(pl.library)
        if lib is None or lib.type != "movies" or not getattr(lib, "enabled", False):
            continue
        picked = _select((ip for ip in plan_items if ip.library in (None, pl.library)),
                         pl.filter, f"playlist {pl.name!r}")
        if picked is None:
            continue
        actions.append(ApiAction(
            action="sync" if cfg.sync_mode == "sync" else "create", kind="playlist",
            name=pl.name, user=pl.user,
            add_ids=[ip.item_id for ip in _sorted_for_playlist(picked, pl.sort, details_cache)[: pl.limit]]))

    # K7a: optional per-status collections (e.g. "New Season Soon").
    # Named from the status KEY (title-cased), not STATUS_LABELS -- those are
    # the terse overlay-badge text (e.g. "NEW SEASON", date on the badge
    # itself), not a good collection name on their own.
    if cfg.status_overlay.create_collections:
        by_status: Dict[str, List[str]] = {}
        for ip in plan_items:
            if ip.media_type == "tvshow" and ip.tv_status:
                by_status.setdefault(ip.tv_status, []).append(ip.item_id)
        status_sync = full_sync and sonarr_complete and bool(by_status)
        for status in STATUS_LABELS:
            add_ids = by_status.get(status, [])
            name = cfg.status_overlay.collection_names.get(status) or status.replace("_", " ").title()
            # No show has this status any more: empty the collection Finmeta made for it.
            if add_ids or (status_sync and name in (managed_names or ())):
                actions.append(ApiAction(
                    action="sync" if status_sync else "create", kind="collection",
                    name=name, add_ids=add_ids,
                ))

    # K7b: trending collections. Each list's titles are matched against
    # plan_items (movies AND shows); titles not in a managed library are
    # not matched (K7b is library-only). A list that could not be read, or came
    # back empty, removes nothing from its collection.
    read = [lst for lst, items in (trending_fetched or []) if items]
    for lst, items in (trending_fetched or []):
        wanted = {(kind, it.tmdb_id) for kind in ("movie", "tvshow") for it in _rows_for(items, kind)}
        add_ids = [ip.item_id for ip in plan_items if (ip.media_type, ip.tmdb_id) in wanted]
        list_sync = full_sync and all(
            other in read for other in cfg.trending.lists
            if other.collection_name == lst.collection_name and (other.url or "").strip())
        if add_ids or (list_sync and lst.collection_name in (managed_names or ())):
            actions.append(ApiAction(
                action="sync" if list_sync else "create", kind="collection",
                name=lst.collection_name, add_ids=add_ids,
            ))

    # Preset collections (chart + adaptive seasonal calendar), full
    # all-libraries runs only: a scoped run sees a subset of items, and the
    # executor's membership sync would wrongly remove the rest.
    if library_name is None:
        # Chart presets: always-on, one collection per configured id.
        for preset_id in active:
            preset = KNOWN_PRESETS.get(preset_id)
            if preset is None or preset.kind != "chart":
                continue  # stale/unknown id, or handled by the seasonal block below
            if details_failed:
                continue  # TMDb lookups failed: leave the collection as it is
            media_type = "movie" if preset.library_type == "movies" else "tvshow"
            candidates = [ip for ip in plan_items if ip.media_type == media_type]
            flt = Filter(min_rating=preset.min_rating) if preset.min_rating else None
            scored = []
            for ip in candidates:
                if ip.tmdb_id is None:
                    continue
                details = details_cache.get((ip.media_type, ip.tmdb_id), {})
                if not _matches(details, flt):
                    continue
                scored.append((ip.item_id, details.get(preset.sort_by) or 0))
            scored.sort(key=lambda x: x[1], reverse=True)
            add_ids = [iid for iid, _ in scored[: preset.limit]]
            # "sync" (not "create"): executed via the dedicated branch in
            # _apply_api_action, which reconciles membership and deletes the
            # Jellyfin collection outright if add_ids ever ends up empty --
            # appended even when add_ids is empty so the executor sees that.
            actions.append(ApiAction(
                action="sync", kind="collection",
                name=preset.label, add_ids=add_ids,
            ))

        # Studio presets: titles whose own TMDb details list one of the
        # preset's production companies (movies and shows).
        for preset_id in active:
            preset = KNOWN_PRESETS.get(preset_id)
            if preset is None or preset.kind != "studio":
                continue
            if details_failed:
                continue  # TMDb lookups failed: leave the collection as it is
            wanted_cos = set(preset.company_ids)
            add_ids = [
                ip.item_id for ip in plan_items
                if ip.tmdb_id is not None and wanted_cos & {
                    c.get("id") for c in
                    details_cache.get((ip.media_type, ip.tmdb_id), {}).get("production_companies") or []}
            ]
            logo_url = None
            try:
                logo_url = tmdb_poster_url(
                    str(getattr(tmdb, "image_base", "https://image.tmdb.org/t/p")),
                    tmdb.company_details(preset.company_ids[0]).get("logo_path"), size="w500")
            except Exception:
                logger.debug("studio logo lookup failed for %s", preset.id, exc_info=True)
            actions.append(ApiAction(action="sync", kind="collection",
                                     name=preset.label, add_ids=add_ids,
                                     poster_logo_url=logo_url))

        # Network presets: shows whose TMDb `networks` include the preset's name, and for a
        # streamer (company_ids) also movies/shows its own studio produced.
        # Poster logo: Kometa's transparent network logo -- the same one the Collections
        # page previews, so what the user sees is what a run uses.
        for preset_id in active:
            preset = KNOWN_PRESETS.get(preset_id)
            if preset is None or preset.kind != "network":
                continue
            if details_failed:
                continue  # TMDb lookups failed: leave the collection as it is
            wanted = {n.lower() for n in preset.network_names}
            add_ids = []
            cos = set(preset.company_ids)
            for ip in plan_items:
                if ip.tmdb_id is None:
                    continue
                details = details_cache.get((ip.media_type, ip.tmdb_id), {})
                nets = {(n.get("name") or "").lower() for n in details.get("networks") or []}
                if wanted & nets or cos & {c.get("id") for c in details.get("production_companies") or []}:
                    add_ids.append(ip.item_id)
            actions.append(ApiAction(
                action="sync", kind="collection", name=preset.label, add_ids=add_ids,
                poster_logo_url=KOMETA_IMAGES_BASE + quote(preset.logo_image) if preset.logo_image else None))

        # Award presets: movies whose TMDb id is among the award's Wikidata winners.
        for preset_id in active:
            preset = KNOWN_PRESETS.get(preset_id)
            if preset is None or preset.kind != "award" or not items_complete:
                continue
            try:
                winners = award_winner_tmdb_ids(preset.award_qid, cache=getattr(tmdb, "_cache", None))
            except Exception as exc:
                logger.warning("award list fetch failed (%s): %s", preset.id, exc)
                continue  # Wikidata unreachable: leave the collection as it is
            actions.append(ApiAction(action="sync", kind="collection", name=preset.label,
                                     add_ids=[ip.item_id for ip in plan_items
                                              if ip.media_type == "movie" and ip.tmdb_id in winners]))

        # TV status collections: shows whose Sonarr status (the overlay's) matches,
        # and (Currently Airing) whose next episode is within preset.within_days.
        shows = [ip for ip in plan_items if ip.media_type == "tvshow"]
        status_known = any(ip.tv_status for ip in shows)
        today = datetime.now().astimezone().date()  # local date, as the holiday windows
        for preset_id in active:
            preset = KNOWN_PRESETS.get(preset_id)
            if preset is None or preset.kind != "tv_status":
                continue
            if (shows and not status_known) or not sonarr_complete or not items_complete:
                continue  # Sonarr unreachable/not set up: leave the collection as it is
            actions.append(ApiAction(
                action="sync", kind="collection", name=preset.label,
                add_ids=[ip.item_id for ip in shows if ip.tv_status in preset.statuses and (
                    preset.within_days is None or (ip.tv_status_date or "9999") <= (
                        today + timedelta(days=preset.within_days)).isoformat())]))
        for preset_id, name in {**RETIRED_PRESETS, **RENAMED_COLLECTIONS}.items():
            if preset_id in active:  # removed/renamed: delete the old collection
                actions.append(ApiAction(action="sync", kind="collection", name=name, add_ids=[]))

        # Franchises: one collection per TMDb collection ("belongs_to_collection")
        # with >= FRANCHISE_MIN_ITEMS movies in the library, named as on TMDb.
        # shortcut: a franchise that drops below the minimum keeps its old
        # collection (no sync action is emitted for it); delete it on the
        # In Jellyfin tab. Upgrade if that turns out to happen in practice.
        if "franchises" in active and not details_failed:
            franchises: Dict[int, tuple] = {}
            for ip in plan_items:
                if ip.media_type != "movie" or ip.tmdb_id is None:
                    continue
                coll = details_cache.get((ip.media_type, ip.tmdb_id), {}).get("belongs_to_collection") or {}
                if coll.get("id") and coll.get("name"):
                    franchises.setdefault(coll["id"], (coll["name"], [], coll.get("poster_path")))[1].append(ip.item_id)
            image_base = getattr(tmdb, "image_base", "https://image.tmdb.org/t/p")
            for _cid, (fname, ids, poster_path) in sorted(franchises.items(), key=lambda kv: kv[1][0]):
                if len(ids) >= FRANCHISE_MIN_ITEMS:
                    actions.append(ApiAction(
                        action="sync", kind="collection", name=fname, add_ids=ids,
                        poster_url=tmdb_poster_url(str(image_base), poster_path)))

        # Adaptive Seasonal Collections: one master toggle driving a whole
        # calendar of independently date-windowed holidays (SEASONAL_CALENDAR).
        # Each holiday becomes its own Jellyfin collection, synced/deleted the
        # same way as the chart presets above.
        if "adaptive_seasonal" in active and not details_failed:
            movie_candidates = [ip for ip in plan_items if ip.media_type == "movie"]
            keyword_cache: Dict[int, set] = {}
            keyword_failed = False

            def _item_keyword_names(tmdb_id: int) -> set:
                nonlocal keyword_failed
                if tmdb_id not in keyword_cache:
                    try:
                        kws = tmdb.movie_keywords(tmdb_id)
                    except Exception:
                        keyword_failed = True
                        kws = []
                    keyword_cache[tmdb_id] = {
                        (k.get("name") or "").lower() for k in kws
                    }
                return keyword_cache[tmdb_id]

            mdblist_wanted = {it.tmdb_id for it in _rows_for(seasonal_mdblist_fetched or [], "movie")}

            for holiday in SEASONAL_CALENDAR:
                add_ids = []
                # Unticked in the UI -> synced empty, i.e. its collection is deleted.
                if holiday.id not in cfg.seasonal_disabled and is_holiday_active_now(holiday):
                    if holiday.match == "genre":
                        flt = Filter(genres=list(holiday.genres))
                        for ip in movie_candidates:
                            if ip.tmdb_id is not None and _matches(
                                details_cache.get((ip.media_type, ip.tmdb_id), {}), flt,
                            ):
                                add_ids.append(ip.item_id)
                    elif holiday.match == "keyword":
                        wanted_kw = {k.lower() for k in holiday.keywords}
                        for ip in movie_candidates:
                            if ip.tmdb_id is not None and _item_keyword_names(ip.tmdb_id) & wanted_kw:
                                add_ids.append(ip.item_id)
                    elif holiday.match == "mdblist":
                        add_ids = [
                            ip.item_id for ip in movie_candidates
                            if ip.tmdb_id in mdblist_wanted
                        ]
                    if holiday.tmdb_collections or holiday.tmdb_movies:
                        for ip in movie_candidates:
                            coll = (details_cache.get((ip.media_type, ip.tmdb_id)) or {}).get("belongs_to_collection") or {}
                            if ip.item_id not in add_ids and (
                                    ip.tmdb_id in holiday.tmdb_movies
                                    or coll.get("id") in holiday.tmdb_collections):
                                add_ids.append(ip.item_id)
                if holiday.match == "keyword" and keyword_failed:
                    continue  # keyword lookups failed: leave the collection as it is
                actions.append(ApiAction(
                    action="sync", kind="collection",
                    name=holiday.label, add_ids=add_ids,
                ))

    # Poster styling for preset collections (by collection name), and the Kometa
    # poster when collection_posters is "kometa".
    styles: Dict[str, tuple] = {h.label: ("Holiday", h.accent, h.kometa_image) for h in SEASONAL_CALENDAR}
    for pid in active:
        p = KNOWN_PRESETS.get(pid)
        if p is not None and p.kind != "franchise":
            # A shared name (studio + network): keep the Kometa image whichever has one.
            styles[p.label] = (p.kicker, p.accent,
                               p.kometa_image or (styles.get(p.label) or (None, None, None))[2])
    franchise = KNOWN_PRESETS["franchises"]
    for a in actions:
        if a.kind != "collection" or a.action != "sync":
            continue
        kicker, accent, image = styles.get(a.name) or (
            (franchise.kicker, None, None) if a.poster_url else (None, None, None))
        a.poster_kicker, a.poster_accent = kicker, accent
        if image and cfg.collection_posters == "kometa":
            a.poster_kometa_url = KOMETA_IMAGES_BASE + quote(image)

    # Unticked presets: delete their collection, but only one Finmeta owns and
    # no other action of this run still fills. All-libraries scope only.
    # shortcut: franchise collections (names from TMDb) are not cleaned up when
    # "franchises" is unticked; delete them on the In Jellyfin tab.
    if library_name is None and managed_names:
        unticked = {p.label for pid, p in KNOWN_PRESETS.items()
                    if pid not in active and p.kind not in ("franchise", "seasonal_adaptive")}
        unticked |= set(RETIRED_PRESETS.values()) | set(RENAMED_COLLECTIONS.values())
        if "adaptive_seasonal" not in active:
            unticked |= {h.label for h in SEASONAL_CALENDAR}
        kept = {a.name for a in actions if a.kind == "collection"}
        for name in sorted((unticked & managed_names) - kept):
            actions.append(ApiAction(action="sync", kind="collection", name=name, add_ids=[]))

    # One collection name = one Jellyfin collection: same-named syncs (e.g. the
    # "HBO" studio and the "HBO" network both ticked) are merged, not fought over.
    merged: List[ApiAction] = []
    by_name: Dict[str, ApiAction] = {}
    for a in actions:
        first = by_name.get(a.name) if a.action == "sync" and a.kind == "collection" else None
        if first is None:
            merged.append(a)
            if a.action == "sync" and a.kind == "collection":
                by_name[a.name] = a
            continue
        first.add_ids += [i for i in a.add_ids if i not in first.add_ids]
        first.poster_url = first.poster_url or a.poster_url
        first.poster_logo_url = first.poster_logo_url or a.poster_logo_url
    return merged


def _managed_collection_names(jf: JellyfinClient, config_dir: Optional[Path]) -> Set[str]:
    """Names of the Jellyfin collections Finmeta owns; empty when unknown
    (then no unticked preset is deleted this run)."""
    from finmeta.engine import managed_collections
    ids = managed_collections.load(config_dir) if config_dir is not None else set()
    if not ids:
        return set()
    try:
        return {c.name for c in jf.get_collections() if c.id in ids}
    except Exception as exc:
        logger.warning("could not list collections, unticked presets kept: %s", exc)
        return set()


_ACTION_CAPABILITY = {"collection": "collections", "playlist": "playlists"}


def _server_supported(jf: Any, actions: List[ApiAction]) -> Tuple[List[ApiAction], list]:
    """Drop collection/playlist actions the media server cannot do (Silo), visibly."""
    from finmeta.engine.plan import ProviderWarning
    caps = getattr(jf, "capabilities", None)
    if not isinstance(caps, (set, frozenset)):  # test doubles/mocks: full support
        return actions, []
    kept = [a for a in actions if _ACTION_CAPABILITY[a.kind] in caps]
    if len(kept) == len(actions):
        return actions, []
    return kept, [ProviderWarning(
        provider="server", count=len(actions) - len(kept),
        error="this media server does not support collections/playlists; skipped")]


def _left_out(missing: List[str], unasked: int) -> List[Dict[str, object]]:
    """Plan warnings for the titles an all-libraries run could not see."""
    out: List[Dict[str, object]] = [{
        "provider": "server", "count": 1,
        "error": f"library {name!r} was not found on the media server, so collections are left as they "
                 "are. Was it renamed? Turn the old name off under Libraries."} for name in missing]
    if unasked:
        out.append({"provider": "tmdb", "count": unasked,
                    "error": "TMDb answered with an error while titles were looked up; they were skipped, "
                             "and collections are left as they are"})
    return out


def _needs_tv_status(cfg: Config) -> bool:
    return cfg.status_overlay.create_collections or any(
        getattr(KNOWN_PRESETS.get(p), "kind", None) == "tv_status" for p in cfg.collection_presets)


def build_collections_plan(
    cfg: Config,
    jf: JellyfinClient,
    tmdb: TmdbClient,
    secrets: Optional[Any] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    config_dir: Optional[Path] = None,
) -> WritePlan:
    """Collections only: the same all-libraries collection actions a full
    plan builds, without any artwork, NFO or overlay work. TMDb details/
    keywords come from the TMDb cache (7 days), so a repeat run only looks up
    titles added since, and the executor's sync only adds/removes the members
    that changed."""
    from finmeta.engine.plan import ProviderWarning
    language = cfg.language
    missing: List[str] = []
    unasked = 0
    sonarr_failed: List[str] = []
    scoped: List[Tuple[str, Item]] = []
    for name, lib in cfg.libraries.items():
        if not getattr(lib, "enabled", False):
            continue
        jf_lib = jf.get_library(name)
        if jf_lib is None:
            missing.append(name)
            continue
        scoped.extend((name, it) for it in jf.iter_items(
            parent_id=jf_lib.item_id, recursive=True, include_item_types=["Movie", "Series"]))

    sonarr_index: Dict[str, Any] = {}
    if _needs_tv_status(cfg) and any(it.type == "Series" for _, it in scoped):
        sonarr_index = build_sonarr_index(cfg, secrets, failed=sonarr_failed)
    trending_fetched = build_trending_data(cfg, secrets)
    seasonal_mdblist_fetched = fetch_seasonal_mdblist_items(cfg, secrets)

    plan_items: List[ItemPlan] = []
    unmatched: List[UnmatchedItem] = []
    try:
        for idx, (name, it) in enumerate(scoped, 1):
            if progress_cb:
                progress_cb(idx, len(scoped))
            media_type = "movie" if it.type == "Movie" else "tvshow"
            match = match_item(it, tmdb, media_type, language)
            if match.tmdb_id is None:
                unasked += match.failed
                unmatched.append(UnmatchedItem(item_id=it.id, name=it.name, reason=match.reason))
                continue
            st = None
            if media_type == "tvshow" and sonarr_index:
                st = _tv_status_for_item(it, sonarr_index, None,
                                         recent_days=cfg.status_overlay.recent_days,
                                         date_style=cfg.status_overlay.date_style)
            plan_items.append(ItemPlan(
                item_id=it.id, item_name=it.name, media_type=media_type,
                tmdb_id=match.tmdb_id, matched_by=match.matched_by, library=name,
                tv_status=st.status if st else None,
                tv_status_date=st.date if st else None))
    finally:
        _close_sonarr_clients(sonarr_index)

    api_actions, server_warnings = _server_supported(jf, _build_api_actions(
        cfg, plan_items, tmdb, language, library_name=None,
        trending_fetched=trending_fetched,
        seasonal_mdblist_fetched=seasonal_mdblist_fetched,
        managed_names=_managed_collection_names(jf, config_dir),
        items_complete=not missing and not unasked, sonarr_complete=not sonarr_failed))
    return WritePlan(items=[], unmatched=unmatched, api_actions=api_actions,
                     provider_warnings=[ProviderWarning(**w) for w in _left_out(missing, unasked)]
                     + server_warnings)


def build_plan(
    cfg: Config,
    jf: JellyfinClient,
    tmdb: TmdbClient,
    sources: Dict[str, object],
    library: Optional[str] = None,
    item_id: Optional[str] = None,
    config_dir: Optional[Path] = None,
    secrets: Optional[Any] = None,
    limit: Optional[int] = None,
    offset: int = 0,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> WritePlan:
    """Build a WritePlan for the given library or item.

    ``library`` is a config library name (e.g. "Movies").
    ``item_id`` is a Jellyfin item ID (overrides library scope).
    ``secrets`` (optional) is anything with ``.get(name) ->
    Optional[str]`` (``AppContext.secrets``) -- used to resolve Sonarr API
    keys for TV show status overlays/collections. ``None`` (CLI/tests) means
    no Sonarr lookups happen; status overlays simply render nothing.
    ``limit``/``offset`` (single-library scope only, ``item_id`` and
    all-libraries scope ignore them) page the per-item work -- see the
    pagination block below. ``WritePlan.total_items`` is set only when
    ``limit`` is given, to the count of Movie/Series items BEFORE slicing.
    ``progress_cb`` (optional) is called ``(done, total)`` after each item in
    the main per-item loop, so a long run shows progress.
    """
    mapper = PathMapper.from_config([
        {"jellyfin": m.jellyfin, "local": m.local} for m in cfg.path_mappings
    ])
    language = cfg.language
    lang_fallback = cfg.artwork_language_fallback
    if config_dir is None:
        config_dir = DEFAULT_CONFIG_DIR

    provider_warnings_raw: List[Dict[str, object]] = []
    missing: List[str] = []
    unasked = 0
    sonarr_failed: List[str] = []
    items: List[Item] = []
    lib_name: Optional[str] = None
    lib_cfg = None

    # Pagination (single-library browse scope only): bound the expensive
    # per-item work (~7s/item cold) to one page before any of it runs. The
    # Movie/Series filter and Limit/StartIndex happen AT Jellyfin: an
    # unfiltered whole-library fetch also pulls every season/episode and
    # times out on large libraries.
    total_items: Optional[int] = None

    if item_id:
        item = jf.get_item(item_id)
        items = [item]
        # Resolve the item's ACTUAL library from its path (not "first
        # config entry").
        lib_name, lib_cfg = _resolve_item_library(item, jf, cfg)
        if lib_cfg is None:
            # No configured library matched: return before the non-None
            # default fallback below borrows an unrelated library's config
            # (see _resolve_item_library).
            from finmeta.engine.plan import ProviderWarning
            return WritePlan(
                items=[], api_actions=[], unmatched=[],
                provider_warnings=[ProviderWarning(
                    provider="config", count=1,
                    error=f"could not determine which configured library owns item {item_id}")],
            )
    elif library:
        if library not in cfg.libraries:
            raise ValueError(f"unknown library {library!r}")
        lib_name = library
        lib_cfg = cfg.libraries[library]
        jf_lib = jf.get_library(library)
        if jf_lib is None:
            raise ValueError(f"{cfg.server.type.capitalize()} library {library!r} not found")
        if limit is not None:
            page = jf.get_items_page(
                parent_id=jf_lib.item_id, recursive=True,
                include_item_types=["Movie", "Series"],
                limit=limit, start_index=offset,
            )
            items = page.items
            total_items = page.total_record_count
        else:
            items = list(jf.iter_items(
                parent_id=jf_lib.item_id, recursive=True,
                include_item_types=["Movie", "Series"],
            ))
    else:
        # All libraries
        for name, lib in cfg.libraries.items():
            jf_lib = jf.get_library(name)
            if jf_lib is None:
                if getattr(lib, "enabled", False):
                    missing.append(name)
                continue
            lib_items = list(jf.iter_items(
                parent_id=jf_lib.item_id, recursive=True,
                include_item_types=["Movie", "Series"],
            ))
            for it in lib_items:
                it._lib_name = name  # type: ignore[attr-defined]
            items.extend(lib_items)

    # Determine if we have a multi-library plan
    is_multi = library is None and item_id is None

    if lib_cfg is None and cfg.libraries:
        fallback_name = next(iter(cfg.libraries))
        lib_cfg = cfg.libraries[fallback_name]
        # This fallback only gives per-item code a non-None default. It must
        # NOT set lib_name on an all-libraries run, or _build_api_actions
        # treats it as scoped and skips every preset/seasonal collection.
        if not is_multi:
            lib_name = fallback_name
    if lib_cfg is None:
        raise ValueError("no library config found")

    # Master switch: a disabled library produces an empty plan (with a
    # warning) and no further Jellyfin/TMDb work. Single-library/item scope
    # only: in the all-libraries scope ``lib_cfg`` is just a fallback value,
    # and disabled libraries are skipped per item below.
    if not is_multi and not getattr(lib_cfg, "enabled", False):
        from finmeta.engine.plan import ProviderWarning
        return WritePlan(
            items=[], api_actions=[], unmatched=[],
            provider_warnings=[ProviderWarning(
                provider="config", count=1,
                error=f"library disabled: {lib_name}")],
        )

    plan_items: List[ItemPlan] = []
    unmatched: List[UnmatchedItem] = []

    # K7a: one Sonarr lookup for the whole build, not per show.
    # Only a Series ever reads it, so a movie must not wait for Sonarr.
    sonarr_index: Dict[str, Any] = {}
    if any(it.type == "Series" for it in items):
        if item_id:
            sonarr_index = build_sonarr_index(
                cfg, secrets, max_age=SONARR_ROWS_TTL,
                need=(items[0].provider_ids or {}).get("Tvdb"))
        else:
            sonarr_index = build_sonarr_index(cfg, secrets, failed=sonarr_failed)
    # K7b: one MDBList trending fetch per list for the whole build.
    trending_fetched = build_trending_data(cfg, secrets)
    movie_ranks = trending_ranks(trending_fetched, "movie")
    show_ranks = trending_ranks(trending_fetched, "tvshow")
    # Christmas's MDBList source (Adaptive Seasonal Collections).
    seasonal_mdblist_fetched = fetch_seasonal_mdblist_items(cfg, secrets)

    # Batched MediaStreams fetch: one /Items?Ids=a,b,c request per
    # batch_size of items instead of one per item. Items without overlays via
    # their library profile never need streams, so they are excluded up front.
    def _overlay_target_id(it: Item) -> Optional[str]:
        if it.type == "Movie":
            return it.id
        if it.type == "Series":
            return _first_episode_id(jf, it.id)
        return None

    streams_by_id: Dict[str, List[Dict[str, Any]]] = {}
    target_by_item: Dict[str, str] = {}
    need_ids: List[str] = []
    for it in items:
        if it.type not in ("Movie", "Series"):
            continue
        ilib = cfg.libraries.get(getattr(it, "_lib_name", None)) or lib_cfg
        if _profile_overlay_names(ilib, cfg):
            tid = _overlay_target_id(it)
            if tid:
                need_ids.append(tid)
                target_by_item[it.id] = tid
    if need_ids:
        batch_size = max(1, int(getattr(cfg.overlays, "stream_batch_size", 50) or 50))
        try:
            streams_by_id = jf.get_items_media_streams_raw(need_ids, batch_size=batch_size)
        except Exception as exc:
            logger.warning("batched media-stream fetch failed (%s); falling back per item", exc)

    shared_folders = _shared_movie_folders(
        [it for it in items if not is_multi or getattr(
            cfg.libraries.get(getattr(it, "_lib_name", None)), "enabled", False)],
        jf, mapper, whole_library=is_multi or (item_id is None and limit is None))
    for folder, films in shared_folders.items():
        provider_warnings_raw.append({
            "provider": "folders", "count": len(films),
            "error": f"{folder} holds {len(films)} different films. Artwork and NFO files belong to a "
                     "folder, so the films would overwrite each other's: nothing is written there. "
                     "Give each film its own folder."})

    # Group items by their parent library if multi-library
    # For single library, all items use that library config
    total_items_for_progress = len(items)
    for idx, item in enumerate(items, 1):
        if progress_cb:
            # Reports "about to process", so every `continue` below is
            # covered without tracking each exit path.
            progress_cb(idx, total_items_for_progress)
        # Determine the library config for this item
        if is_multi:
            item_lib_name = getattr(item, "_lib_name", None)
            if item_lib_name and item_lib_name in cfg.libraries:
                item_lib = cfg.libraries[item_lib_name]
            else:
                item_lib = lib_cfg
            # Audit B4: carried onto the ItemPlan so the executor looks up
            # THIS item's library (e.g. metadata.fields); see executor._nfo_bytes.
            item_library_name = item_lib_name
        else:
            item_lib = lib_cfg
            item_library_name = lib_name

        # Items in a disabled library are skipped entirely.
        if not getattr(item_lib, "enabled", False):
            continue

        # Skip non-media items.
        if item.type not in ("Movie", "Series", "Season", "Episode"):
            continue

        # For seasons/episodes, match the parent series
        if item.type == "Series":
            match = match_item(item, tmdb, "tvshow", language)
            if match.tmdb_id is None:
                unasked += match.failed
                # Like the Movie branch: an unmatched show must land in
                # plan.unmatched with a reason, or it vanishes from both lists
                # and GET /api/items/{id}/plan 404s without one.
                unmatched.append(UnmatchedItem(
                    item_id=item.id, name=item.name, reason=match.reason))
                continue
            ip = _build_tvshow_plan(
                item, match, cfg, item_lib, mapper, tmdb, jf,
                sources, language, lang_fallback, config_dir,
                streams=streams_by_id.get(target_by_item.get(item.id, "")),
                warnings=provider_warnings_raw,
                sonarr_index=sonarr_index,
                trending_index=show_ranks,
                library_name=item_library_name,
            )
        elif item.type == "Movie":
            match = match_item(item, tmdb, "movie", language)
            unasked += match.tmdb_id is None and match.failed
            if match.tmdb_id is None:
                unmatched.append(UnmatchedItem(
                    item_id=item.id, name=item.name, reason=match.reason))
                continue
            ip = _build_movie_plan(
                item, match, cfg, item_lib, mapper, tmdb, jf,
                sources, language, lang_fallback, config_dir,
                streams=streams_by_id.get(target_by_item.get(item.id, "")),
                warnings=provider_warnings_raw,
                trending_index=movie_ranks,
                library_name=item_library_name,
                shared_folders=shared_folders,
            )
        else:
            # Season or Episode — skip for v1 (need parent series context)
            continue

        if ip.files or ip.tmdb_id:
            plan_items.append(ip)

    # Close every Sonarr client opened for sonarr_index (deduped -- one
    # client instance is shared across every tvdbId from the same server).
    _close_sonarr_clients(sonarr_index)

    api_actions, server_warnings = _server_supported(jf, _build_api_actions(
        cfg, plan_items, tmdb, language,
        library_name=lib_name,
        trending_fetched=trending_fetched,
        seasonal_mdblist_fetched=seasonal_mdblist_fetched,
        managed_names=_managed_collection_names(jf, config_dir) if lib_name is None else None,
        items_complete=not missing and not unasked, sonarr_complete=not sonarr_failed,
    ))
    if is_multi:
        provider_warnings_raw += _left_out(missing, unasked)

    mdb = (sources or {}).get("mdblist")
    if getattr(mdb, "limit_reached", False) is True:
        provider_warnings_raw.append({
            "provider": "mdblist", "count": int(getattr(mdb, "skipped", 0)),
            "error": "API limit reached (HTTP 429); ratings lookups skipped for the rest of this run",
        })
    # Surface provider errors (e.g. TMDb 401) that degraded to
    # "no candidates" -- never silent.
    from finmeta.engine.plan import ProviderWarning
    plan = WritePlan(
        items=plan_items, api_actions=api_actions, unmatched=unmatched,
        provider_warnings=[ProviderWarning(**w) for w in provider_warnings_raw] + server_warnings,
        total_items=total_items,
    )
    # Stamp each FileWrite.status against the files already on disk (SPEC §10)
    # so the plan JSON, CLI, API and e2e all see create/update/unchanged and a
    # second apply is a true no-op.
    annotate_status(plan)
    return plan


__all__ = ["build_plan"]
