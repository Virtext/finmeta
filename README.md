<p align="center">
  <img src="docs/assets/brand/finmeta-icon.svg" width="96" alt="">
</p>

# Finmeta

Finmeta is a self-hosted metadata and artwork manager, originally built for
**Jellyfin**. It handles metadata, artwork, poster overlays, theme music,
collections and playlists, with a web UI for configuration, live preview and
plan/apply control.

**Emby** is supported because its API is close enough to Jellyfin's to share
the same code path. **Silo** support was added later, because it is a
promising open-source media server. Finmeta reads Silo's library through its
Jellyfin-compatible API and uses Silo's own `/api/v2` for real file paths,
refresh and collections. Playlists, item image upload and webhooks are not
available on Silo yet. See [`docs/SERVER_CAPABILITIES.md`](docs/SERVER_CAPABILITIES.md).

Finmeta connects to one media server at a time.

> Status: 2.4, actively developed. Core flows (plan → apply → undo,
> overlays, collections, trending, TV status) work end-to-end against real
> Jellyfin and Silo servers. See the open items in the repo's issue tracker
> for what's still in progress.

## Supported servers

| Server | Status |
|---|---|
| [Jellyfin](https://jellyfin.org) | Primary — what Finmeta was designed for |
| [Silo](https://github.com/Silo-Server/silo-server) | Supported — added later; Jellyfin-compatible API plus Silo's own `/api/v2`. No playlists or webhooks yet |
| [Emby](https://emby.media) | Supported — shares the Jellyfin code path |
| Plex and other closed platforms | Not supported, and not planned |

Development focuses on open-source servers, so Jellyfin and Silo come first.
Closed platforms that tie features to an account or a paid service are out of
scope.

## Screenshots

All screenshots use dark mode and the repo's own test library.

<table>
<tr>
<td width="50%">

**Overview** — libraries, latest scan, recent runs, service health and
artwork coverage at a glance
![Overview](docs/assets/screenshots/overview.png)

</td>
<td width="50%">

**Live canvas** — drag badges onto a real title's poster and compare with
the server-rendered result before anything is written
![Overlay live canvas](docs/assets/screenshots/overlay-canvas.png)

</td>
</tr>
<tr>
<td width="50%">

**Collections** — seasonal and chart presets, kept in sync on the media
server through its API (no `collection.nfo`)
![Collections](docs/assets/screenshots/collections.png)

</td>
<td width="50%">

**Settings** — pick Jellyfin, Silo or Emby, then connect your services
![Settings](docs/assets/screenshots/settings.png)

</td>
</tr>
</table>

## Why not just use Kometa?

Kometa is built around Plex first. Finmeta was built for Jellyfin from the
ground up: it talks to the Jellyfin API directly and follows Jellyfin's own
image and NFO conventions, instead of translating from Plex's data model. Its
overlay badges are rendered in a style compatible with Kometa's own
defaults, but Finmeta does not import a Kometa `config.yml` or any other
Kometa configuration — image packs are placed by hand under
the `assets/packs/` folder inside wherever you mounted Finmeta's config volume in Docker (not this repo's own `config/`).

Finmeta is an independent project. It is not affiliated with, endorsed by
or supported by Kometa or the Kometa team; please don't take Finmeta
questions to Kometa's support channels.

## Features

- **Plan first, apply second** — every change is computed as a reviewable
  `WritePlan` (CLI diff or UI preview) before anything touches disk or
  Jellyfin.
- **Safe by default** — `dry_run: true` out of the box, automatic backups,
  a per-run manifest, and full `undo`.
- **Metadata & artwork** from TMDb, fanart.tv, OMDb, MDBList and local
  assets, with configurable source precedence per field.
- **Poster overlays** — resolution, HDR, audio codec, ratings, network
  badges, TV show status — rendered in a style compatible with Kometa's
  defaults, with richer image packs placed by hand under
  the `assets/packs/` folder inside wherever you mounted Finmeta's config volume in Docker (not this repo's own `config/`).
- **Several servers** — manage more than one Jellyfin, Emby or Silo server from
  the same Finmeta, each with its own settings and history. Servers that share
  media folders never overwrite each other's files.
- **Assistant** (optional, off by default) — describe a collection or playlist
  in your own words and get a proposal to accept or drop. Works with a model on
  your own network or a cloud service. User names and full paths are never sent.
  Titles, with their metadata, file name and folder name, are sent only if you
  also let it look up titles and go through Health (its own switch, off by
  default).
- **Collections** — preset builders, your own rules (year, rating, genre,
  studio, network, actor, director) and curated lists, plus an "Adaptive Seasonal Collections" toggle that
  mirrors Kometa's own seasonal calendar (Halloween, Christmas, etc.).
- **Trending & TV status** via MDBList and Sonarr/Radarr integration.
- **Missing films** — which films you lack in the collections you have started,
  which are not out yet, and a button that adds the ones you tick to Radarr.
- **Playlists** built from the same rules (not on Silo), theme music management,
  and a scheduler for unattended runs.
- **Library health scanner** — one read-only pass reports missing artwork,
  posters Jellyfin has not picked up, items it never probed, resolution/HDR
  information that disagrees with the filename, low-resolution or unreadable
  artwork, duplicate titles, thin or wrong metadata, missing episodes (via
  Sonarr) and libraries with no path mapping — and fixes the fixable ones
  from the result list. A score from 0 to 100 and a short "fix this first"
  list show where to start.
- **Fix match** — pick the right TMDb title for an item your media server
  has identified wrong, without leaving Finmeta.
- **Before and after** — see current and planned posters side by side before
  you apply.
- **Activity Center** — every plan, apply and scan run, including the ones a
  schedule or Jellyfin's webhook started: what is running, what is queued
  behind it, when each schedule next fires, per-run logs, and retry.
- **Backup & restore** — export your configuration, profiles and artwork
  decisions as one file and restore them on another install. Secrets, caches
  and media are never in a backup.
- **Web UI** for configuration, library browsing, overlay/collection
  preview, and secrets management — no hand-edited YAML required for
  day-to-day use.

## Quick start

Finmeta is a single Python backend (FastAPI) serving a bundled React UI.

### Docker (recommended)

```bash
git clone https://github.com/<your-org>/finmeta.git
cd finmeta
cp docker-compose.yml docker-compose.override.yml   # edit paths/vars, or edit docker-compose.yml directly
docker compose up -d --build
```

On first start, Finmeta copies `config/config.template.yml` into your
mounted `/config` as `config.yml` if none exists yet — `dry_run: true`,
nothing written to Jellyfin or disk until you explicitly apply.

### Without Docker

```bash
git clone https://github.com/<your-org>/finmeta.git
cd finmeta
python -m venv .venv && .venv/bin/pip install -e ".[dev]"

cd ui && npm install && npm run build && cd ..   # builds into backend/finmeta/web/

cp config/config.template.yml config/config.yml  # edit to taste; dry_run stays true until you're ready

export FINMETA_CONFIG=config/config.yml
export JELLYFIN_API_KEY=...                      # or whatever api_key_env you configured
.venv/bin/python -m finmeta.api.server           # serves on :8765
```

Open `http://<host>:8765`, set an admin password on first run, and work
through these three steps in order — **skipping any one of them is the
cause of almost every "nothing happens" report** (see
[Troubleshooting](#troubleshooting) below for the exact symptoms):

1. **Connect your Jellyfin server** (Settings → General) — URL and API key.
2. **Turn on each library** you want Finmeta to touch (Profiles → Managed
   by Finmeta). Your server's movie and TV libraries are added on their
   own, switched off; a library you don't turn on is never written to.
3. **Set `path_mappings`** (Settings → General) to translate the folder
   paths *Jellyfin itself reports* for your libraries into paths Finmeta
   can actually read/write on disk — see the box below.

Leave `dry_run: true` and run a Plan first — nothing is written to disk or
Jellyfin until you explicitly Apply.

> **`path_mappings` is not the same thing as "pointing Finmeta at Jellyfin."**
> Get it wrong (e.g. leaving the template's default `/media` → `/media`
> when your real library lives somewhere else) and every item in that
> library quietly plans to nothing — no poster, no metadata, no candidates
> to pick from, no error either, just an empty result. Check what path
> Jellyfin reports for the library (its folder path in the Jellyfin admin
> dashboard, under that library's settings) and match `jellyfin:` to it —
> `local:` then has to be a path the Finmeta *container* can actually see
> (see Media volumes below).

### Media volumes

**`artwork_write_method: sidecar` is the only write method** — it writes
`poster.jpg`/`backdrop.jpg`/etc. straight into the media folder next to the
video file, the same convention Kometa/TRaSH use. It needs two things set up
correctly, not just one: `path_mappings` (see above) to translate the folder
paths Jellyfin reports into paths Finmeta can read, *and* your actual media
library mounted into the container at that same `local:` path — e.g. if
`path_mappings` maps Jellyfin's `/data/Movies` to local `/media/Movies`,
your compose file needs `- /path/on/host/Movies:/media/Movies` (or a parent
directory covering it), writable by the container's user. Skip either one
and `sidecar` fails with a permission or not-found error on every write.

An earlier alternative, `jellyfin_api` (uploading artwork straight to
Jellyfin's own API, so Finmeta never needed filesystem access to your
media), was removed 2026-10-26: confirmed running against a real library
that if the item's media folder already has a local poster/backdrop/logo/
fanart file sitting next to the video (common for scene-release folders, or
any library previously scraped by Kodi/Emby-style local artwork), Jellyfin's
own library scanning keeps re-asserting that local file as authoritative —
the upload silently "succeeded" every single apply, Finmeta's own log said
so, but Jellyfin never actually served the new image. That made it
unreliable for most real libraries.

### Configuration

All configuration lives in one YAML file (`config/config.yml`, see
`config/config.template.yml` for every option with comments) and can also
be edited from the UI. Relevant environment variables:

| Variable | Purpose |
|---|---|
| `FINMETA_CONFIG` | Path to `config.yml` (default `config/config.yml`) |
| `FINMETA_HOST` / `FINMETA_PORT` | Bind address (default `0.0.0.0:8765`) |
| `FINMETA_SECRET_KEY` | Encrypts stored secrets (API keys) at rest |
| `FINMETA_AUTH` | Set to `off` only for local development — never in production |
| `FINMETA_COOKIE_SECURE` | Set to `1` when served behind TLS |
| `JELLYFIN_API_KEY`, `TMDB_KEY`, `FANART_KEY`, `OMDB_KEY`, `MDBLIST_KEY`, ... | Named by whatever `*_env` keys you set in `config.yml`; can also be entered via the UI |

API keys, the admin password hash, and the session secret are never
committed to this repository and are not included in the Docker image —
you provide them via environment variables or the UI on first run.

## Troubleshooting

Three setup mistakes cause nearly everything reported as "it's not
working" — match your symptom below before looking anywhere else.

### The Library page is empty, or a library is marked "off"

Finmeta adds your server's movie and TV libraries by itself, switched off,
the first time you open Library or Profiles after connecting the server.
An empty page means Finmeta can't reach the server yet: check the URL and
API key in Settings → General. A library marked "off" is never written
to. **Fix:** Profiles → turn **Managed by Finmeta** on for it.

### Plex shows badges twice (Plex, Kometa and Finmeta on the same folders)

Finmeta writes its posters, with the overlay badges drawn in, as files
next to your media (`poster.jpg` and friends). If Plex reads the same
folders with local media assets on, it shows Finmeta's poster, and Kometa
then puts its own badges on top. **Fix:** don't point Finmeta's overlays
at folders Plex and Kometa also manage, or turn off "Use local assets" in
that Plex library's advanced settings.

### A library tab shows up, but every item has no poster/metadata — and no error

This is almost always `path_mappings`. The library IS configured and
Finmeta can list its items via the Jellyfin API, but it can't resolve any
item's folder on disk to fetch/write artwork — and a path it can't resolve
produces an empty plan, not an error. **Fix:** open that library's settings
in the Jellyfin admin dashboard and note the exact folder path Jellyfin
reports for it (e.g. `/data/Movies`); then in Finmeta's Settings → General
→ `path_mappings`, set `jellyfin:` to that exact path. `local:` is the
matching path *inside the Finmeta container* — see the next entry for
getting that part mounted correctly.

### "Permission denied" (or files just don't appear) when you Apply a library

Two independent things both have to be true for `sidecar` writes
(`poster.jpg`/`backdrop.jpg`/etc. written next to the video file) to
succeed, and a failure in either one surfaces the same way — an
`apply failed: ... Permission denied: '/media/...'`-style line in the run
log:

1. **The volume is actually mounted, covering the right path.** Your
   compose file's media volume has to cover whatever path `path_mappings`'
   `local:` points to — e.g. if `local: /media/Movies`, you need
   `- /path/on/host/Movies:/media/Movies` (or a parent directory covering
   it) in the `finmeta` service's `volumes:`. A `path_mappings` entry with
   no matching mount behaves exactly like a permissions failure: Finmeta
   can see the path is "there" via Jellyfin's API but can't actually open
   it.
2. **The container's user can write to that host path.** Set `user:` in
   `docker-compose.yml` to the uid:gid that owns your media on the host
   (the example file defaults to `1000:1000`; on Unraid this is usually
   `99:100` — check with `ls -n` on the host media folder). Mismatched
   ownership is the single most common cause of a permission error here,
   especially on Unraid/NAS setups where the media share is owned by a
   non-default user.

If both are correct and you still see a permission error, check that the
host directory itself isn't read-only and that no other process (an
antivirus, a second container) holds an exclusive lock on it.

### Episodes show only a date (upgrading from before 21 November 2026)

**Who is affected:** anyone who ran Finmeta before 21 November 2026 with a
TV or anime library enabled. Metadata writing is on by default, so this is
most installs.

**What happened:** older versions wrote `<lockdata>true</lockdata>` into every
`tvshow.nfo`. Jellyfin then locks the series *and every episode added after
it*, and a locked episode never reads its own NFO. New episodes show up with
only the series name and a file date instead of their title. Older versions
also overwrote `tvshow.nfo`/`movie.nfo` files written by Sonarr, Radarr or
Jellyfin, so the two tools rewrote each other's file every night.

**What the new version does:**
- Finmeta writes an NFO only when there is none, or when it is Finmeta's own.
  Files from Sonarr, Radarr, Jellyfin or a human are left alone.
- `tvshow.nfo` no longer carries `lockdata` (`movie.nfo` still does).
- **Health → scan** shows each affected series as *"Locked by Finmeta"*, and
  **Overview** shows a *"Repair locked series"* button.

**What you need to do:**
1. Update the container.
2. Run a scan (Overview → *Scan libraries*).
3. Click **Repair locked series** on Overview. It removes the lock from
   Finmeta's own `tvshow.nfo` files (backed up, undoable), unlocks the series
   and their episodes in Jellyfin, and re-reads only the affected episodes.
   It runs as one background job and is deliberately slow, so Jellyfin and
   providers such as AniDB are not flooded. With hundreds of series it can
   take an hour; progress is in **Activity**.
4. Run a new scan afterwards. The *"Locked by Finmeta"* findings should be gone.

With `dry_run: true`, series whose `tvshow.nfo` still needs the fix are skipped
(the repair would otherwise write a file). Turn `dry_run` off for the repair, or
run a normal apply first.

## Architecture

For a deeper look at how Finmeta is put together — the plan → apply → undo
lifecycle, the package layout, and exactly where Kometa/UMTK compatibility
begins and ends — see [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Credits & acknowledgments

Finmeta would not exist without the prior work of the Kometa/Plex Meta
Manager community:

- **[Kometa](https://github.com/Kometa-Team/Kometa)** (MIT License) — the
  original inspiration and compatibility target. Finmeta does not reuse
  Kometa's code, and does not bundle or ship Kometa's overlay images;
  the built-in "Kometa logo pack" instead downloads a small, fixed set of
  rating/codec/resolution icons from Kometa's own public GitHub repo at
  runtime, on request. Finmeta's "Adaptive Seasonal Collections" preset is
  built directly from Kometa's published `defaults/movie/seasonal.yml`
  logic. There is no feature that imports a user's own Kometa
  configuration.
- **[Kometa Default-Images](https://github.com/Kometa-Team/Default-Images)** —
  the optional "Kometa posters" for collections and the network badge logos.
  They are downloaded from that repo on request and never shipped with
  Finmeta.
- **[Jellyfin](https://jellyfin.org)** — the media server Finmeta was
  built for.
- **[Silo](https://github.com/Silo-Server/silo-server)** — the open-source
  media server Finmeta also supports.
- **[Emby](https://emby.media)** — supported through the same code path as
  Jellyfin.
- **[TMDb](https://www.themoviedb.org)** — the primary metadata and
  artwork source. This product uses the TMDb API but is not endorsed or
  certified by TMDb.
- **[fanart.tv](https://fanart.tv)**, **[OMDb](https://www.omdbapi.com)**
  and **[MDBList](https://mdblist.com)** — optional additional metadata,
  ratings and artwork sources.

Third-party overlay/logo packs — hand-placed ones and anything Finmeta
downloads on request (the Kometa logo pack, network badge logos) — are
kept local to that user's own config directory and are never committed to
this repository or shipped in the Docker image — see `.gitignore`.

## License

MIT — see [LICENSE](LICENSE). Third-party services used by Finmeta (TMDb,
fanart.tv, OMDb, MDBList, Jellyfin) are governed by their own terms; using
Finmeta with those sources means you agree to those terms, including API
key usage limits.
