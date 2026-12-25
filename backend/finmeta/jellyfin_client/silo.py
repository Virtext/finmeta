"""Silo (level A): read via its Jellyfin-compat port, real paths + refresh via /api/v2.

Per docs/SERVER_CAPABILITIES.md: Silo's Jellyfin-compat API
serves items, streams and images, but its paths are synthetic (``/silo/10.mkv``)
and every write (images, item update, collections, refresh) is 404/405. One
``sa_`` API key works on both ports, so ``token`` is shared.
"""
from __future__ import annotations

import logging
import posixpath
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from finmeta import retry

from .client import JellyfinClient, JellyfinError
from .types import Item

logger = logging.getLogger(__name__)

# Silo's /api/v2 is pre-release ("APIs ... may change"). GET /api/v2/system/info (no auth)
# reports api_major and a digest of the whole contract. Another major is refused; another
# digest is only logged, since every Silo build changes it.
SILO_API_MAJOR = 2
SILO_TESTED_CONTRACTS = {
    # server_version cf67b46d, 2026-12-03 -- the build docs/SERVER_CAPABILITIES.md describes
    "fb59f0762a44a0653911500434a04f740ce9668cf3c7599bc4ce25d415449444",
}
# Silo rate-limits /api/v2 with 429 + Retry-After (a TV apply lists files per
# series). Wait it out this many times, each wait capped.
_RATE_LIMIT_RETRIES = 5
_RATE_LIMIT_MAX_WAIT = 30.0


def silo_api_problem(info: Any) -> Optional[str]:
    """Why Finmeta cannot use the Silo API that sent ``info`` (/api/v2/system/info); None = fine."""
    major = info.get("api_major") if isinstance(info, dict) else None
    if major == SILO_API_MAJOR:
        return None
    build = info.get("server_version") if isinstance(info, dict) else None
    found = f"API v{major}" if major is not None else "no API version"
    return (f"Silo web URL reports {found}" + (f" (build {build})" if build else "")
            + f"; this Finmeta supports Silo API v{SILO_API_MAJOR} only. "
            "Update Finmeta, or run a Silo build with API v2.")


class SiloClient(JellyfinClient):
    alert_name = "silo"
    # Level B: collections via /api/v2/admin/collections. No playlists, item image upload or
    # unlock: the plan skips those visibly.
    capabilities = frozenset({"item_paths", "sidecar_images", "item_refresh", "collections",
                              "pin_local_images"})

    def __init__(self, base_url: str, *, api_url: str, token: Optional[str] = None,
                 timeout: float = 30.0, verify_ssl: bool = True, **kw: Any) -> None:
        super().__init__(base_url, token=token, timeout=timeout, verify_ssl=verify_ssl, **kw)
        self._v2 = httpx.Client(
            base_url=str(api_url).rstrip("/") + "/api/v2", timeout=timeout, verify=verify_ssl,
            headers={"Authorization": f"Bearer {token}"} if token else {})
        # "movie"/"series" -> tmdb id -> catalog entry. Silo picks the id source itself:
        # a series can be series-tvdb-81189 though it has a tmdb id.
        self._catalog: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self._series_files: Dict[str, List[Dict[str, Any]]] = {}  # series content_id -> files
        self._refresh_ids: Dict[str, str] = {}                # season/episode id -> series content_id
        self._api_checked = False
        self._content_ids: Dict[str, str] = {}                # compat id -> v2 content_id
        self._types: Dict[str, str] = {}                      # v2 content_id -> Movie/Series
        self._library_ids: Dict[str, List[str]] = {}          # v2 content_id -> library ids
        self._collections: Dict[str, Dict[str, Any]] = {}     # v2 collection id -> admin entry

    def close(self) -> None:
        super().close()
        self._v2.close()

    def _check_api(self) -> None:
        """Refuse a Silo API major Finmeta was not built for, before the first v2 call."""
        resp = self._v2_send("GET", "/system/info")
        self._raise_for(resp)
        info = resp.json()
        problem = silo_api_problem(info)
        if problem:
            raise JellyfinError(problem)
        if info.get("contract_digest") not in SILO_TESTED_CONTRACTS:
            logger.warning("Silo build %s has an API v2 contract Finmeta was not tested "
                           "against; report problems with that build number",
                           info.get("server_version"))
        self._api_checked = True

    def _v2_request(self, method: str, path: str, **kw: Any) -> Any:
        if not self._api_checked:
            self._check_api()
        resp = self._v2_send(method, path, **kw)
        self._raise_for(resp)
        return resp.json() if resp.content else None

    def _v2_send(self, method: str, path: str, **kw: Any) -> httpx.Response:
        """One v2 request; a 429 is retried after Retry-After (capped)."""
        def ask() -> httpx.Response:
            return self._v2.request(method, path, **kw)
        for attempt in range(_RATE_LIMIT_RETRIES + 1):
            try:
                resp = retry.read(ask) if method == "GET" else ask()
            except httpx.TransportError as exc:
                self._unreachable(exc)
                raise
            if resp.status_code != 429 or attempt == _RATE_LIMIT_RETRIES:
                return resp
            try:
                wait = float(resp.headers.get("retry-after", ""))
            except ValueError:
                wait = 2.0 ** attempt  # no (or an HTTP-date) Retry-After: back off
            wait = min(max(wait, 0.0), _RATE_LIMIT_MAX_WAIT)
            logger.info("Silo rate limit on %s %s; retrying in %.0fs", method, path, wait)
            time.sleep(wait)
        return resp

    def _paged(self, path: str, **params: Any) -> List[Dict[str, Any]]:
        """Every entry of a cursor-paged v2 listing."""
        out: List[Dict[str, Any]] = []
        params["limit"] = 200
        while True:
            page = self._v2_request("GET", path, params=params) or {}
            out += page.get("items") or []
            params["cursor"] = (page.get("page") or {}).get("next_cursor")
            if not (page.get("page") or {}).get("has_more") or not params["cursor"]:
                return out

    # -- real paths ------------------------------------------------------------
    def _load_catalog(self, kind: str) -> Dict[str, Dict[str, Any]]:
        """Catalog entries by ``tmdb:<id>``, ``tvdb:<id>`` and ``imdb:<id>``; a title Silo
        has not matched has none of them and goes by its ``local-<hex>`` content id."""
        out: Dict[str, Dict[str, Any]] = {}
        for it in self._paged("/admin/catalog/items", type=kind, include_file_paths="true"):
            if not it.get("content_id"):
                continue
            for src in ("tmdb", "tvdb", "imdb"):
                if it.get(f"{src}_id"):
                    out.setdefault(f"{src}:{it[f'{src}_id']}", it)
            if it["content_id"].startswith("local-"):
                out[it["content_id"]] = it
        return out

    def _entry(self, kind: str, keys: Sequence[str]) -> Optional[Dict[str, Any]]:
        cat = self._catalog.get(kind)
        # once more on a miss, for new titles -- but not for every title Silo has not matched
        if cat is None or not (any(k in cat for k in keys) or keys[0].startswith("local-")):
            cat = self._catalog[kind] = self._load_catalog(kind)
        return next((cat[k] for k in keys if k in cat), None)

    def _files(self, series_cid: str) -> List[Dict[str, Any]]:
        """A series' episode files: file_path, observed_root_path, season/episode numbers."""
        if series_cid not in self._series_files:
            self._series_files[series_cid] = self._paged(f"/admin/items/{series_cid}/files")
        return self._series_files[series_cid]

    def _real_path(self, entry: Dict[str, Any]) -> Optional[str]:
        if entry.get("type") == "movie":
            return next((v["file_path"] for v in entry.get("versions") or [] if v.get("file_path")), None)
        roots = {f.get("observed_root_path") for f in self._files(entry["content_id"])} - {None}
        return roots.pop() if len(roots) == 1 else None

    def _fix_child(self, d: Dict[str, Any]) -> None:
        """Season -> its folder, episode -> its file, from the series' v2 file list.

        Matched on season/episode numbers; anything not exactly one match is unmapped
        (skipped, never guessed) -- e.g. a double episode stored as one file.
        """
        sid = d.get("SeriesId")
        if not sid:
            return  # keeps the synthetic path: unmapped -> skipped
        if sid not in self._content_ids:
            self._get_item_dto(sid)  # fills the map through _fix
        scid = self._content_ids.get(sid)
        d["Path"] = None
        if not scid:
            return
        self._refresh_ids[d.get("Id", "")] = scid  # Silo refreshes the whole series folder
        files = [f for f in self._files(scid) if f.get("file_path")]
        if d.get("Type") == "Episode":
            hits = {f["file_path"] for f in files if f.get("season_number") == d.get("ParentIndexNumber")
                    and f.get("episode_number") == d.get("IndexNumber")}
        else:
            hits = {posixpath.dirname(f["file_path"]) for f in files
                    if f.get("season_number") == d.get("IndexNumber")}
        d["Path"] = hits.pop() if len(hits) == 1 else None

    def _fix(self, d: Dict[str, Any]) -> None:
        kind = d.get("Type")
        if kind in ("Season", "Episode"):
            self._fix_child(d)
            return
        # A series can come with only Tvdb/Imdb ids: TMDb first, then those.
        pids = {k.lower(): str(v) for k, v in (d.get("ProviderIds") or {}).items() if v}
        keys = [f"{src}:{pids[src]}" for src in ("tmdb", "tvdb", "imdb") if src in pids]
        if kind not in ("Movie", "Series"):
            return
        if not keys:  # not matched by Silo: the compat id ends in the content id's 28 hex digits
            keys = ["local-" + d.get("Id", "").replace("-", "")[4:]]
        entry = self._entry("movie" if kind == "Movie" else "series", keys)
        if entry is None:
            d["Path"] = None  # not in Silo's catalog (yet): unmapped -> skipped
            return
        self._content_ids[d.get("Id", "")] = entry["content_id"]
        self._types[entry["content_id"]] = kind
        self._library_ids[entry["content_id"]] = list(entry.get("library_ids") or [])
        d["Path"] = self._real_path(entry)  # Silo omits Path on series entirely
        # Silo's Jellyfin port sends no CommunityRating (poster rotation then found
        # no rated titles); the v2 catalog's TMDb rating is what Jellyfin would show.
        if d.get("CommunityRating") is None and entry.get("rating_tmdb") is not None:
            try:
                d["CommunityRating"] = float(entry["rating_tmdb"])
            except (TypeError, ValueError):
                pass

    def _request(self, method: str, path: str, *, params: Optional[dict] = None,
                 json: Optional[dict] = None):
        data = super()._request(method, path, params=params, json=json)
        if method == "GET" and "Items" in path and isinstance(data, dict):
            for d in data.get("Items") if isinstance(data.get("Items"), list) else [data]:
                if isinstance(d, dict):
                    self._fix(d)
        return data

    # -- writes via /api/v2 -------------------------------------------------------
    def _content_id(self, item_id: str) -> Tuple[str, str]:
        if item_id not in self._content_ids:
            self._get_item_dto(item_id)  # fills the map through _fix
        cid = self._content_ids.get(item_id)
        if not cid:
            raise ValueError(f"no Silo content id for item {item_id}")
        return item_id, cid

    def refresh_item(self, item_id: str, **_: Any) -> None:
        """Silo re-reads the item's local NFO/artwork; Jellyfin's refresh modes don't apply.
        A season or episode refreshes its series (a quick refresh rescans the show folder)."""
        if item_id not in self._content_ids and item_id not in self._refresh_ids:
            self._get_item_dto(item_id)
        cid = self._content_ids.get(item_id) or self._refresh_ids.get(item_id)
        if not cid:
            raise ValueError(f"no Silo content id for item {item_id}")
        self._v2_request("POST", f"/admin/items/{cid}/refresh-metadata", json={})

    def pin_local_images(self, item_id: str, files: Dict[str, str]) -> int:
        """Make the sidecars Finmeta wrote (image type -> file name) the item's current images.

        Silo can keep a provider image current over a fresh local one, so the
        overlay never showed. A type whose current image is already local is
        left alone: Silo follows that file.
        Returns how many images were pinned."""
        _, cid = self._content_id(item_id)
        # shortcut: first page only; Silo lists local images first. Page if
        # a pin is ever missed on an item with more than 200 images.
        page = self._v2_request("GET", f"/admin/items/{cid}/images", params={"limit": 200}) or {}
        current = page.get("current") or {}
        pinned = 0
        for kind, name in files.items():
            if str(current.get(f"{kind}_url") or "").startswith("local/"):
                continue
            hit = next((x for x in page.get("items") or []
                        if x.get("provider_id") == "local" and x.get("type") == kind
                        and posixpath.basename(unquote(urlsplit(
                            x.get("original_url") or "").path)) == name), None)
            if hit is None:
                continue
            self._v2_request("POST", f"/admin/items/{cid}/images/apply", json={
                "original_url": hit["original_url"], "type": kind, "provider_id": "local"})
            pinned += 1
        return pinned

    # -- collections via /api/v2/admin/collections (level B) ----------------------
    # Collection ids are Silo's v2 ids; members go in and out as v2 content ids and come
    # back as compat items, so the engine keeps working with compat ids throughout.
    def _is_collection(self, item_id: str) -> bool:
        if not item_id.isdigit():  # compat item ids are dashed GUIDs, v2 collection ids digits
            return False
        if item_id not in self._collections:
            self.get_collections()  # one cheap list call, also picks up new ones
        return item_id in self._collections

    @staticmethod
    def _collection_item(c: Dict[str, Any]) -> Item:
        # Silo draws a collage of member posters for a collection without one: that
        # is no poster (Finmeta's would never replace it otherwise). The
        # signed URL's exp/sig change over time, so only its path is the tag.
        poster = "" if c.get("poster_is_collage") else (c.get("poster_url") or "").split("?", 1)[0]
        return Item(id=str(c["id"]), name=c.get("title") or "", type="BoxSet",
                    child_count=c.get("item_count"),
                    image_tags={"Primary": poster} if poster else {})

    def get_collections(self) -> List[Item]:
        data = self._v2_request("GET", "/admin/collections") or {}
        self._collections = {str(c["id"]): c for c in data.get("items") or []}
        return [self._collection_item(c) for c in self._collections.values()]

    def _compat_id(self, content_id: str) -> Optional[str]:
        rev = {v: k for k, v in self._content_ids.items()}
        if content_id not in rev:  # items not seen yet: one listing fills the map via _fix
            super().get_items(include_item_types=["Movie", "Series"], recursive=True)
            rev = {v: k for k, v in self._content_ids.items()}
        return rev.get(content_id)

    def _members(self, collection_id: str) -> List[Dict[str, Any]]:
        return self._paged(f"/admin/collections/{collection_id}/items")

    def collection_has(self, collection_id: str, item_id: str) -> bool:
        cid = self._content_id(item_id)[1]  # no listing of the whole server to map the members
        return any(m.get("media_item_id") == cid for m in self._members(collection_id))

    def get_items(self, *, parent_id: Optional[str] = None,
                  include_item_types: Optional[Sequence[str]] = None, **kw: Any) -> List[Item]:
        if include_item_types and list(include_item_types) == ["BoxSet"] and not parent_id:
            return self.get_collections()
        if parent_id and self._is_collection(parent_id):
            out = []
            for m in self._members(parent_id):
                cid = m.get("media_item_id") or ""
                compat = self._compat_id(cid)
                if compat:
                    kind = "Movie" if cid.startswith("movie-") else "Series"
                    out.append(Item(id=compat, name=m.get("title") or "",
                                    type=self._types.get(cid, kind)))
            return out
        return super().get_items(parent_id=parent_id, include_item_types=include_item_types, **kw)

    def get_item(self, item_id: str) -> Item:
        if self._is_collection(item_id):
            return self._collection_item(self._collections[item_id])
        return super().get_item(item_id)

    def create_collection(self, name: str, ids: Sequence[str]) -> dict:
        members = [self._content_id(i)[1] for i in ids]
        libs = sorted({lib for m in members for lib in self._library_ids.get(m, [])})
        if not libs:
            raise ValueError(f"no Silo library holds the members of collection {name!r}")
        created = self._v2_request("POST", "/admin/collections", json={
            "title": name, "library_id": libs[0], "library_ids": libs}) or {}
        cid = str(created["id"])
        self._collections[cid] = created
        try:
            self._add(cid, members, start=0)
        except Exception as exc:  # noqa: BLE001
            # Return the id anyway so the run records it as Finmeta's; the next sync adds the rest.
            logger.warning("Silo: collection %r created, adding members failed: %s", name, exc)
        return {"Id": cid}

    def _add(self, collection_id: str, content_ids: Sequence[str], *, start: int) -> None:
        for n, cid in enumerate(content_ids):
            self._v2_request("PUT", f"/admin/collections/{collection_id}/items/{cid}",
                             json={"position": start + n})

    def add_to_collection(self, collection_id: str, ids: Sequence[str]) -> None:
        members = [self._content_id(i)[1] for i in ids]
        self._widen(collection_id, members)
        self._add(collection_id, members, start=len(self._members(collection_id)))

    def _widen(self, collection_id: str, content_ids: Sequence[str]) -> None:
        """Silo only takes members from a collection's own libraries (404 "Item not found
        in collection libraries"), fixed at creation: add a new member's library first."""
        wanted = {lib for m in content_ids for lib in self._library_ids.get(m, [])}
        if not wanted:
            return
        resp = self._v2_send("GET", f"/admin/collections/{collection_id}")
        self._raise_for(resp)
        have = list(resp.json().get("library_ids") or [])
        if wanted <= set(have):
            return
        self._v2_request("PATCH", f"/admin/collections/{collection_id}",
                         json={"library_ids": have + sorted(wanted - set(have))},
                         headers={"If-Match": resp.headers.get("etag", "")})

    def remove_from_collection(self, collection_id: str, ids: Sequence[str]) -> None:
        for i in ids:
            self._v2_request("DELETE", f"/admin/collections/{collection_id}/items/"
                                       f"{self._content_id(i)[1]}")

    def delete_collection(self, collection_id: str) -> None:
        # The admin collections endpoint only ever deletes a collection, never media.
        resp = self._v2_send("GET", f"/admin/collections/{collection_id}")
        self._raise_for(resp)
        self._v2_request("DELETE", f"/admin/collections/{collection_id}",
                         headers={"If-Match": resp.headers.get("etag", "")})
        self._collections.pop(collection_id, None)

    def upload_image(self, item_id: str, image_type: str, data: bytes,
                     content_type: str) -> None:
        if image_type != "Primary" or not self._is_collection(item_id):
            raise ValueError("Silo: only a collection poster can be uploaded")
        resp = self._v2_send("PUT", f"/admin/collections/{item_id}/poster",
                             files={"image": ("poster", data, content_type)})
        self._raise_for(resp)

    def get_image_bytes(self, item_id: str, image_type: str, **kw: Any):
        if image_type == "Primary" and self._is_collection(item_id):
            url = self._collections[item_id].get("poster_url")
            if not url:
                return None
            full = urljoin(str(self._v2.base_url), url)
            if urlsplit(full)[:2] != urlsplit(str(self._v2.base_url))[:2]:
                return None  # another host: never send it the Silo API key
            resp = self._v2_send("GET", full)
            self._raise_for(resp)
            return resp.content, resp.headers.get("content-type", "image/jpeg")
        return super().get_image_bytes(item_id, image_type, **kw)
