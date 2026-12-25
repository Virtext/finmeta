"""SPEC_S13.md S13b item 2: dependency warnings -- a setting is on but what it
needs is missing (a key, a Sonarr instance, a URL), so it silently does
nothing on every run. Pure over (config, secret *status*); never reads a
secret value into the result.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from finmeta.api.secrets import secret_specs, secret_status

_KEYED_SOURCES = (("tmdb", "TMDb", "tmdb_key"), ("fanart", "fanart.tv", "fanart_key"),
                  ("omdb", "OMDb", "omdb_key"), ("mdblist", "MDBList", "mdblist_key"))


def config_warnings(cfg: Any, secrets: Any) -> List[Dict[str, Any]]:
    specs = {s.name: s for s in secret_specs(cfg)}

    def has(name: str) -> bool:
        spec = specs.get(name)
        return spec is not None and bool(secret_status(secrets, spec)["configured"])

    out: List[Dict[str, Any]] = []

    def warn(path: str, message: str, off: Optional[List[str]] = None) -> None:
        """``off``: the switch a click may turn off, because it does nothing anyway."""
        out.append({"path": path, "message": message, **({"off": off} if off else {})})

    if locked := secrets.locked():
        warn("secrets", f"Saved keys that can not be read: {', '.join(locked)}. They were encrypted with "
                        "another FINMETA_SECRET_KEY. Set the earlier value again and restart, or save "
                        "the keys anew.")

    for attr, label, key in _KEYED_SOURCES:
        if getattr(cfg.sources, attr).enabled and not has(key):
            warn(f"sources.{attr}.enabled",
                 f"{label} is on but no {key} is saved, so it is skipped on every run. "
                 f"Add the key under Secrets, or turn {label} off.")

    mdblist_ok = cfg.sources.mdblist.enabled and has("mdblist_key")
    if cfg.trending.lists and not mdblist_ok:
        warn("trending.lists", "Trending lists need MDBList turned on with a saved key; "
                               "no list is fetched right now.")
    for i, lst in enumerate(cfg.trending.lists):
        if not (lst.url or "").strip():
            warn(f"trending.lists[{i}].url",
                 f"Trending list \"{lst.collection_name}\" has no URL and is skipped.")
    if "adaptive_seasonal" in cfg.collection_presets and not mdblist_ok:
        warn("collection_presets", "Adaptive Seasonal's Christmas collection comes from MDBList; "
                                   "without MDBList on and a key it is skipped.")

    for kind in ("sonarr", "radarr"):
        for inst in getattr(cfg.media_apps, kind):
            if inst.enabled and not has(inst.api_key or ""):
                warn(f"media_apps.{kind}", f"{kind.title()} instance \"{inst.name}\" is on but has "
                                           "no saved API key, so it is never contacted.")
    # Only a profile in use: a new server starts with ready-made profiles that no library has yet.
    in_use = {lib.overlay_profile for lib in cfg.libraries.values() if lib.type == "tvshows" and lib.enabled}
    uses_status = cfg.status_overlay.create_collections or any(
        name in in_use and "status" in ((p or {}).get("elements") or [])
        for name, p in cfg.overlays.profiles.items())
    sonarr_ok = any(i.enabled and has(i.api_key or "") for i in cfg.media_apps.sonarr)
    if uses_status and not sonarr_ok:
        warn("status_overlay", "TV status badges and collections come from Sonarr, but this server has no "
                               "Sonarr with a saved key, so they are not made. Add Sonarr under Local "
                               "services (each media server has its own list), or turn the status element "
                               "off in the overlay profile.")

    for m in cfg.path_mappings:
        if not Path(m.local).is_dir():
            warn("path_mappings", f"Local path \"{m.local}\" does not exist where Finmeta runs, so "
                                  "nothing under it can be written. In Docker it is the path as "
                                  "mounted into Finmeta's container, not the host's path.")

    for name, lib in cfg.libraries.items():
        if getattr(lib.artwork, "episode_thumbs", False):
            warn(f"libraries.{name}.artwork.episode_thumbs",
                 f"episode_thumbs is on for \"{name}\", but Finmeta does not write episode "
                 "thumbnails. This is not an error: the setting does nothing and can be turned off.",
                 off=["libraries", name, "artwork", "episode_thumbs"])
    for pl in cfg.playlists:
        lib = cfg.libraries.get(pl.library)
        if lib is not None and (lib.type != "movies" or not lib.enabled):
            why = "a TV library (playlists take movies only)" if lib.type != "movies" else (
                "a library Finmeta does not manage (disabled)")
            warn("playlists", f"Playlist \"{pl.name}\" uses \"{pl.library}\", {why}, so it is "
                              "never built.")
    for c in cfg.collections:
        if c.type == "tmdb_collection":
            warn("collections", f"Collection \"{c.name}\" has type tmdb_collection, which Finmeta "
                                "does not build. Remove it and turn on the Franchise collections "
                                "preset, which makes one collection per film series.")
            continue
        lib = cfg.libraries.get(c.library)
        if lib is not None and not getattr(lib, "enabled", False):
            warn("collections", f"Collection \"{c.name}\" uses library \"{c.library}\", which is "
                                "not managed by Finmeta (disabled), so it is never built.")
    return out


__all__ = ["config_warnings"]
