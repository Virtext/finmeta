# Changelog

What changed in each Finmeta release, written for the people running it.
Each version also has a page under [Releases](https://github.com/Virtext/finmeta/releases),
built from this file, and a matching Docker image: `ghcr.io/virtext/finmeta:<version>`.

## [2.1.0] - 2026-11-29

### New
- **Clean up duplicate movies.** Health › Duplicates puts the copies of a movie side by
  side ("Compare files", differences highlighted) and moves the one you don't keep to a trash folder next
  to the library. You can restore or purge it later; trash entries expire after 7 days.
  It works when both copies are in one folder or in two. With two folders, the copy you
  keep ends up in Radarr's folder and Radarr is told about it. Every check runs before
  anything moves, you type "yes" to confirm, and nothing happens while `dry_run` is on.
- **Stop Sonarr/Radarr from overwriting posters: "Sonarr writes images" / "Radarr writes
  images".** When a metadata consumer (Kodi, Emby, ...) is enabled under Settings › Metadata
  in Sonarr or Radarr, they save their own `poster.jpg` and fan-art into your media
  folders. That replaces the poster Finmeta wrote, so the overlay disappears after
  their next refresh, sometimes days later.
  - **Where:** each enabled Sonarr/Radarr instance in Settings › Local services now has
    this checkbox. It shows the setting as it is in Sonarr/Radarr right now.
  - **What it changes:** clicking it switches the image options of those metadata
    consumers in Sonarr/Radarr itself. For Sonarr that covers
    series, season and episode images; for Radarr, movie images. Their NFO metadata
    stays exactly as it is.
  - **Recommended:** turn it **off** for every instance whose libraries Finmeta manages.
    Leave it on only if you want Sonarr/Radarr to keep managing the images.
  - This is the only setting Finmeta changes in Sonarr/Radarr, and only when you click
    it.
- **Health has one page per check group** in the sidebar (artwork, metadata, media,
  duplicates, ...).

### Improved
- **Age rating in NFOs.** Movie and series NFOs now carry the age rating from TMDb. Finmeta
  uses the US rating first, then GB, then any other country. Non-US ratings get a country
  prefix such as `GB-12`, the same as Jellyfin's own TMDb plugin.
- **NFO changes reach Jellyfin by themselves.** Jellyfin never re-reads a movie that
  Finmeta's NFO has locked, so new fields used to stay invisible. After an apply, Finmeta
  now unlocks the movie, has Jellyfin re-read the metadata (images untouched), and the
  NFO locks it again.
- **"Thin metadata" in Health tells you what can actually be fixed:**
  - A field TMDb doesn't have either is marked "TMDb has no ... for this title" and gets
    an "Open in Jellyfin" button, so you no longer get an apply that cannot help.
  - A movie whose NFO already has the value gets "Refresh in Jellyfin" instead of
    another apply.

### Fixed
- A scheduled apply could act on an old plan kept in memory. Posters that another tool
  had deleted or replaced since then were never written again.
- A small release sample (`Sample.mkv`) no longer counts as a second copy of a movie.

## [2.0.0] - 2026-11-27

The first tagged release. Everything before this was published as `latest` only.
