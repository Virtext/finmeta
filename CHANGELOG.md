# Changelog

What changed in each Finmeta release, written for the people running it.
Each version also has a page under [Releases](https://github.com/Virtext/finmeta/releases),
built from this file, and a matching Docker image: `ghcr.io/virtext/finmeta:<version>`.

## [3.0.0] - 2026-12-25

> Several media servers in one Finmeta, an optional assistant that proposes and never changes anything itself, missing films you can send to Radarr, undo in the web interface, a health score, and many fixes that make runs safer.

### New
- **Several media servers at once.** Add your other Jellyfin, Emby or Silo servers under Settings → Servers (the connection to your media server has moved there from Local services, your settings are unchanged) and switch between them in the menu. Each has its own libraries, settings, history, schedules and address, so two browser tabs can show two servers, and they can plan and scan at the same time. Your present server stays exactly as it is. If two servers share media folders, the one that wrote a file first keeps it and the other leaves it alone. A new server starts as a dry run with every library off. Make one backup per server.
- **Assistant.** Write what you want in your own words, for example "horror films from the 90s", and get a proposal for a collection, a playlist, a plan or a scan. You can change it, save it or drop it: the assistant never changes anything itself. Off by default. It works with a model on your own network (Ollama, llama.cpp, LM Studio) or a cloud service (ChatGPT, Gemini, Claude), and is sent your sentence, library names and the number of findings per health check, never user names or full paths. You can follow up on an answer, for example "make it 20 instead".
- **Ask the assistant about a title.** "Why does this film show up for children?" or "is the data for this film right?": it looks the title up on your media server and on TMDb, explains what it found, and suggests a corrected title, genres, age rating, date, description or match. You can change the suggestion before you save it. It cannot delete or move anything. This uses the same switch as the review in Health.
- **Choose whose age ratings come first.** Settings → General → `age_rating_countries`, for example `NO, SE, DE`. Before, the US rating was always used first, and many older films for adults are rated `G` there, so they could show up among children's films. Empty keeps it as it was. A change rewrites the metadata file of the titles it affects on the next apply.
- **The assistant can go through Health.** Press "Let the assistant look" and it judges the findings that have no plain fix: which title a wrong match really is, which copy of a duplicate is better, which low-resolution posters are worth replacing, and what you can safely hide. You get a list with reasons and approve all of it or one at a time. Nothing changes before that, and it cannot delete or move files: about duplicates it only gives advice. It has its own switch, off by default, because the title, year, metadata, file and folder name of those items are then sent to your model.
- **Undo button in Activity.** A run that wrote files can now be undone from the web interface: overwritten files are restored and new files are deleted. Files changed since the run are left alone, and the undo gets its own log. Undo is refused while `dry_run` is on. `finmeta undo` works as before and now also lists files it could not restore because their backup is gone. Afterwards the media server is asked to read the restored files again (runs made before this version have no record of which titles to refresh; scan the library on the server for those).
- **Undo last change in Settings.** The button shows what will change back before you confirm, and pressing it again brings the change back.
- **IMDb ratings without an API key.** Turn on "IMDb datasets" under Settings → External services and Finmeta downloads IMDb's own rating file once a day. The switch existed before but did nothing. MDBList and OMDb are still asked first; move IMDb datasets to the top under Rating sources to save their daily quota.
- **More rules for your own collections.** Besides year, rating and genre you can now choose studios, TV networks, actors and directors (for shows also creators). Looking up people costs one extra TMDb request per title the first time, and only for titles your other rules let through.
- **Playlists can be made in the web interface.** Collections → Playlists: pick a user, a movie library, rules, order and how many films. Not on Silo.
- **Missing films.** Collections → Missing films lists the film collections you have a part of, how many of the films you have, and which you lack. Films that are not out yet are marked with their release date. The page opens at once with what it found last time, and then checks again by itself.
- **Add missing films to Radarr.** Tick one film, a whole collection or everything, choose quality and folder, and confirm. Films Radarr already has are marked. Radarr only searches right away if you ask for it. Needs a Radarr under Settings → Local services.
- **Health score and "Fix this first".** Health and Overview show one number from 0 to 100: the share of scanned titles with nothing wrong. It is compared with your last scan of the same kind, and the up to three problems that cost the most points are listed, with a fix button where Finmeta can do it.
- **Fix a wrong match in Finmeta.** Open a title and choose "Wrong title? Fix match", or use the button on a Health finding, then search TMDb by title or id. Finmeta keeps your choice and uses it for artwork, ratings, collections and scans. Nothing is written until you apply. If Finmeta also writes the NFO for that title, your media server gets the right id too; otherwise the server keeps showing its own title until you identify it there.
- **Before and after for posters.** A title whose poster will change shows the current one beside the new one. For a whole library, run a plan and press "Posters" on it in Activity to see up to 60 of them side by side.
- **Undo also puts back collections and playlists.** One that someone changed after the run is left alone. A collection the run deleted comes back with its members, but a poster you set by hand on it does not. `finmeta undo` on the command line still restores files only.

### Improved
- **Undo is safer.** Files are put back in one step, so an interruption never leaves a half-written poster, and one file that cannot be written no longer stops the rest.
- **Large runs spend less time on bookkeeping.** The list of written files was saved again in full after every file, so it got slower the longer the run was.
- **Titles fanart.tv or OMDb does not know are asked about once a day** instead of on every run.
- **The command line works like the web interface.** `finmeta plan` and `finmeta apply` now also find the keys you saved in Settings, and wait if the web interface is writing files.
- **Settings that do nothing are gone or say so.** The `episode_thumbs` tick box is removed from Profiles. Settings warns if your config still has `episode_thumbs: true` or a `tmdb_collection` entry. Old config files still load. For film series, use the Franchise collections preset.

### Fixed
- **Collections could be emptied by a fault elsewhere.** If a library had been renamed on the server, or TMDb or Sonarr did not answer, its titles were taken out of your collections. Collections are now left as they are, and the run log says why.
- **Trending and TV status collections kept old titles.** Titles that left the list, and shows that changed status, are now removed on a full run (with `sync_mode: sync`). A film and a show that share a TMDb number are no longer mixed up.
- **Two films in the same folder overwrote each other's poster and NFO** on every run. Nothing is written there now, and the run log names the folder. Several versions of one film work as before.
- **"No TMDb match" was also shown when TMDb was down.** The log now says TMDb could not be asked. Titles with the same name are told apart by the year your media server has.
- **A run cut off by a restart was shown as running for ever** and could not be repeated or undone. It is now marked as failed when Finmeta starts.
- **A run where some files failed gave no warning.** It now shows in the bell and sends a notification like other failed runs.
- **Keys were lost if `FINMETA_SECRET_KEY` changed or was missing.** They are now kept, and Settings tells you they cannot be read. Put the old key back and they work again.
- **A damaged backup file could be half restored.** The whole file is now checked before anything is changed. Two snapshots in the same minute no longer replace each other.
- **Keys and addresses are now also hidden in the container log,** and keys with special characters are hidden everywhere.
- **Login failed with an error for user names with letters like æ, ø and å.** Passwords longer than 72 bytes are now refused with an explanation instead of an error.
- **With several servers,** one could overwrite files another had just written, and an undo could run in the middle of another server's apply.
- **Smaller faults:** a plot with invisible control characters made the server reject the whole NFO, settings could be in use without being saved on a full disk, and logging out sometimes did not take effect.
- **One slow answer no longer ends a whole run.** If your media server or TMDb is slow to answer a question, Finmeta asks up to three times before it gives up, and waits up to 30 seconds for TMDb and fanart.tv instead of 5. If fanart.tv is down, the run goes on without it: artwork it gave before is kept, and the run log shows a warning. If a run still fails, its log says which server did not answer.
- **Finmeta on a phone.** The account menu, Settings search and the buttons in wide tables were cut off, and an opened title appeared below the whole poster grid.
- **A title that is gone from the server** gave "Internal Server Error". You now get a short explanation.
- **Easier to read errors** when a setting is not valid, for example a wrong cron expression.
- **Overlay Studio:** the color fields covered each other. **Title page:** the headings in the file table were over the wrong columns, and a bright backdrop made the text hard to read.
- **Dark theme:** some input fields and lists were white. **Keyboard:** posters can now be opened and selected with Enter or Space.
- **Playlists in the config file did not work properly.** They ignored the chosen user and order, films were added again on every run, and films that no longer matched were never removed. A playlist is now rebuilt on each run over all libraries, only from movie libraries Finmeta manages. **If an older version already made a playlist, delete it on your server once:** Finmeta did not record it as its own, so it now leaves it untouched and says so in the run's log.
- **Genre rules ignored titles when upper and lower case differed,** although the help said it did not matter.
- **Collections with more than about 240 new titles failed** on Jellyfin and Emby because the request became too long. They are now sent in parts.

## [2.5.4] - 2026-12-13

> MDBList ratings work again (Letterboxd, Trakt and Rotten Tomatoes audience), OMDb gives Rotten Tomatoes scores, and the rating source order can be changed in Settings.

### Fixed
- **MDBList never returned any ratings.** Finmeta asked MDBList for a media type it does not accept, so every lookup failed and still used up the daily quota. Movies and series are now looked up correctly. Letterboxd, Trakt and Rotten Tomatoes audience scores, which only MDBList supplies, now show up.
- **Rotten Tomatoes scores from MDBList were not recognised,** and the TMDb and Trakt ratings from MDBList would have shown as 82 instead of 8.2. Both are now read correctly.
- **OMDb never supplied a Rotten Tomatoes critic score.** Finmeta looked for it in the wrong place in OMDb's answer. Titles without a score from Jellyfin now get one from OMDb.
- **The arrows under Settings → Rating sources seemed to do nothing.** Each click was saved, but the list did not change on screen, so the next click worked from the old order. The list now updates as you click.

## [2.5.3] - 2026-12-12

> Badges on the current season's poster, a live Activity page, much faster runs when MDBList's limit is used up, and far fewer artwork quality warnings.

### New
- **Badges on the current season's poster.** "Recently added" in Jellyfin and Silo shows a new episode with its season's poster, so it had no badges. Tick `season_badges` for a TV library in Profiles and Finmeta draws the show's badges on the newest season's poster of shows that are still airing: one extra file per airing show. When the show moves on to a new season or ends, or you untick it, the season poster gets its original back.
- **The Activity page updates by itself.** While a run is going, the page refreshes every few seconds, shows how far it has got ("35/120 done"), and an open log of that run fills in as it goes. When nothing runs, it checks only every 30 seconds.

### Improved
- **Much faster runs when MDBList's daily limit is reached.** Every title waited a second for an MDBList answer that was always "limit exceeded", so most of an apply was spent waiting. After three such answers in a row Finmeta skips MDBList until midnight UTC, and the run log says so. Movies went from about 1 s to about 0.1 s per title in our test.
- **MDBList ratings are kept longer.** Ratings are cached for 30-45 days (spread per title, so they don't all expire on the same day), and titles MDBList doesn't know are not asked about again for a day. A small daily quota now fills the cache over a few days instead of being spent on the same titles every week.
- Apply runs now show provider warnings in their log, like plan runs.
- **Fewer artwork quality warnings for older titles.** When "Try to upgrade" finds no larger image at any source, the warning is not reported again by later scans (it goes on the ignore list; "Clear ignores" brings it back). The default minimum backdrop width is now 1280 px instead of 1920, because older titles often have nothing wider. An existing config keeps its own value: set it under Settings → Scan.
- **The Artwork page shows one row per title.** A title with both a low-resolution poster and backdrop used to get two rows with two identical buttons; now both problems are listed in one row with one button.

### Fixed
- **Logged out every few minutes with two Finmeta installs on one machine.** Browsers share cookies between ports, so logging in to Finmeta on one port logged you out of Finmeta on another. The login cookie now carries the port (`finmeta_session_8766`), so each install keeps its own login. You log in once more after updating.
- **Silo: adding a series to a collection that started with movies failed** with "Item not found in collection libraries". Finmeta now adds the series' library to the collection first.
- **Two "Try to upgrade" buttons on each low-resolution finding in Health.** The second one opens the artwork picker, and is now labelled "Pick artwork…".
- The Artwork page had a checkbox on every row that did nothing. It is gone.

## [2.5.2] - 2026-12-11

> Your server's libraries show up in Finmeta by themselves.

### Changed
- **Movie and TV libraries are added automatically.** A fresh install had no libraries and no way in the interface to add one, so the Library page stayed empty. Finmeta now adds every movie and TV library your Jellyfin, Emby or Silo server has, switched off: nothing is written to a library until you turn it on in Profiles → Managed by Finmeta. A library you leave off stays off, and new libraries on the server show up the next time you open Library or Profiles. Music, collections and playlists are not added.
- The Library page says when a library is off, and with no libraries it tells you to connect your media server first.

## [2.5.1] - 2026-12-11

> Path detection works the same on Jellyfin, Emby and Silo, and the Unraid template is ready for Community Applications.

### Fixed
- **Detect found no movies on Silo.** Settings → General → Detect asked Silo for movies without their provider ids, which Finmeta needs to find a Silo movie's real file. Every Silo movie library showed "No movie or episode file to test with". Movies are now found like episodes.
- **Detect listed playlists and collections.** Emby's playlist library always showed "Not found under Finmeta's mounts" (its files are in Emby's own config folder), and collection libraries showed "No movie or episode file". Neither holds media files, so Detect now leaves them out on every server.

### Unraid
- **The template runs as 99:100.** The image's default user could not write the appdata folder Unraid creates, so a fresh install stopped at startup.
- Template texts now match what Finmeta does: an empty `FINMETA_SECRET_KEY` stores API keys in plain text (with a warning), and the first visit asks for an admin password. The fixed `TZ` is gone; Unraid sets it.
- `ca_profile.xml` added for the Community Applications listing.

## [2.5.0] - 2026-12-05

> The classic interface is gone, and a round of fixes makes collections, backups, undo and schedules safer.

### Removed
- **The classic interface.** The new interface is now the only one; `?ui=legacy` and "Switch to classic interface" are gone. Account and Backup & restore, which only the classic interface had, are now in the user menu at the top right.

### Fixed
- **Collections were emptied when TMDb was down.** A failed TMDb lookup read as "no genres, rating or studio", so chart, studio, network, franchise and seasonal collections could be emptied or deleted. Those collections are now left alone for that run.
- **Backups of media outside the config folder overwrote each other.** Every run wrote its copy of the original file to the same place. Each run now keeps its own copy.
- **Undo of an old run restored every backup without checking.** A run older than `keep_runs` now checks, like a recent one, that it does not overwrite later changes.
- **Some schedules crashed Finmeta at startup.** Forms such as `@daily` passed validation but the scheduler could not read them. Schedules are now checked with the same parser the scheduler uses.
- **Seasonal collections opened and closed a day late.** Holiday windows and TV-status dates used the UTC date instead of your local date.
- **Restoring an interrupted duplicate move.** Duplicates left half-moved by an interrupted move can now be restored from the trash.
- **Silo:** a collection is recorded as Finmeta's own even when adding some members fails, and a poster hosted elsewhere is never fetched with the Silo API key.
- **Discord:** a title in a notification can no longer ping `@everyone`.
- **Settings:** two quick saves no longer overwrite each other, and a failed save is shown instead of being lost silently.
- **Help popups** show plain text, so a config value can never be rendered as HTML.
- Smaller fixes: the run badge in the top bar clears when a run ends, searches no longer show results from an older query, and a broken library link no longer crashes the page.

### Improved
- **README:** new screenshots, and a clear list of supported media servers: Jellyfin first, Silo and Emby supported.

## [2.4.3] - 2026-12-05

> Three Silo collection fixes: collections can be edited, every series can be added, and Finmeta's collection posters replace Silo's collage.

### Fixed
- **Silo: editing a collection failed with HTTP 422.** Silo's collection ids are numbers, and the Collections page only accepted Jellyfin-style ids.
- **Silo: some series could not be added to a collection.** Silo can list a series with only its TVDB and IMDb ids. Finmeta looked for the series in Silo by TMDb id only, so adding it failed with "no Silo content id for item". It now tries the TMDb, TVDB and IMDb id in that order.
- **Silo: collections kept a collage instead of Finmeta's poster.** Silo draws a collage of member posters for a collection without a poster. Finmeta took the collage for a poster someone else had set and left it alone. A collage now counts as no poster, so the next run sets Finmeta's.

## [2.4.2] - 2026-12-05

> Locked artwork stays locked when the media server gives a title a new item id, so applies stop rewriting images that did not change.

### Fixed
- **Images rewritten on every run.** Artwork locks, manual picks, skipped kinds, metadata field locks and reshuffle counts were stored under the media server's item id. Silo can give the same title a new id between two runs, and switching media server changes every id, so a title lost its lock and Finmeta picked and wrote its images again, often different ones. All of this is now stored under the title's TMDb id. On first start, Finmeta moves what it had under old item ids to the TMDb id, using the saved plans. A title that had two ids keeps the lock written most recently, which matches the file in the media folder.
- **Note:** a movie and its 4K copy in another library now share their locks and picks, since they are the same title.

## [2.4.1] - 2026-12-04

> Silo now shows the posters Finmeta writes, also where Silo had kept a provider image.

### Fixed
- **Silo kept its own poster.** Silo could keep a poster from a metadata provider as the current image even after it had read the new poster Finmeta wrote, so the overlay never appeared. After an apply, Finmeta now makes each poster, backdrop and logo it wrote the current image in Silo. Images that Silo already takes from the media folder are left alone. Jellyfin and Emby are not affected.

## [2.4.0] - 2026-12-04

> An in-app alert bell, a What's new page, notifications, metadata locks, an Explain panel, a Rebuild posters repair, and fixes for doubled overlays, poster language, rotation and per-server API keys.

### New
- **Alert bell.** A bell in the top bar collects four kinds of alert in the app itself: a failed run, an API key a server rejected, a media server that did not respond, and a config error. Alerts stay until you read them. Nothing is sent to ntfy, Discord, Gotify or e-mail for these.
- **What's new.** A What's new tab in the sidebar shows the release notes for the latest versions, with a dot until you have opened it for the running version.
- **Notifications.** Settings › Notifications sends a short message to ntfy, Discord, Gotify or e-mail when a run fails, an apply wrote files, the webhook processed a new title, or a health scan found new issues. One message per run, never one per title. Each channel has a Send test button; tokens and the SMTP password are stored as secrets.
- **Metadata locks.** In an item's preview, lock title, original title, genres, overview, premiere date or age rating. A locked field keeps the value shown when you locked it: Finmeta's NFO writes that value instead of TMDb's. Only Finmeta's own NFO is affected; Jellyfin's own item lock is never changed. Artwork already has its own lock.
- **Explain this title.** The item preview has an "Explain this title" section: how the title was matched to TMDb, whether Finmeta writes its NFO, why each image won (best rated of N, rotation, locked or picked by hand, with source, language and size), which source gave each rating, and which overlay elements were drawn with which detected values. It reads the same plan the next apply uses.
- **Detect path mappings.** Settings › General › path_mappings › Detect looks for one file per server library under Finmeta's own mounts and suggests the mapping. Nothing is saved until you press Add.
- **Rebuild posters.** Profiles has a Rebuild posters button per library. It redraws every overlay from the clean poster Finmeta stored, without downloading again, and keeps your locked picks.

### Improved
- A poster that already has the right overlay is not drawn again.
- The item preview's "no poster" box points to Settings › General › path_mappings › Detect, the usual cause.
- Run history keeps a record of every file Finmeta wrote, also after old runs are cleaned up by `keep_runs`.
- Changing the password signs out every other session.
- Rebuild posters queues behind a running job instead of failing.
- Backups and written files are flushed to disk before an original is replaced.

### Fixed
- **Overlay drawn twice.** A poster could get every badge twice when Finmeta used its own overlaid poster as the base. Finmeta now marks every poster it renders and never draws on a marked one. Use Rebuild posters to repair posters that already have two layers.
- **Badges cut off on posters that are not 2:3.** Jellyfin and Finmeta crop posters to 2:3 in the grid, which hid badges near the side edges of a 3:4 poster. Badges are now placed inside the centred 2:3 area.
- **Silo: "429" during TV applies.** Silo limits how fast its API may be called. Finmeta now waits and retries instead of failing the run.
- **Poster rotation did nothing on Silo.** Silo does not send a community rating to Finmeta, so rotation found no rated titles. Finmeta now takes the TMDb rating from Silo's own catalog.
- **Posters in a language you did not ask for.** "Best rated" picked the TMDb poster with the highest vote in any language, so many titles got a Russian or Chinese poster. It now picks the best-voted poster in the title's own language or your configured language, then textless, and only then any other language. "Rotation among the top N" draws only from wanted-language and textless posters. Posters already applied keep their lock: use ↻ Re-pick on the poster row in the item preview to choose again.
- **Each server type keeps its own API key.** Jellyfin, Emby and Silo shared one stored key, so saving a key after switching type overwrote the other server's key. On first start, a key saved for Emby or Silo under the old shared name is copied to its own name; nothing is deleted.

## [2.3.0] - 2026-12-03

> Emby and Silo support, a setup guide, clearer help texts and a fix for MDBList lists that matched nothing.

Finmeta now works with Emby and Silo as well as Jellyfin. This release also adds a setup guide and clearer help texts, and fixes MDBList lists that matched nothing.

### New
- **Emby support.** Pick the server type in Settings › Local services › Media server. Artwork, NFOs, overlays, collections, playlists and undo work the same as on Jellyfin. The API key can come from `EMBY_API_KEY`.
- **Silo support.** Finmeta reads items on Silo's Jellyfin-compatible port and gets the real file paths, refreshes and collections from Silo's web API (`/api/v2`). Movies, shows, seasons and episodes are covered. Playlists and webhooks are not available with Silo. The API key can come from `SILO_API_KEY`.
- **Silo API version check.** Silo's `/api/v2` is pre-release. Finmeta checks its API version before the first call and stops with a clear message if Silo moves to a version Finmeta does not know.
- **Webhook from Emby.** A new title in Emby is applied as soon as Emby adds it, the same as with Jellyfin. Settings › Local services › Webhook shows the steps for your server.
- **Setup guide.** A new page in the sidebar takes you from a fresh install to the first safe apply, step by step, with separate instructions for Jellyfin, Emby and Silo. It includes path mappings for each server type.

### Improved
- **Help texts.** All 183 (i) texts were reviewed. 32 were rewritten: no internal codes, no outdated history, and a recommended value where the choice matters.
- **Texts name your server.** Labels, error messages and help texts say Emby or Silo when that is your server, not always Jellyfin.
- **Connection test** says when the URL belongs to another server type. For Silo it checks both ports.
- **Settings warns** when the local path of a path mapping does not exist.
- **The new interface is the default** when a browser has not picked one. A browser that chose the classic interface keeps it.
- **MDBList connection test** now checks the key itself. It used to say OK for any key.

### Fixed
- **MDBList lists matched nothing.** Finmeta did not find the TMDb id in MDBList's list rows, so Trending lists and the Christmas collection stayed empty. Ranks and lists longer than 500 titles are also handled now.
- Unlocking a movie on newer Jellyfin versions could fail with HTTP 500 (Finmeta sent back the read-only trickplay data).
- On Emby, a new `theme.mp3` was not found until Emby rescanned the folder. Finmeta now tells Emby about the folder too.
- **Typing in a Settings field threw the cursor to the end.** Each keystroke saved the whole config, so adding `http://` in front of a server URL was close to impossible. Text and number fields now save when you leave the field or press Enter.
- The Silo connection test said only "HTTP 401" when Silo rejected the API key. It now says the key was rejected and that Silo needs an admin key (starting with `sa_`).
- An empty poster answer was cached by the browser for an hour. It is now a plain "no image".

### Known limits
- **Undo restores files only.** Collections and playlists a run created stay on the server. Delete collections on the Collections page, playlists on the server.
- **Season posters with overlay badges.** Images built between 2026-11-18 and 2026-11-21 could put overlay badges on season posters. Finmeta does not remove them by itself. Undo the run that wrote them, or pick a new poster for the season in the library view.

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
