"""Emby: the Jellyfin client with Emby's two differences (docs/SERVER_CAPABILITIES.md).

Measured against Emby 4.10 on 2026-12-02: every JellyfinClient call Finmeta
makes works unchanged once the API lives under ``/emby`` -- except reading a
single item, which Emby only serves under the user (``/Items/{id}`` is 404).
The MediaBrowser ``Authorization`` header works as-is.
"""
from __future__ import annotations

import ntpath  # splits both / and \ (Emby may run on Windows)
from typing import Any

from .client import JellyfinClient


class EmbyClient(JellyfinClient):
    alert_name = "emby"

    def __init__(self, base_url: str, *, base_path: str | None = None, **kw: Any) -> None:
        super().__init__(base_url, base_path=base_path, **kw)
        # Emby serves its API under /emby (behind any reverse-proxy prefix).
        self.base_path = self.base_path + "/emby"

    def _get_item_dto(self, item_id: str) -> dict:
        self._ensure_user_id()
        return self._request("GET", f"/Users/{self.user_id}/Items/{item_id}") or {}

    def refresh_item(self, item_id: str, **kw: Any) -> None:
        super().refresh_item(item_id, **kw)
        # Emby's item refresh never finds a new theme.mp3 (only a library scan did, 2026-12-02);
        # reporting the item's folder as changed rescans just that folder.
        dto = self._get_item_dto(item_id)
        path = dto.get("Path")
        if path:
            folder = path if dto.get("IsFolder") else ntpath.dirname(path)
            self._request("POST", "/Library/Media/Updated",
                          json={"Updates": [{"Path": folder, "UpdateType": "Modified"}]})
