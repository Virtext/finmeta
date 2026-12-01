# Changelog

What changed in each Finmeta release, written for the people running it.
Each version also has a page under [Releases](https://github.com/Virtext/finmeta/releases),
built from this file, and a matching Docker image: `ghcr.io/virtext/finmeta:<version>`.

## [2.2.0] - 2026-12-01

A big update for collections: they have their own page now, with many new ready-made collections and a poster for each.

### New
- **Collections has its own page** in the sidebar (it used to sit under Automation).
- **"In Jellyfin" tab: manage every Jellyfin collection**, not only Finmeta's. See the members, add or remove titles, create a collection, delete one or several at once, and upload your own poster. Nothing is written to Jellyfin while `dry_run` is on.
- **Studios:** 55 studio collections (Marvel, Pixar, A24, Warner Bros., Ghibli, ...), matched on TMDb's production companies for movies and shows alike. Pick them in "Choose studios", with search.
- **Networks:** 272 TV networks and streaming services (The CW, AMC, BBC One, NRK1, TV 2, ...), grouped by region, with search. Netflix, Prime Video, Apple TV and HBO also include the movies and shows their own studio made, so each is one collection.
- **Franchise collections:** one collection per movie series you have at least 2 movies of, named exactly as on TMDb.
- **Awards:** Oscar winners (Best Picture, Best Director, Best Actor, Best Actress) and Palme d'Or winners, each on its own. The winner lists come from Wikidata, no key needed. Only the award is looked up; nothing about your library is sent.
- **TV status collections (need Sonarr):** "Coming Soon" (the next season has a premiere date) and "Currently Airing" (the next episode airs within 3 weeks; a show leaves when its season ends).
- **More holidays** in Adaptive Seasonal Collections: New Year's, St. Patrick's Day, Easter, Independence Day, Labor Day and Veteran's Day. "Choose holidays" switches single ones off.
- **A poster for every collection Finmeta manages.** Choose under Collections › Posters:
  - **Finmeta's own:** a title card in a colour per kind, studio and network logos on a colour fade made from the logo, and TMDb's own poster for franchises.
  - **Kometa posters:** the ready-made posters from Kometa's Default-Images, downloaded by your server when needed. Where Kometa has none, Finmeta's own is used.
  - Every preset shows a preview thumbnail in either style (hover to enlarge), so you can compare before choosing.
  - A poster you uploaded yourself is never replaced. Posters Finmeta set are redrawn when you switch style.
- **"Update collections only":** a run that only updates collections, with no artwork, NFO or overlay work, so it is much faster than a full apply. It is also available as a schedule action and on Retry.

### Improved
- Repeat collection runs only look up titles that are new since the last run; the rest comes from the TMDb cache (7 days).
- **Unticking a collection removes it from Jellyfin** on the next full apply or "Update collections only" run. This covers studios, networks, awards, charts, TV status and holidays, and only collections Finmeta made or you handed over. Franchise collections are the exception: delete those on the In Jellyfin tab.

### Fixed
- **A run could take over a Jellyfin collection you made yourself** if it had the same name as one of Finmeta's, and then remove its members or delete it. Finmeta now only changes collections it created or that you handed over with "Let Finmeta manage" on the In Jellyfin tab. Others are skipped with a warning in the run. Collections Finmeta made before this version count as yours until you hand them over.
- A movie and a show with the same TMDb id could get each other's details (genres, rating, studios), so they could land in the wrong collection.
- The Docker image tag `latest` pointed at 2.0.0 after the 2.1.0 release. `latest` now always follows the newest release; this version fixes it.

## [2.1.0] - 2026-11-29

### New
- **Clean up duplicate movies.** Health › Duplicates puts the copies of a movie side by side ("Compare files", differences highlighted) and moves the one you don't keep to a trash folder next to the library. You can restore or purge it later; trash entries expire after 7 days. It works when both copies are in one folder or in two. With two folders, the copy you keep ends up in Radarr's folder and Radarr is told about it. Every check runs before anything moves, you type "yes" to confirm, and nothing happens while `dry_run` is on.
- **Stop Sonarr/Radarr from overwriting posters: "Sonarr writes images" / "Radarr writes images".** When a metadata consumer (Kodi, Emby, ...) is enabled under Settings › Metadata in Sonarr or Radarr, they save their own `poster.jpg` and fan-art into your media folders. That replaces the poster Finmeta wrote, so the overlay disappears after their next refresh, sometimes days later.
  - **Where:** each enabled Sonarr/Radarr instance in Settings › Local services now has this checkbox. It shows the setting as it is in Sonarr/Radarr right now.
  - **What it changes:** clicking it switches the image options of those metadata consumers in Sonarr/Radarr itself. For Sonarr that covers series, season and episode images; for Radarr, movie images. Their NFO metadata stays exactly as it is.
  - **Recommended:** turn it **off** for every instance whose libraries Finmeta manages. Leave it on only if you want Sonarr/Radarr to keep managing the images.
  - This is the only setting Finmeta changes in Sonarr/Radarr, and only when you click it.
- **Health has one page per check group** in the sidebar (artwork, metadata, media, duplicates, ...).

### Improved
- **Age rating in NFOs.** Movie and series NFOs now carry the age rating from TMDb. Finmeta uses the US rating first, then GB, then any other country. Non-US ratings get a country prefix such as `GB-12`, the same as Jellyfin's own TMDb plugin.
- **NFO changes reach Jellyfin by themselves.** Jellyfin never re-reads a movie that Finmeta's NFO has locked, so new fields used to stay invisible. After an apply, Finmeta now unlocks the movie, has Jellyfin re-read the metadata (images untouched), and the NFO locks it again.
- **"Thin metadata" in Health tells you what can actually be fixed:**
  - A field TMDb doesn't have either is marked "TMDb has no ... for this title" and gets an "Open in Jellyfin" button, so you no longer get an apply that cannot help.
  - A movie whose NFO already has the value gets "Refresh in Jellyfin" instead of another apply.

### Fixed
- A scheduled apply could act on an old plan kept in memory. Posters that another tool had deleted or replaced since then were never written again.
- A small release sample (`Sample.mkv`) no longer counts as a second copy of a movie.

## [2.0.0] - 2026-11-27

The first tagged release. Everything before this was published as `latest` only.
