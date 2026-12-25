# Server capabilities — measured (Phase 0 spike 2026-12-02, updated 2026-12-03 for 2.3.0)

Measured with `scripts/probe_server.py` against three throwaway servers that see only
`fixture/library` (see `docker-compose.test.yml`). Raw output: `.probe/*.json` (gitignored).

| Server | Container | Port | Version |
|---|---|---|---|
| Jellyfin | `finmeta-jellyfin` | 8097 | 13.0.0 (linuxserver nightly) |
| Emby | `finmeta-emby` | 8098 (`/emby` prefix) | 4.10.2.0 |
| Silo | `finmeta-silo` | 8099 web + `/api/v2`, 8100 Jellyfin-compat | pre-release, `latest` 2026-12-02, reports itself as "Jellyfin Server 12.1.0" |

## Matrix

| Capability | Jellyfin | Emby | Silo (Jellyfin-compat, 8100) | Silo (`/api/v2`, 8099) |
|---|---|---|---|---|
| Auth: `Authorization: MediaBrowser Token=` | ✅ (only this; legacy auth off) | ✅ | ✅ | — |
| Auth: `X-Emby-Token` / `X-MediaBrowser-Token` / `api_key` | ❌ (by config) | ✅ all three | ✅ all three | `Authorization: Bearer <session or sa_ key>` |
| First-run setup via API | ✅ `/Startup/*` | ✅ `/Startup/*` | ✅ (already done via v2) | ✅ `POST /auth/setup`, `POST /libraries` |
| Libraries + paths | ✅ | ✅ `/Library/VirtualFolders` with paths | ⚠️ names only, **no paths** | ✅ |
| Items with TMDb id | ✅ | ✅ 13/13 | ✅ 13/13 | ✅ `content_id`, `tmdb_id` |
| Real file path on item | ✅ | ✅ | ❌ **`/silo/<n>.mkv` (synthetic)** | ✅ `GET /admin/items/{id}/files` → `file_path` |
| Item ids | GUID | numeric | GUID-encoded, **≠ v2 id** | `movie-tmdb-105` style |
| Sidecar posters read | ✅ | ✅ 13/13 | ✅ (Primary present) | ✅ image `provider_id: "local"` |
| NFO `<lockdata>true` → item locked | ✅ | ✅ 13/13 (only on the per-user item DTO, not in `/Items` lists) | ❌ `LockData` always null | ❓ not found in v2 (metadata GET → 405) |
| Tags field | `Tags` | `TagItems` (not `Tags`) | `Tags` | ❓ |
| Image upload | ✅ | ✅ `POST /Items/{id}/Images/{type}` 204, delete 204 | ❌ 405 | ✅ `POST /admin/items/{id}/images/upload` (not exercised) |
| Collections | ✅ `/Collections` | ✅ create 200, delete via `DELETE /Items/{id}` 204 | ❌ 404 | ✅ `/admin/collections` + `PUT …/{id}/poster`, imports from TMDb/MDBList (not exercised) |
| `POST /Items/{id}` (full DTO back) | ✅, but **must not echo `Trickplay`** (fixed `e2b1707`) | ✅ 204, DTO has no `Trickplay` | ❌ 405 | `PATCH /admin/items/{id}/metadata` (not exercised) |
| Item refresh | ✅ | ✅ 204 | ❌ 404 | ✅ `POST /admin/items/{id}/refresh-metadata` (not exercised) |
| Library scan | ✅ `/Library/Refresh` | ✅ 204 | ❌ 404 | ✅ `POST /scan` (needs `library_id` or `path`), inotify watch on by default, `/admin/autoscan/*` |
| API keys list | ✅ | ✅ `/Auth/Keys` | ❌ 404 | ✅ `/admin/api-keys`, scoped keys |
| Scheduled tasks | ✅ | ✅ | ❌ 404 | — |
| Webhooks (new item → Finmeta) | ✅ Webhook plugin | ✅ built-in "Webhooks" notifier (see below) | ❓ not investigated | ❓ not investigated |

Jellyfin column: behaviour Finmeta already relies on in production (not re-probed today —
the probe needs the test key from `.jf-test/creds.json`, which only the operator may read).
Operator command for the read-only Jellyfin run is in STATE.md.

## What this means for the phases

- **Phase 1 (abstraction):** the interface needs `resolve_path(item)` as its own capability:
  Jellyfin/Emby give the path on the item, Silo needs a second API (`/api/v2`) and an id
  bridge (compat GUID → v2 `content_id`; matching on TMDb id works, both expose it).
- **Phase 2 (Emby):** close to Jellyfin. Differences seen: `/emby` prefix, `TagItems`,
  `LockData` only on `/Users/{uid}/Items/{id}`. `X-Emby-Token` works but so does the
  MediaBrowser header Finmeta already sends — no auth change needed.
- **Phase 3 (Silo):** the Jellyfin-compat layer is read-only for Finmeta's purposes.
  Level A (sidecars) works for images: Silo reads local posters and watches folders.
  It needs the v2 API anyway for real paths. NFO `lockdata` is not honoured via compat —
  unknown in v2. Level B is realistic: v2 has collections with poster upload, item image
  upload, refresh and scan. Silo is pre-release ("APIs … may change"), so pin a build tag
  before relying on v2.
- Silo also has its own overlay images (`/admin/overlay-images`) — overlaps with Finmeta;
  not investigated.

## Phase 2 result: Emby (2026-12-02)

Every `JellyfinClient` call Finmeta makes was run against Emby 4.10 (`.probe/client_vs_emby.py`).
Only two differences matter, both handled in `finmeta/jellyfin_client/emby.py` (`server.type: emby`):

- the API lives under `/emby` (added after any reverse-proxy `base_path`);
- a single item is only served under the user: `GET /Users/{uid}/Items/{id}` (`/Items/{id}` is 404).
  `get_item`, `unlock_item` and `delete_collection`'s type guard go through it.

No auth change was needed (the MediaBrowser header works). Other findings:

- `LockData` in list responses: only with `Fields=Settings` — what `series_children` already asks for.
- Logo upload via API: Emby writes logos into the media folder (500 on a read-only mount). Finmeta
  only uploads `Primary` for collections, so this does not affect it.
- `GET /Items/{id}/MediaSources` is 404 on Emby; `get_media_streams` has no callers and is left out
  of `MediaServer`.
- A collection created with one item was not listed (and later gone); with two items it lists fine.
  Finmeta's collections normally have several members — watch this in the e2e run.
- Tags: Emby returns `TagItems`, but Finmeta does not read tags at all today, so nothing to map.

E2E (`E2E_SERVER=emby scripts/e2e.py`): generate → rescan → plan (5 files from local assets) → apply
(5 written) work. Step 5 fails on missing NFOs because the TMDb key is a placeholder — the same
blocker the Jellyfin e2e has. Steps 6–8 (Emby assertions, idempotency, undo) need a real TMDb key.

## Phase 3 result: Silo level A (2026-12-02)

Operator decision: **hybrid**. `server.url` = Silo's Jellyfin-compat port (container 8096),
`server.silo_api_url` = its web port (container 8080, `/api/v2`). One `sa_` API key works on both
(MediaBrowser header, `X-Emby-Token`, `api_key` on compat; `Bearer` on v2).
`finmeta/jellyfin_client/silo.py` (`SiloClient`):

- Reads (items, streams, images) go through compat unchanged.
- Every `GET …Items…` response gets real paths: movies from one paged
  `GET /admin/catalog/items?type=movie&include_file_paths=true` (max `limit` 200), series from
  `GET /admin/items/series-tmdb-<id>/files` → `observed_root_path` (once per series). Silo omits
  `Path` on series entirely, so it is always set. Matching is by TMDb id.
- `refresh_item` → `POST /admin/items/<content_id>/refresh-metadata` (`quick`: rescans the folder).
- Content ids come from the catalog (`content_id`), not guessed: a series can be
  `series-tvdb-81189` although it has a TMDb id (seen 2026-12-02).
- Capabilities: `item_paths`, `sidecar_images`, `item_refresh`, `collections` (level B),
  `pin_local_images` (2026-12-04: Silo kept a TVDB poster current over a refreshed local
  `poster.jpg`; after refresh+poll the executor pins each written poster/backdrop/logo via
  `POST /admin/items/{id}/images/apply` unless `current.<type>_url` is already `local/`). The plan
  drops playlist actions, with a visible `server` warning (`_server_supported`).

Level B -- collections (2026-12-02, measured against `finmeta-silo`):
- `GET /admin/collections` lists all (no paging seen); `POST /admin/collections` needs `title` and a
  non-null `library_id` (+ `library_ids`); the members' libraries come from the catalog's
  `library_ids`. Ids are digit strings (compat item ids are dashed GUIDs -- `SiloClient` tells them
  apart that way).
- Members: `PUT /admin/collections/{id}/items/{content_id}` `{"position": n}` (204),
  `DELETE …/items/{content_id}`, `GET …/items` (`media_item_id` = content id, cursor paging).
  `SiloClient` maps them to compat ids, so the engine never sees content ids.
- A member must sit in one of the collection's `library_ids` (else 404 "Item not found in
  collection libraries"). `add_to_collection` first widens them with `PATCH /admin/collections/{id}`
  `{"library_ids": [...]}` + `If-Match` (ETag and current `library_ids` from `GET …/{id}`).
- Delete: `DELETE /admin/collections/{id}` needs `If-Match` with the ETag from `GET …/{id}`.
- Poster: `PUT /admin/collections/{id}/poster`, multipart field `image`.

E2E (`E2E_SERVER=silo`): scan via v2 → plan (5 files) → apply (5 written) → Silo lists the written
`poster.jpg` as its `local` poster. Stops at step 5 (no TMDb key), like Jellyfin and Emby.

Seasons and episodes (2026-12-03, measured against `finmeta-silo`):
- Compat gives episodes a synthetic `Path` (`/silo/<file id>.mkv`) and seasons none. Both carry
  `SeriesId`; episodes `ParentIndexNumber`/`IndexNumber`, seasons `IndexNumber`.
- `GET /admin/items/{series content_id}/files` (cursor paged, `limit`/`cursor`) lists every episode
  file with `file_path`, `season_number`, `episode_number` -- the same call that gives the show
  folder. `SiloClient` maps an episode to its file and a season to the folder of its episodes'
  files (exactly one match, else unmapped). Live: 4/4 seasons, 6/6 episodes.
- `IncludeItemTypes=Season,Episode` on compat returns only the episodes; `Season` alone works.
  `jellyfin_seasons` (season posters) asks for `Season` alone, so it is not affected.
- A season or episode refreshes its series (`refresh-metadata` on the series content id). Live: a
  `season01-poster.jpg` sidecar became the season's Primary 4 s after that refresh, and removing it
  + refresh restored the old image.
- Finmeta writes no per-episode files today (episode thumbs are not used yet), so episode mapping
  matters for the health scanner and lock repair only.

API version check (2026-12-03): `GET /api/v2/system/info` (no auth) returns `api_major` (2),
`server_version` (build, `cf67b46d` tested) and `contract_digest`. `SiloClient` checks it once
before its first v2 call and refuses another `api_major` with a message naming the build; the
connection test shows the same message. An unknown `contract_digest` (any new Silo build) is only
logged as a warning, or every Silo update would break Finmeta.

Shortcuts / not done:
- Level B: collections done; item image upload via v2 and playlists not built.
- NFO `<lockdata>` on Silo: still unknown.

## Not covered

- Write tests on Jellyfin (known to work; test server not touched beyond a restart).
- Silo v2 item image upload and metadata PATCH — only listed from OpenAPI.
- Silo NFO lockdata via v2, tags via v2, Emby "labels" (none seen — Emby uses `TagItems`).
- Episodes/seasons in `probe_server.py` (Movie + Series only); Silo seasons/episodes measured by hand above.

## Emby webhooks (2026-12-03, 2.3.0)

Measured against `finmeta-emby` (4.10.2.0, no Emby Premiere):
- Built-in notifier "Webhooks" (`/Notifications/Services` → `webhooknotifications`), no plugin and
  no Premiere needed. Not in Emby's OpenAPI; the web UI uses
  `GET /Notifications/Services/Defaults?UserId=&NotifierKey=webhooknotifications`,
  `POST /Notifications/Services/Configured` (entry + `Options.Url`, `Options.EnableMultipartFormData`),
  `DELETE /Notifications/Services/Configured?Id=&UserId=`, `POST /Notifications/Services/Test`.
- Events: `library.new` ("New Media Added"), `library.deleted` ("Media Removed"). Request type
  `application/json` (`EnableMultipartFormData: "false"`) or `multipart/form-data`.
- Body: `{"Title", "Description", "Date", "Event", "Severity", "User", "Server", "Item": {"Id", "Type", ...}}`
  -- no `NotificationType`/`ItemId` like Jellyfin's plugin. "Send test" posts
  `"Event": "system.notificationtest"`; `GET /Webhooks/Sample` shows `system.webhooktest` instead.
- Finmeta reads both shapes on the same token URL (`routes_webhooks.py`).
- E2E `scripts/e2e_webhook.py` (throwaway Finmeta on its own config, auth off): register webhook →
  test notification received → new movie folder + Emby rescan → `library.new` → apply scheduled →
  delayed apply writes `movie.nfo` → cleanup (webhook deleted, run undone, folder removed, tree
  hash unchanged). All 6 steps pass.
- Silo: no webhook support in Finmeta (not investigated).

## Apply / undo / idempotency on all three (2026-12-03, 2.3.0)

`scripts/e2e.py` (8 steps) against each test server, with a stale Finmeta-owned `movie.nfo`
planted first so the run must overwrite one file:

| Server | Apply | Re-apply | Undo | Tree hash after undo |
|---|---|---|---|---|
| Jellyfin (8097) | 42 created + 1 updated | 0 written | 42 deleted, 1 restored byte for byte | equal to before |
| Emby (8098) | 42 created + 1 updated | 0 written | 42 deleted, 1 restored byte for byte | equal to before |
| Silo (8099/8100) | 42 created + 1 updated | 0 written | 42 deleted, 1 restored byte for byte | equal to before |

Since 2.7, Undo on the Activity page also puts back the collections and playlists a run changed
(checked against the test Jellyfin 2026-12-24, not Emby). `finmeta undo` on the command line restores files only.
