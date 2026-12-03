"""Phase 0 spike: map what a Jellyfin-compatible media server supports.

Usage (inside the dev container):
  PROBE_TOKEN=... python scripts/probe_server.py --url http://host:port [--prefix /emby]
      [--media-root /media] [--fixture fixture/library] [--write]

Auth: PROBE_TOKEN (API key / access token) or PROBE_USER + PROBE_PASS.
Never prints the token. Without --write it only reads. --write uploads one
Thumb image, creates one collection, re-posts one item DTO and triggers a
refresh, then removes what it created.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
from pathlib import Path

import httpx

CLIENT = 'MediaBrowser Client="finmeta-probe", Device="probe", DeviceId="finmeta-probe", Version="0"'
# 1x1 PNG
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


class Probe:
    def __init__(self, url: str, prefix: str):
        self.base = url.rstrip("/") + prefix
        self.http = httpx.Client(timeout=20, follow_redirects=False)
        self.token = ""
        self.mode = "mediabrowser"
        self.user_id = ""

    def headers(self, mode: str | None = None) -> dict:
        mode = mode or self.mode
        if mode == "mediabrowser":
            return {"Authorization": f'{CLIENT}, Token="{self.token}"'}
        if mode == "x-emby-token":
            return {"X-Emby-Token": self.token}
        if mode == "x-mediabrowser-token":
            return {"X-MediaBrowser-Token": self.token}
        return {}

    def req(self, method: str, path: str, mode: str | None = None, **kw) -> httpx.Response:
        params = kw.pop("params", {}) or {}
        if (mode or self.mode) == "api_key":
            params = {**params, "api_key": self.token}
        return self.http.request(method, self.base + path, params=params,
                                 headers={**self.headers(mode), **kw.pop("headers", {})}, **kw)

    def login(self, user: str, pw: str) -> None:
        r = self.http.post(self.base + "/Users/AuthenticateByName",
                           headers={"Authorization": CLIENT}, json={"Username": user, "Pw": pw})
        r.raise_for_status()
        d = r.json()
        self.token, self.user_id = d["AccessToken"], d["User"]["Id"]


def short(r: httpx.Response) -> str:
    return f"HTTP {r.status_code}"


def nfo_lock(folder: Path) -> bool | None:
    for nfo in folder.glob("*.nfo"):
        m = re.search(r"<lockdata>\s*(true|false)\s*</lockdata>", nfo.read_text(errors="ignore"), re.I)
        if m:
            return m.group(1).lower() == "true"
    return None


def run(a: argparse.Namespace) -> dict:
    p = Probe(a.url, a.prefix)
    out: dict = {"url": a.url, "prefix": a.prefix}
    pub = p.http.get(p.base + "/System/Info/Public")
    out["info"] = pub.json() if pub.status_code == 200 else short(pub)
    if os.environ.get("PROBE_TOKEN"):
        p.token = os.environ["PROBE_TOKEN"]
    else:
        p.login(os.environ["PROBE_USER"], os.environ["PROBE_PASS"])

    auth = {}
    for mode in ("mediabrowser", "x-emby-token", "x-mediabrowser-token", "api_key"):
        auth[mode] = short(p.req("GET", "/System/Info", mode=mode))
    out["auth"] = auth
    p.mode = next((m for m, s in auth.items() if s == "HTTP 200"), "mediabrowser")
    if not p.user_id:
        users = p.req("GET", "/Users")
        if users.status_code == 200 and users.json():
            p.user_id = next((u["Id"] for u in users.json()
                              if u.get("Policy", {}).get("IsAdministrator")), users.json()[0]["Id"])
    out["user_found"] = bool(p.user_id)

    vf = p.req("GET", "/Library/VirtualFolders")
    out["libraries"] = ([{"name": f.get("Name"), "type": f.get("CollectionType"),
                          "paths": f.get("Locations")} for f in vf.json()]
                        if vf.status_code == 200 else short(vf))

    fields = "ProviderIds,Path,Tags,TagItems,LockData,LockedFields,Trickplay"
    it = p.req("GET", "/Items", params={"Recursive": "true", "IncludeItemTypes": "Movie,Series",
                                        "Fields": fields, "userId": p.user_id})
    items = it.json().get("Items", []) if it.status_code == 200 else []
    out["items"] = {"status": short(it), "count": len(items),
                    "with_tmdb": sum(1 for i in items if (i.get("ProviderIds") or {}).get("Tmdb")),
                    "with_path": sum(1 for i in items if i.get("Path")),
                    "tags_field": sorted({k for i in items for k in ("Tags", "TagItems") if k in i}),
                    "lock_fields": sorted({k for i in items for k in ("LockData", "LockedFields") if k in i})}

    # Sidecar + NFO lockdata, judged against the fixture files on disk.
    sidecar, lock = {"poster_on_disk": 0, "primary_seen": 0}, {"nfo_true": 0, "server_true": 0}
    fx, root = Path(a.fixture), a.media_root.rstrip("/")
    for i in items:
        path = i.get("Path") or ""
        if not path.startswith(root):
            continue
        folder = fx / path[len(root):].lstrip("/")
        folder = folder if folder.is_dir() else folder.parent
        if (folder / "poster.jpg").exists():
            sidecar["poster_on_disk"] += 1
            sidecar["primary_seen"] += "Primary" in (i.get("ImageTags") or {})
        if nfo_lock(folder):
            lock["nfo_true"] += 1
            if "LockData" not in i:  # Emby leaves it out of list responses
                r = p.req("GET", f"/Users/{p.user_id}/Items/{i['Id']}")
                i = r.json() if r.status_code == 200 else i
                lock["from_item_dto"] = True
            lock["server_true"] += bool(i.get("LockData"))
    out["sidecar_images"], out["nfo_lockdata"] = sidecar, lock

    bs = p.req("GET", "/Items", params={"Recursive": "true", "IncludeItemTypes": "BoxSet"})
    out["collections_list"] = short(bs)
    out["api_keys_list"] = short(p.req("GET", "/Auth/Keys"))
    out["scheduled_tasks"] = short(p.req("GET", "/ScheduledTasks"))
    for path in ("/api/v2/openapi.json", "/api/v1/ready"):
        r = p.http.get(a.url.rstrip("/") + path)
        out[path] = short(r)
        if path.endswith("openapi.json") and r.status_code == 200:
            paths = list(r.json().get("paths", {}))
            out["v2_paths"] = {"count": len(paths), **{
                k: [x for x in paths if k in x.lower()][:8]
                for k in ("collection", "image", "artwork", "scan", "refresh", "tag", "label", "lock")}}

    if a.write and items:
        movie = next((i for i in items if i.get("Type") == "Movie"), items[0])
        mid, w = movie["Id"], {}
        r = p.req("POST", f"/Items/{mid}/Images/Thumb", content=base64.b64encode(PNG),
                  headers={"Content-Type": "image/png"})
        w["image_upload"] = short(r)
        if r.is_success:
            w["image_delete"] = short(p.req("DELETE", f"/Items/{mid}/Images/Thumb"))
        r = p.req("POST", "/Collections", params={"Name": "finmeta-probe", "Ids": mid})
        w["collection_create"] = short(r)
        if r.is_success and r.content:
            cid = r.json().get("Id")
            w["collection_delete"] = short(p.req("DELETE", f"/Items/{cid}")) if cid else "no id"
        dto = p.req("GET", f"/Items/{mid}", params={"userId": p.user_id})
        if dto.status_code != 200:  # Emby: item DTO lives under the user
            dto = p.req("GET", f"/Users/{p.user_id}/Items/{mid}")
        if dto.status_code == 200:
            body = dto.json()
            w["dto_has_trickplay"] = "Trickplay" in body
            w["item_update_full_dto"] = short(p.req("POST", f"/Items/{mid}", json=body))
        w["item_refresh"] = short(p.req("POST", f"/Items/{mid}/Refresh",
                                        params={"metadataRefreshMode": "Default"}))
        w["library_refresh"] = short(p.req("POST", "/Library/Refresh"))
        out["write"] = w
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--prefix", default="")
    ap.add_argument("--media-root", default="/media")
    ap.add_argument("--fixture", default="fixture/library")
    ap.add_argument("--write", action="store_true")
    json.dump(run(ap.parse_args()), sys.stdout, indent=2, default=str)
    print()


if __name__ == "__main__":
    main()
