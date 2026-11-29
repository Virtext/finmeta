"""Shared base for the Sonarr/Radarr clients (S9f1a).

Both apps speak the same v3 API shape: JSON with an ``X-Api-Key`` header.
Read-only except for operator-triggered writes (approved 2026-11-28), each
pinned to its callers by tests/test_arr.py:
- :meth:`ArrClient.set_image_writing` (``_put``) turns the app's own metadata
  image writing off/on, which otherwise overwrites Finmeta's poster.jpg.
- ``RadarrClient.rescan_movie`` / ``manual_import`` (``_post``): the S15
  duplicate handover, so Radarr points at the copy that stays.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx


class ArrError(RuntimeError):
    """A non-2xx response from a Sonarr/Radarr API."""


class ArrClient:
    """Base read-only v3 API client (Sonarr and Radarr)."""

    app = "arr"  # overridden by subclasses ("sonarr" | "radarr")
    #: Metadata-consumer fields that write artwork into the media folders.
    image_fields: Tuple[str, ...] = ()

    def __init__(self, url: str, *, api_key: str = "", timeout: float = 30.0,
                 verify_ssl: bool = True,
                 client: Optional[httpx.Client] = None) -> None:
        self.url = str(url).rstrip("/")
        self.api_key = api_key or ""
        # The instance URL is operator-supplied and arrives here straight from
        # POST /api/services/{sonarr|radarr}/test-config, so restrict the
        # scheme (CLAUDE.md §5 SSRF). Redirects stay off (httpx's default), so
        # an upstream cannot bounce the request elsewhere either. This remains
        # an admin-only BLIND request -- only {ok, latency_ms, version} comes
        # back, never a response body; see docs/SECURITY_REVIEW.md "M5".
        scheme = urlparse(self.url).scheme
        if scheme not in ("http", "https"):
            raise ValueError(
                f"{self.app} URL must be http:// or https:// (got {scheme!r})")
        self._external = client is not None
        self._client = client or httpx.Client(
            base_url=self.url, timeout=timeout, verify=verify_ssl)

    # -- lifecycle ----------------------------------------------------------
    def close(self) -> None:
        if not self._external:
            self._client.close()

    def __enter__(self) -> "ArrClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- low level (GET only) -----------------------------------------------
    def _headers(self) -> Dict[str, str]:
        return {"Accept": "application/json", "X-Api-Key": self.api_key}

    @staticmethod
    def _raise_for(resp: httpx.Response) -> None:
        """Raise on a non-2xx, WITHOUT the response body.

        Audit 2026-11-11 "A2": this client's URL is operator-supplied (from
        ``POST /api/services/{sonarr|radarr}/test-config``, before an
        instance is even saved), and SECURITY_REVIEW.md "M5" rated the
        resulting request "a weak port-scan primitive at worst ... only
        {ok, latency_ms, version} comes back, never a response body" -- that
        was only true as long as this exception's message stayed out of the
        HTTP response, and it previously embedded up to 300 bytes of
        whatever the target returned (``resp.text[:300]``). Combined with
        ``test_arr_config`` resolving ANY stored secret by name (fixed
        separately, same audit item), that made the route capable of
        sending a real credential to an attacker-chosen URL and reading
        back part of what came back -- not blind at all. Status code only.
        """
        if resp.status_code >= 400:
            raise ArrError(
                f"{resp.request.method} {resp.request.url.path}: "
                f"HTTP {resp.status_code}")

    def _get(self, path: str, *, params: Optional[dict] = None) -> Any:
        """The read primitive (the only write is :meth:`_put`)."""
        resp = self._client.request("GET", path, headers=self._headers(),
                                    params=params)
        self._raise_for(resp)
        if resp.status_code == 204 or not resp.content:
            return None
        return resp.json()

    # -- shared endpoint ----------------------------------------------------
    def system_status(self) -> Dict[str, Any]:
        """``GET /api/v3/system/status`` — version + uptime of the instance."""
        data = self._get("/api/v3/system/status") or {}
        return {
            "version": data.get("version"),
            "name": data.get("name"),
            "uptime": data.get("uptime"),
            "state": data.get("state"),
        }

    # -- metadata image writing (the one write) ------------------------------
    def _put(self, path: str, body: Dict[str, Any]) -> None:
        """Only for :meth:`set_image_writing` -- see the module docstring."""
        self._raise_for(self._client.request("PUT", path, headers=self._headers(), json=body))

    def _post(self, path: str, body: Dict[str, Any]) -> Any:
        """Only for RadarrClient's S15 handover commands -- pinned by tests/test_arr.py."""
        resp = self._client.request("POST", path, headers=self._headers(), json=body)
        self._raise_for(resp)
        return resp.json() if resp.content else None

    def _enabled_consumers(self) -> List[Dict[str, Any]]:
        """``GET /api/v3/metadata`` -- the enabled Kodi/Emby/Roksbox/WDTV/Plex writers."""
        return [m for m in (self._get("/api/v3/metadata") or []) if m.get("enable")]

    def image_writing(self) -> Dict[str, Any]:
        """Whether any enabled metadata consumer writes images into media folders."""
        consumers = self._enabled_consumers()
        on = any(f.get("value") is True for m in consumers for f in m.get("fields") or []
                 if f.get("name") in self.image_fields)
        return {"enabled": on, "consumers": [m.get("name") for m in consumers]}

    def set_image_writing(self, on: bool) -> Dict[str, Any]:
        """Set the image fields of every enabled consumer; NFO fields stay as they are."""
        for m in self._enabled_consumers():
            fields = [f for f in m.get("fields") or []
                      if f.get("name") in self.image_fields and f.get("value") is not on]
            for f in fields:
                f["value"] = on
            if fields:
                self._put(f"/api/v3/metadata/{m['id']}", m)
        return self.image_writing()
