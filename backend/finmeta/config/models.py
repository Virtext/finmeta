"""Pydantic v2 models for Finmeta's config (SPEC §3, help per SPEC S9 §B).

Every model uses ``extra="forbid"`` so unknown keys are an error. Library and
collection definitions are discriminated unions keyed on ``type``.

Help (S9 §B): every field carries a one-line ``description`` (short) and a
``json_schema_extra={"help": ...}`` long-form (markdown) so the UI can show an
(i) panel and ``GET /api/help`` can serve them without hardcoding help in the
frontend. A unit test fails if any config field lacks help.
"""
from __future__ import annotations

from typing import Annotated, ClassVar, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _Strict(BaseModel):
    """Base that rejects unknown keys (spec: unknown keys are an error)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# ---------------------------------------------------------------------------
# server + path mappings
# ---------------------------------------------------------------------------

_DEFAULT_KEY_ENVS = frozenset({"JELLYFIN_API_KEY", "EMBY_API_KEY", "SILO_API_KEY"})


class ServerConfig(_Strict):
    name: Optional[str] = Field(
        default=None, max_length=40,
        description="Name shown in Finmeta when you have several servers.",
        json_schema_extra={"help": "What this server is called in the server menu, e.g. `Living room`. "
        "Empty = the server type. Easiest to change under Settings, Servers."})
    type: Literal["jellyfin", "emby", "silo"] = Field(
        default="jellyfin",
        description="Which media server Finmeta talks to.",
        json_schema_extra={"tier": "expert", "help": "The kind of media server at `url`. `jellyfin` (default) or "
        "`emby` (its `/emby` API prefix is added automatically -- do not put it in `base_path`). "
        "`silo` (then `url` is Silo's Jellyfin-compatible port and `silo_api_url` its web port; "
        "collections and playlists are not supported on Silo yet). See docs/SERVER_CAPABILITIES.md."})
    url: str = Field(
        description="Jellyfin server URL (scheme + host + port).",
        json_schema_extra={"tier": "basic", "help": "The address of your Jellyfin server, e.g. `http://jellyfin:8096` "
        "or `http://192.168.1.10:8096`. Inside a container, `http://localhost:8096` points at the "
        "container itself, not your Jellyfin — use the LAN IP, or the container/service name when "
        "Finmeta and Jellyfin share a Docker network. A trailing slash is stripped automatically. "
        "Changing this (or base_path / verify_ssl / timeout) hot-reloads the client — no restart. "
        "Reverse-proxy example: `url: http://home.example.com` with `base_path: /jellyfin` calls "
        "`http://home.example.com/jellyfin/System/Info`."})
    api_key_env: str = Field(
        default="JELLYFIN_API_KEY",
        description="Name of the environment variable holding the media server's API key.",
        json_schema_extra={"help": "Only the *name* of the env var that holds your media server's API "
        "key (never the key itself). The key is read from that env var or from Settings. It follows "
        "`type`: `JELLYFIN_API_KEY`, `EMBY_API_KEY` or `SILO_API_KEY`; a name of your own is kept as is. "
        "Changing this name does not change where the key comes from — it just renames the lookup."})
    base_path: Optional[str] = Field(
        default=None,
        description="Optional URL prefix when Jellyfin is behind a reverse proxy.",
        json_schema_extra={"tier": "advanced", "help": "Prefix added to every API path when Jellyfin is served under a "
        "sub-path by a reverse proxy. With `url: http://home.example.com` and `base_path: /jellyfin`, "
        "Finmeta calls `http://home.example.com/jellyfin/System/Info`. Leave empty for the normal "
        "case; a leading slash is optional and is normalized."})
    verify_ssl: bool = Field(
        default=True,
        description="Verify TLS certificates for https connections.",
        json_schema_extra={"tier": "advanced", "help": "Verify the server's TLS certificate for `https` URLs (default "
        "on). Turn off only for a self-signed cert you trust (e.g. a home reverse proxy); then the "
        "connection is not protected from tampering."})
    timeout: float = Field(
        default=30.0,
        gt=0,
        description="Per-request timeout for the Jellyfin client, in seconds.",
        json_schema_extra={"tier": "advanced", "help": "How long to wait, in seconds, for each Jellyfin request before "
        "giving up (default 30). Raise it for a slow or distant server."})
    silo_api_url: Optional[str] = Field(
        default=None,
        description="Silo only: address of Silo's web port (its /api/v2).",
        json_schema_extra={"tier": "expert", "help": "Only for `type: silo`. Silo answers the "
        "Jellyfin API on one port (`url`, container port 8096) and its own API on its web port "
        "(container port 8080), e.g. `http://silo:8080`. Finmeta reads items through `url` and gets "
        "real file paths and triggers refreshes through this one. The same Silo API key (`sa_...`) "
        "is used for both."})

    @model_validator(mode="after")
    def _silo_needs_api_url(self) -> "ServerConfig":
        if self.type == "silo" and not self.silo_api_url:
            raise ValueError("server.type 'silo' needs server.silo_api_url (Silo's web port)")
        # A default name follows the server type (the UI saves every default back explicitly);
        # a name of the user's own is kept.
        if self.api_key_env in _DEFAULT_KEY_ENVS:
            self.api_key_env = f"{self.type.upper()}_API_KEY"
        return self


class PathMapping(_Strict):
    """One Jellyfin-path -> local-path translation (SPEC override O6)."""
    jellyfin: str = Field(
        description="Folder as Jellyfin sees it.",
        json_schema_extra={"help": "The folder as Jellyfin sees it, e.g. `/media`; Jellyfin's "
                                   "library settings show it. The key is called `jellyfin` for "
                                   "every server type."})
    local: str = Field(
        description="The same folder inside Finmeta's container.",
        json_schema_extra={"help": "The same folder inside Finmeta's container, e.g. `/media` or "
                                   "`/data/media`. Finmeta writes NFOs and artwork here, so it "
                                   "must be writable. Settings warns when the folder does not "
                                   "exist."})


# ---------------------------------------------------------------------------
# sources
# ---------------------------------------------------------------------------

class TmdbSource(_Strict):
    enabled: bool = Field(
        default=True,
        description="Enable TMDb as a metadata/artwork source.",
        json_schema_extra={"help": "Turn TMDb on/off. TMDb provides metadata, ratings and most "
        "artwork. On by default. Disabling it makes matching/artwork much weaker."})
    api_key_env: str = Field(
        default="TMDB_KEY",
        description="Name of the environment variable holding the TMDb API key.",
        json_schema_extra={"help": "Env var name holding your TMDb API v3 key (not the key itself). "
        "Set the key via that env var or in Settings. Get one at "
        "https://www.themoviedb.org/settings/api."})


class FanartSource(_Strict):
    enabled: bool = Field(
        default=False,
        description="Enable fanart.tv as an artwork source.",
        json_schema_extra={"tier": "basic", "help": "Turn fanart.tv on/off. Off by default; useful for extra logos and "
        "landscape art. Requires a fanart.tv key to be set."})
    api_key_env: str = Field(
        default="FANART_KEY",
        description="Name of the environment variable holding the fanart.tv API key.",
        json_schema_extra={"help": "Env var name holding your fanart.tv key (not the key itself). "
        "Get one at https://www.fanart.tv/user/apikey. Optional."})


class LocalSource(_Strict):
    enabled: bool = Field(
        default=False,
        description="Enable the local asset directory as an artwork source.",
        json_schema_extra={"tier": "basic", "help": "Use artwork files you place on disk (e.g. hand-made overlays or "
        "theme songs). Off by default. See `path` for where to put them."})
    path: str = Field(
        default="/assets",
        description="Local directory holding user-supplied artwork.",
        json_schema_extra={"tier": "basic", "help": "Directory (in the local filesystem) where you drop your own "
        "artwork assets. Only used when the local source is enabled. In the shipped container this "
        "is typically `/config/assets`."})


class OmdbSource(_Strict):
    enabled: bool = Field(
        default=False,
        description="Enable OMDb as a ratings source.",
        json_schema_extra={"tier": "basic", "help": "Turn OMDb on/off. Off by default. Provides IMDb "
        "rating, Rotten Tomatoes critic score and Metacritic score. Requires an "
        "API key (the `omdb_key` secret or env var OMDB_KEY). Responses are "
        "cached with a 7 day TTL. Get a key at https://www.omdbapi.com/apikey.aspx."})
    api_key_env: str = Field(
        default="OMDB_KEY",
        description="Name of the environment variable holding the OMDb API key.",
        json_schema_extra={"help": "Env var name holding your OMDb API key (not the "
        "key itself). Set the key via that env var or in Settings. Get a free key at "
        "https://www.omdbapi.com/apikey.aspx."})


class MdblistSource(_Strict):
    enabled: bool = Field(
        default=False,
        description="Enable MDBList as a ratings source.",
        json_schema_extra={"tier": "basic", "help": "Turn MDBList on/off. Off by default. Aggregates IMDb, Rotten "
        "Tomatoes (critic + audience), Metacritic, Trakt, Letterboxd and TMDb ratings in one call. "
        "Requires an API key (the `mdblist_key` secret or env var MDBLIST_KEY). Responses are cached "
        "with a 7 day TTL and the client is rate-limit aware."})
    api_key_env: str = Field(
        default="MDBLIST_KEY",
        description="Name of the environment variable holding the MDBList API key.",
        json_schema_extra={"help": "Env var name holding your MDBList API key (not the key itself). "
        "Set the key via that env var or in Settings. Get a key at https://api.mdblist.com. Free "
        "tier is 1,000 requests/day."})


class ImdbDatasetsSource(_Strict):
    enabled: bool = Field(
        default=False,
        description="Enable IMDb bulk datasets as a ratings source.",
        json_schema_extra={"help": "Turn the IMDb bulk dataset on/off. Off by default. Downloads "
        "IMDb's `title.ratings.tsv.gz` (at most once per 24h), indexes it by tconst and provides the "
        "IMDb rating + vote count with no API key. Note: this is the IMDb non-commercial dataset — "
        "see the IMDb datasets help in the External services tab for the licence."})


class MediaAppInstance(_Strict):
    name: str = Field(
        description="Unique instance name (e.g. `Radarr`, `Sonarr4K`).",
        json_schema_extra={"help": "A unique name for this Sonarr/Radarr instance, e.g. `Radarr` or "
        "`Sonarr4K`. Used to identify the instance and to look up the secret holding its API key."})
    url: str = Field(
        description="Instance URL (scheme + host + port).",
        json_schema_extra={"help": "The address of this Sonarr/Radarr instance, e.g. "
        "`http://192.168.1.10:7878`. Same container/`localhost` caveat as the Jellyfin URL: inside a "
        "container use the LAN IP or the container name."})
    api_key: str = Field(
        description="Name of the secret holding this instance's API key.",
        json_schema_extra={"help": "The *name* of the secret that holds this instance's API key "
        "(e.g. `radarr_key`). The key value is set in Settings and never stored here — only this "
        "name lives in the config."})
    timeout: float = Field(
        default=30.0,
        gt=0,
        description="Per-request timeout, in seconds.",
        json_schema_extra={"help": "How long to wait, in seconds, for each request to this instance "
        "before giving up (default 30)."})
    verify_ssl: bool = Field(
        default=True,
        description="Verify TLS certificates for https connections.",
        json_schema_extra={"help": "Verify the server's TLS certificate for `https` URLs (default "
        "on). Turn off only for a trusted self-signed cert."})
    enabled: bool = Field(
        default=True,
        description="Include this instance in Sonarr/Radarr operations.",
        json_schema_extra={"help": "Turn this instance on/off without removing it. Disabled "
        "instances are skipped by the Sonarr/Radarr integration but still show up in Settings."})


class MediaAppsConfig(_Strict):
    sonarr: List[MediaAppInstance] = Field(
        default_factory=list,
        description="Sonarr instances.",
        json_schema_extra={"help": "Your Sonarr instances (e.g. `Sonarr`, `Sonarr4K`). Each has a "
        "url, the name of the secret holding its API key, timeout, verify_ssl and enabled."})
    radarr: List[MediaAppInstance] = Field(
        default_factory=list,
        description="Radarr instances.",
        json_schema_extra={"help": "Your Radarr instances (e.g. `Radarr`, `Radarr4K`). Each has a "
        "url, the name of the secret holding its API key, timeout, verify_ssl and enabled."})

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_instances(cls, data):
        """Migrate the legacy single ``instances`` list (config shape only) into
        the ``sonarr``/``radarr`` lists. Instances whose name mentions Sonarr go
        to sonarr; everything else to radarr. The old key is dropped."""
        if isinstance(data, dict) and "instances" in data:
            inst = data.pop("instances") or []
            sonarr: List[dict] = []
            radarr: List[dict] = []
            for i in inst:
                (sonarr if "sonarr" in str(i.get("name", "")).lower() else radarr).append(i)
            data.setdefault("sonarr", sonarr)
            data.setdefault("radarr", radarr)
        return data

    @model_validator(mode="after")
    def _check_unique_names(self):
        """Names must be unique within each kind (Sonarr / Radarr)."""
        for kind in ("sonarr", "radarr"):
            names = [i.name for i in getattr(self, kind)]
            dupes = sorted({n for n in names if names.count(n) > 1})
            if dupes:
                raise ValueError(
                    f"media_apps.{kind}: duplicate instance name(s): "
                    + ", ".join(repr(d) for d in dupes)
                    + " — names must be unique within a kind")
        return self


class SourcesConfig(_Strict):
    tmdb: TmdbSource = Field(
        default_factory=TmdbSource,
        description="TMDb source settings.",
        json_schema_extra={"help": "Settings for the TMDb source (enabled + which env var holds the "
        "key). See the TMDb help in the External services tab."})
    fanart: FanartSource = Field(
        default_factory=FanartSource,
        description="fanart.tv source settings.",
        json_schema_extra={"help": "Settings for the fanart.tv source (enabled + which env var holds "
        "the key). See the fanart.tv help in the External services tab."})
    local: LocalSource = Field(
        default_factory=LocalSource,
        description="Local asset source settings.",
        json_schema_extra={"help": "Settings for the local on-disk artwork source (enabled + path). "
        "Use this to supply your own artwork files."})
    omdb: OmdbSource = Field(
        default_factory=OmdbSource,
        description="OMDb ratings source settings.",
        json_schema_extra={"help": "Settings for the OMDb ratings source (enabled + which env var "
        "holds the key). See the OMDb help in the External services tab."})
    mdblist: MdblistSource = Field(
        default_factory=MdblistSource,
        description="MDBList ratings source settings.",
        json_schema_extra={"help": "Settings for the MDBList ratings source (enabled + which env var "
        "holds the key). See the MDBList help in the External services tab."})
    imdb_datasets: ImdbDatasetsSource = Field(
        default_factory=ImdbDatasetsSource,
        description="IMDb bulk-dataset ratings source settings.",
        json_schema_extra={"help": "Settings for the IMDb bulk-dataset ratings source (enabled). No "
        "key — it downloads IMDb's public title.ratings dataset. See the IMDb datasets help."})
    field_sources: Dict[str, List[str]] = Field(
        default_factory=lambda: {
            "rating_imdb": ["mdblist", "omdb", "imdb_datasets", "jellyfin"],
            "rating_rt_critic": ["mdblist", "omdb", "jellyfin"],
            "rating_rt_audience": ["mdblist"],
            "rating_metacritic": ["mdblist", "omdb"],
            "rating_tmdb": ["mdblist", "tmdb"],
            "rating_trakt": ["mdblist"],
            "rating_letterboxd": ["mdblist"],
        },
        description=(
            "Per-rating-field precedence: an ordered list of provider names. "
            "The first provider that has a non-None value wins. "
            "Valid field names: rating_imdb, rating_rt_critic, rating_rt_audience, "
            "rating_metacritic, rating_tmdb, rating_trakt, rating_letterboxd. "
            "Valid provider names: mdblist, omdb, imdb_datasets, jellyfin, tmdb."
        ),
        json_schema_extra={"help": (
            "Which provider supplies each rating value, in priority order. The first "
            "provider in the list that has a value for the item wins. Defaults: "
            "`rating_imdb: [mdblist, omdb, imdb_datasets, jellyfin]`, "
            "`rating_rt_critic: [mdblist, omdb, jellyfin]`, `rating_metacritic: "
            "[mdblist, omdb]`, `rating_tmdb: [mdblist, tmdb]`, and `rating_rt_audience`, "
            "`rating_trakt`, `rating_letterboxd` all default to `[mdblist]`. Reorder these in the "
            "Rating sources tab; only providers that can supply a rating appear for that field."
        )},
    )
    precedence: List[str] = Field(
        default_factory=lambda: ["local", "fanart", "tmdb"],
        description="Order in which sources are consulted; first hit wins.",
        json_schema_extra={"help": "For each artwork kind, sources are tried in this order and the "
        "first one that has a candidate wins. Default `[local, fanart, tmdb]`. Only names that are "
        "configured may appear."})

    _VALID: ClassVar[set] = {"local", "fanart", "tmdb", "omdb"}
    _FIELD_SOURCE_FIELDS: ClassVar[set] = {
        "rating_imdb", "rating_rt_critic", "rating_rt_audience", "rating_metacritic",
        "rating_tmdb", "rating_trakt", "rating_letterboxd",
    }
    _FIELD_SOURCE_PROVIDERS: ClassVar[set] = {
        "mdblist", "omdb", "imdb_datasets", "jellyfin", "tmdb",
    }

    @field_validator("field_sources")
    @classmethod
    def _check_field_sources(cls, v: Dict[str, List[str]]) -> Dict[str, List[str]]:
        for field_name, providers in v.items():
            if field_name not in cls._FIELD_SOURCE_FIELDS:
                raise ValueError(
                    f"unknown rating field {field_name!r}; "
                    f"must be one of {sorted(cls._FIELD_SOURCE_FIELDS)}")
            for prov in providers:
                if prov not in cls._FIELD_SOURCE_PROVIDERS:
                    raise ValueError(
                        f"unknown provider {prov!r} in field_sources[{field_name!r}]; "
                        f"must be one of {sorted(cls._FIELD_SOURCE_PROVIDERS)}")
        return v

    @field_validator("precedence")
    @classmethod
    def _check_precedence(cls, v: List[str]) -> List[str]:
        for name in v:
            if name not in cls._VALID:
                raise ValueError(f"unknown source {name!r} in precedence; must be one of {sorted(cls._VALID)}")
        if len(set(v)) != len(v):
            raise ValueError("duplicate source in precedence")
        return v


# ---------------------------------------------------------------------------
# libraries (profiles)
# ---------------------------------------------------------------------------

class Metadata(_Strict):
    enabled: bool = Field(
        default=True,
        description="Write a sidecar .nfo with metadata for this library.",
        json_schema_extra={"help": "When on, Finmeta writes a metadata NFO (title, overview, rating, "
        "genres, etc.) next to each item. On by default. Disable to leave metadata untouched."})
    fields: Optional[List[str]] = Field(
        default=None,
        description="Which metadata fields to write (None = the sensible default set).",
        json_schema_extra={"help": "Restrict which metadata fields go into the NFO, e.g. "
        "`[title, overview, rating]`. Leave empty/null for the default set (title, originaltitle, "
        "overview, tagline, year, genres, studios, rating). Unknown field names are an error."})



def _check_cron_expr(v: str) -> str:
    """Validate with the parser the scheduler itself uses (croniter accepted
    `@daily` and 6-field forms that APScheduler then refused at startup)."""
    from apscheduler.triggers.cron import CronTrigger
    try:
        CronTrigger.from_crontab(v, timezone="UTC")
    except ValueError:
        raise ValueError(f"invalid cron expression: {v!r}") from None
    return v


class ArtworkSelection(_Strict):
    """Which candidate is picked automatically per artwork kind (S9d4a)."""
    preset: Literal["best_rated", "random_top_n"] = Field(
        default="best_rated",
        description="How the automatic choice is made among candidates.",
        json_schema_extra={"tier": "basic", "help": "`best_rated` (default) takes the "
                                                    "highest-rated candidate (TMDb vote average, "
                                                    "vote count breaks ties). `random_top_n` picks"
                                                    " one of the top N, the same one every run "
                                                    "until you press Reshuffle. Keep `best_rated` "
                                                    "unless you want variety."})
    top_n: int = Field(
        default=3, ge=1, le=50,
        description="How many of the best candidates `random_top_n` may choose from.",
        json_schema_extra={"tier": "advanced", "help": "For the `random_top_n` preset: how many of the best-ranked "
        "candidates are eligible for the (deterministic) pick. Default 3."})


class PosterRotation(_Strict):
    """Automatically reshuffle+reapply the poster of a library's top-rated
    items on a cron schedule (S9d6), so the best items' artwork visibly
    changes over time instead of staying static forever.

    Only has a visible effect once ``artwork_selection`` for the library
    resolves to ``random_top_n`` with ``top_n >= 2`` (there must be more than
    one candidate poster to rotate between) -- enabling this field forces
    that via ``_LibraryBase._apply_poster_rotation_requirements`` below,
    rather than silently doing nothing.
    """
    enabled: bool = Field(
        default=False,
        description="Rotate the poster of this library's top-rated items weekly (or per `cron`).",
        json_schema_extra={"help": "When on, a scheduled job reshuffles and reapplies the poster "
        "of this library's `item_count` highest-rated items on the `cron` schedule. Off by "
        "default -- opt in per library."})
    item_count: int = Field(
        default=5, ge=1, le=1000,
        description="How many of the library's highest-rated items get rotated.",
        json_schema_extra={"help": "The N highest-rated items (by Jellyfin's `CommunityRating`) "
        "in this library whose poster gets reshuffled+reapplied each run (1-1000). Default 5. "
        "Each item is its own apply run, so large values take a while."})
    cron: str = Field(
        default="0 4 * * 0",
        description="Cron expression for when the rotation runs.",
        json_schema_extra={"help": "A 5-field cron expression, default `0 4 * * 0` (Sundays "
        "04:00). Same syntax as the Schedules tab."})

    @field_validator("cron")
    @classmethod
    def _check_cron(cls, v: str) -> str:
        return _check_cron_expr(v)


class MovieArtwork(_Strict):
    poster: bool = Field(
        default=False,
        description="Write a poster file.",
        json_schema_extra={"help": "Write a `poster.jpg` next to the movie (the 2:3 main artwork). "
        "Off by default; turn on to have Finmeta manage posters."})
    backdrop: bool = Field(
        default=False,
        description="Write a backdrop/landscape file.",
        json_schema_extra={"help": "Write a `fanart.jpg`/backdrop (the 16:9 landscape artwork). Off "
        "by default."})
    logo: bool = Field(
        default=False,
        description="Write a logo file.",
        json_schema_extra={"help": "Write a `logo.png` (transparent title logo). Off by default. "
        "Mostly useful for TV; rarely available for movies."})
    landscape: bool = Field(
        default=False,
        description="Write a separate landscape image.",
        json_schema_extra={"help": "Write a `landscape.jpg`. Distinct from `backdrop` on some "
        "layouts. Off by default."})


class TvArtwork(_Strict):
    poster: bool = Field(
        default=False,
        description="Write a poster file.",
        json_schema_extra={"help": "Write a show `poster.jpg` (2:3). Off by default."})
    backdrop: bool = Field(
        default=False,
        description="Write a backdrop/landscape file.",
        json_schema_extra={"help": "Write a show `fanart.jpg`/backdrop (16:9). Off by default."})
    logo: bool = Field(
        default=False,
        description="Write a logo file.",
        json_schema_extra={"help": "Write a show `logo.png` (transparent title logo). Off by default. "
        "Very useful for TV shows."})
    season_posters: bool = Field(
        default=False,
        description="Let you pick a poster per season.",
        json_schema_extra={"help": "Shows every season of a series under Candidates, where you can pick "
        "a poster for it. Finmeta writes the one you picked as `seasonXX-poster.jpg` in the show "
        "folder, without overlay badges. Nothing is picked automatically: a season you have not "
        "chosen a poster for is left alone. Off by default."})
    season_badges: bool = Field(
        default=False,
        description="Put the overlay badges on the current season's poster too.",
        json_schema_extra={"help": "In \"Recently added\", a new episode's card shows its SEASON's "
        "poster, not the show poster, so it shows no badges (Jellyfin, Emby and Silo alike). With "
        "this on, Finmeta also draws the show's badges on the poster of the season that is airing "
        "now, for shows that are still running. That means more writes: one extra "
        "`seasonXX-poster.jpg` per running show, written again whenever its badges change. If the "
        "season has no poster file, TMDb's season poster is used (or the show poster). When the "
        "next season starts, the show ends or you turn this off, the older season poster gets its "
        "original back. Needs overlays for this library. Off by default."})
    episode_thumbs: bool = Field(
        default=False,
        description="Not used yet (no effect).",
        json_schema_extra={"tier": "expert", "help": "Not used yet: Finmeta does not write episode"
                                                     " thumbnails, so this switch has no effect. "
                                                     "Leave it off. It does not affect overlays "
                                                     "either: the server draws episode cards from "
                                                     "the season or show poster."})


class _LibraryBase(_Strict):
    metadata: Metadata = Field(
        default_factory=Metadata,
        description="Metadata (NFO) settings for this library.",
        json_schema_extra={"help": "Whether Finmeta writes NFO files (`movie.nfo`, `tvshow.nfo`) "
                                   "for this library, and which fields go into them. On by "
                                   "default. Finmeta never overwrites an NFO that Sonarr, Radarr, "
                                   "the media server or a person wrote: it only writes NFOs that "
                                   "are missing or its own."})
    artwork: "MovieArtwork | TvArtwork" = Field(
        default_factory=MovieArtwork,
        description="Artwork settings for this library.",
        json_schema_extra={"help": "Which artwork files to write for this library (poster, backdrop, "
        "logo, ...). The exact available options depend on the library type (movies vs tvshows). "
        "All off by default."})
    theme_song: bool = Field(
        default=False,
        description="Copy the show's theme song from the local asset dir.",
        json_schema_extra={"help": "Copies a theme song for each show from your local asset folder"
                                   " (`<asset folder>/<TMDb id>/theme.mp3`) into the show folder, "
                                   "so the server plays it while you browse. Finmeta never "
                                   "downloads theme songs. Off by default; turn it on only if your"
                                   " asset folder has them."})
    enabled: bool = Field(
        default=False,
        description="Whether this library is managed at all.",
        json_schema_extra={"help": "Turn this library on/off. Libraries that appear in Jellyfin but are "
        "not mentioned in config stay off and untouched (anime libraries included). Default `false` so a "
        "newly added Jellyfin library never gets written to until you explicitly enable it."})
    overlay_profile: Optional[str] = Field(
        default=None,
        description="Name of the overlay profile applied to this library's items.",
        json_schema_extra={"help": "Which named overlay profile (from `overlays.profiles`) is applied to "
        "this library's items during plan/apply. A profile supplies the overlay element list plus per-"
        "element style/format-rule overrides. Leave unset for no overlays at all. Unknown names are a "
        "config error."})
    overlays: List[str] = Field(
        default_factory=list,
        description="Deprecated: overlay element names (use overlay_profile instead).",
        json_schema_extra={"deprecated": True,
        "help": "Old setting, kept so older configs still load. Use the library's overlay profile "
                "instead. When an old config has a list here and no profile, Finmeta turns the "
                "list into a profile named `<library>-auto` when it loads the config. Leave it "
                "empty."})


    artwork_selection: Optional[ArtworkSelection] = Field(
        default=None,
        description="Per-library automatic artwork selection (None = inherit global).",
        json_schema_extra={"help": "Override the global `artwork_selection` for this library. "
        "Leave unset to inherit the global preset/top_n."})

    artwork_write_method: Optional[Literal["sidecar"]] = Field(
        default=None,
        description="Per-library artwork write method override (None = inherit global).",
        json_schema_extra={"help": "Per-library override of `artwork_write_method`. `sidecar` is "
                                   "the only method, so there is nothing to override: leave this "
                                   "unset. It is kept only so older configs that set it still "
                                   "load."})

    poster_rotation: PosterRotation = Field(
        default_factory=PosterRotation,
        description="Scheduled poster reshuffle for this library's top-rated items.",
        json_schema_extra={"help": "Gives this library's highest-rated titles a fresh poster on a "
                                   "timer, picked from their top candidates. Off by default. "
                                   "`item_count` sets how many titles (default 5), `cron` when it "
                                   "runs (default Sundays 04:00)."})

    @model_validator(mode="after")
    def _apply_poster_rotation_requirements(self) -> "_LibraryBase":
        """Rotation only does anything visible with random_top_n/top_n>=2,
        so enabling it auto-fixes the selection rather than silently no-op."""
        if self.poster_rotation.enabled:
            sel = self.artwork_selection or ArtworkSelection()
            sel.preset = "random_top_n"
            if sel.top_n < 2:
                sel.top_n = 3
            self.artwork_selection = sel
        return self


class MovieLibrary(_LibraryBase):
    type: Literal["movies"] = Field(
        description="Library type discriminator (must be `movies`).",
        json_schema_extra={"help": "Fixed value `movies`. Tells Finmeta this library is a movie "
        "library and selects the movie artwork options."})
    artwork: MovieArtwork = Field(
        default_factory=MovieArtwork,
        description="Movie artwork settings.",
        json_schema_extra={"help": "Movie artwork options (poster, backdrop, logo, landscape). See "
        "each option's help."})


class TvLibrary(_LibraryBase):
    type: Literal["tvshows"] = Field(
        description="Library type discriminator (must be `tvshows`).",
        json_schema_extra={"help": "Fixed value `tvshows`. Tells Finmeta this library is a TV "
        "library and selects the TV artwork options."})
    artwork: TvArtwork = Field(
        default_factory=TvArtwork,
        description="TV artwork settings.",
        json_schema_extra={"help": "Which artwork files Finmeta writes for this TV library: "
                                   "poster, backdrop, logo, landscape and season posters (picked "
                                   "by hand per season). Each is off until you turn it on. A good "
                                   "start is poster and logo; turn on backdrop if your server's "
                                   "theme shows backgrounds."})


LibraryConfig = Annotated[
    Union[MovieLibrary, TvLibrary],
    Field(discriminator="type"),
]


# ---------------------------------------------------------------------------
# overlays
# ---------------------------------------------------------------------------

class OverlayStyle(_Strict):
    position: str = Field(
        default="top_left",
        description="Base corner/edge for the overlay block.",
        json_schema_extra={"help": "Where badges are anchored by default, e.g. `top_left` or "
                                   "`bottom_left`. Each element can get its own position in the "
                                   "Overlay Studio. Default `top_left`."})
    margin: int = Field(
        default=20,
        description="Pixel margin from the poster edge.",
        json_schema_extra={"help": "Distance (in pixels) between the overlay and the poster edge. "
        "Default 20."})
    font_size: int = Field(
        default=42,
        description="Base font size (pixels).",
        json_schema_extra={"help": "Base font size in pixels for overlay text. Default 42. Scale it "
        "up for very wide posters. Per-element overrides live in the Overlay editor."})
    bg: str = Field(
        default="#000000B0",
        description="Backdrop color (hex, with optional alpha).",
        json_schema_extra={"help": "Background/plate color behind overlay text, hex with 8 digits for "
        "alpha (`#RRGGBBAA`). Default `#000000B0` = 69% opaque black."})
    fg: str = Field(
        default="#FFFFFF",
        description="Foreground/text color (hex).",
        json_schema_extra={"help": "Text color for overlays, hex `#RRGGBB`. Default `#FFFFFF` (white)."})
    radius: int = Field(
        default=12,
        description="Corner radius of the backdrop plate (pixels).",
        json_schema_extra={"help": "Corner rounding (pixels) of the semi-transparent plate behind "
        "overlay text. Default 12. 0 = sharp corners."})


_LOGO_PACKS = ("none", "kometa", "custom")


class StatusOverlayConfig(_Strict):
    """S9g1/K7a: TV show status (from Sonarr) -- overlay element + optional collections."""
    recent_days: int = Field(
        default=14,
        ge=0,
        description="How many days a just-aired premiere/finale still counts as 'just happened'.",
        json_schema_extra={"tier": "advanced", "help": "Controls the *_aired statuses (new_season_started, "
        "season_finale_aired, final_episode_aired): an episode that aired more than this many days "
        "ago no longer counts as 'just happened' and the show falls back to a plain status "
        "(returning/ended) instead. Default 14."})
    date_style: Literal["relative", "classic", "weekday"] = Field(
        default="relative",
        description="How a dated status (e.g. 'NEW SEASON') shows its date on the badge.",
        json_schema_extra={"tier": "advanced", "help": "`relative` (default): TODAY/TOMORROW for the next two days, "
        "the weekday name for days 2-6 out, else DD.MM. `classic`: always DD.MM, regardless of how "
        "far away the date is. `weekday`: always the weekday name (e.g. 'MONDAY'), never a numeric "
        "date or TODAY/TOMORROW -- ambiguous beyond a week out (operator's choice to accept that)."})
    create_collections: bool = Field(
        default=False,
        description="Also create a Jellyfin collection per status (e.g. 'New Season Soon').",
        json_schema_extra={"tier": "advanced", "help": "Off by default. When on, every TV show "
                                                       "with a status (see the `status` overlay "
                                                       "element) joins a collection named after "
                                                       "that status, one collection per status "
                                                       "present, kept in sync like your other "
                                                       "collections. Rename a status's collection "
                                                       "with `collection_names`."})
    collection_names: Dict[str, str] = Field(
        default_factory=dict,
        description="Override the default collection name for a status (status key -> name).",
        json_schema_extra={"help": "Only used when `create_collections` is on. Maps a status key "
        "(e.g. `new_season_soon`, `returning`, `ended`) to a custom Jellyfin collection name; any "
        "status not listed here uses a title-cased default (e.g. `new_season_soon` -> "
        "'New Season Soon')."})


class TrendingListConfig(_Strict):
    """S9g2/K7b: one MDBList list to mirror into a Jellyfin collection."""
    url: str = Field(
        description="Public MDBList list URL, e.g. https://mdblist.com/lists/<user>/<slug>.",
        json_schema_extra={"help": "The list's public page URL on mdblist.com (open the list on "
        "mdblist.com and copy the address bar). MDBList's own 'Popular Lists' page has ready-made "
        "Trakt Trending Movies/TV Shows mirrors you can point at directly."})
    collection_name: str = Field(
        description="Jellyfin collection name to create/sync from this list.",
        json_schema_extra={"help": "The collection on the media server that this list fills. Only "
                                   "titles already in a managed library (matched by TMDb id) are "
                                   "added; titles you do not have are skipped, never downloaded."})
    limit: int = Field(
        default=0,
        ge=0,
        description="Max items to pull from the list (0 = the list's own size).",
        json_schema_extra={"help": "Cap how many of the list's (already-ranked) items to fetch. "
        "0 = no cap."})
    rank_overlay: bool = Field(
        default=False,
        description="Tag this list's top 10 matched items with their rank for the trending_rank element.",
        json_schema_extra={"help": "When on, items ranked 1-10 on this list get a '#<rank>' value for "
        "the `trending_rank` overlay element (e.g. a TOP 10 badge). Off by default. When more than "
        "one list has this on, the FIRST list (in config order) that ranks an item wins."})


class TrendingConfig(_Strict):
    """S9g2/K7b: trending collections + optional TOP 10 rank overlay, via MDBList."""
    lists: List[TrendingListConfig] = Field(
        default_factory=list,
        description="MDBList lists to mirror as Jellyfin collections.",
        json_schema_extra={"help": "Requires `sources.mdblist.enabled` and a saved MDBList API key "
        "(the `mdblist_key` secret). Each entry is one public MDBList list, mirrored into one "
        "Jellyfin collection of matched library items; optionally also tags its top 10 with a rank "
        "for the `trending_rank` overlay element."})


class OverlaysConfig(_Strict):
    logo_packs: List[Literal["none", "kometa", "custom"]] = Field(
        default_factory=list,
        description="Overlay logo packs in priority order (first match wins).",
        json_schema_extra={"help": "Logo sources for rating badges and resolution/HDR/audio image "
        "badges, in priority order — the first pack that has an image for a badge wins. `kometa` "
        "uses the pack installed via the Install-Kometa-logos button into "
        "`<config>/assets/logos/kometa/`. `custom` reads flat files from "
        "`<config>/assets/logos/<key>.png` (your own artwork). Leave empty (or use no sources) to "
        "draw text pills only. Missing images always fall back to the current text pill."})

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_logo_pack(cls, data):
        """Accept legacy single-value ``logo_pack`` as a one-entry list."""
        if isinstance(data, dict) and "logo_packs" not in data and "logo_pack" in data:
            v = data.pop("logo_pack")
            data["logo_packs"] = [v] if v else []
        return data

    @property
    def logo_pack(self) -> str:
        """Legacy accessor: first source or ``none`` (read-only, for old callers)."""
        return self.logo_packs[0] if self.logo_packs else "none"
    format_rules: Dict[str, List[dict]] = Field(
        default_factory=dict,
        description="Per-category K9 overlay detection rules; empty uses K9 defaults.",
        json_schema_extra={
            "help": ("Conditional badge detection (K9): resolution/HDR/audio badges are drawn only when an enabled rule matches the item's MediaStreams; no match means no badge. Leave empty to use built-in Kometa-style defaults. Editable in the Overlay editor's Format rules section: toggle a rule on/off or change its priority; conditions and labels are read-only."),
        })

    @field_validator("format_rules")
    @classmethod
    def _check_format_rules(cls, v: Dict[str, List[dict]]) -> Dict[str, List[dict]]:
        """Server-side validation for overlays.format_rules (K9).

        Categories must be known; each rule needs a unique non-empty key, a
        non-empty match expression and label, an integer priority >= 0 and a
        boolean enabled flag. Raises ValueError -> 400 on PUT /api/config.
        """
        from finmeta.engine.format_rules import DEFAULT_FORMAT_RULES
        allowed = set(DEFAULT_FORMAT_RULES)
        for cat, rules in v.items():
            if cat not in allowed:
                raise ValueError(
                    f"unknown format-rule category {cat!r}; expected one of {sorted(allowed)}")
            if not isinstance(rules, list):
                raise ValueError(f"format_rules[{cat!r}] must be a list")
            seen: set = set()
            for i, rule in enumerate(rules):
                if not isinstance(rule, dict):
                    raise ValueError(f"format_rules[{cat!r}][{i}] must be a mapping")
                key = str(rule.get("key") or "").strip()
                if not key:
                    raise ValueError(f"format_rules[{cat!r}][{i}] has an empty key")
                if key in seen:
                    raise ValueError(f"duplicate rule key {key!r} in format_rules[{cat!r}]")
                seen.add(key)
                if not str(rule.get("match") or "").strip():
                    raise ValueError(f"format_rules[{cat!r}][{i}] ({key}) has an empty match condition")
                if not str(rule.get("label") or "").strip():
                    raise ValueError(f"format_rules[{cat!r}][{i}] ({key}) has an empty label")
                prio = rule.get("priority", 0)
                if isinstance(prio, bool) or not isinstance(prio, int) or prio < 0:
                    raise ValueError(f"format_rules[{cat!r}][{i}] ({key}) priority must be an integer >= 0")
                if not isinstance(rule.get("enabled", True), bool):
                    raise ValueError(f"format_rules[{cat!r}][{i}] ({key}) enabled must be a boolean")
        return v
    style: OverlayStyle = Field(
        default_factory=OverlayStyle,
        description="Base overlay style (position, fonts, colors).",
        json_schema_extra={"help": "The base look every badge starts from: anchor position, "
                                   "margin, font size, colours and corner radius. Elements and "
                                   "saved styles can override it in the Overlay Studio. Badges are"
                                   " always drawn on the original poster, so running again never "
                                   "stacks them."})
    user_styles: Dict[str, dict] = Field(
        default_factory=dict,
        description="User-edited overlay style documents, keyed by name.",
        json_schema_extra={"help": "Named overlay styles saved from the Overlay editor. Each value "
        "is a full style document (base settings + per-element overrides); presets are always cloned "
        "into this map before editing so built-in presets stay read-only."})
    profiles: Dict[str, dict] = Field(
        default_factory=dict,
        description="Named overlay profiles; libraries reference one by name.",
        json_schema_extra={"help": "Named overlay profiles (K8/D2). A library's `overlay_profile` "
        "points at one of these names. Each profile may set: `style` (a full style document merged over "
        "`overlays.style`), `format_rules` (per-category K9 rule overrides merged over "
        "`overlays.format_rules`), and `elements` (the overlay element list, falling back to the "
        "library's `overlays` when absent). Libraries with no profile get no overlays. YAML-editable; "
        "unknown keys are an error."})
    stream_batch_size: int = Field(
        default=50, ge=1, le=500,
        description="Items per /Items?Ids= batch when fetching MediaStreams.",
        json_schema_extra={"help": "Apply/plan fetches MediaStreams in batches of this many item IDs "
        "per `GET /Items?Ids=a,b,c` request instead of one request per item. Default 50 (1-500). "
        "N items use ceil(N/batch) requests."})

    @field_validator("profiles")
    @classmethod
    def _check_profiles(cls, v: Dict[str, dict]) -> Dict[str, dict]:
        """Server-side validation for overlays.profiles (K8/D3).

        Each profile may set ``packs`` (list of pack names) and
        ``pack_overrides`` — the D3 shape is exactly
        ``{<pack>: {<category>: {"enabled": <bool>}}}``. Anything else, e.g.
        the old flat ``{<category>: false}`` shape, fails validation with a
        message naming the bad key instead of being silently ignored at
        plan/preview time (SPEC S9 D3).
        """
        for name, prof in v.items():
            if not isinstance(prof, dict):
                raise ValueError(f"overlays.profiles[{name!r}] must be a mapping")
            overrides = prof.get("pack_overrides")
            if overrides is None:
                continue
            if not isinstance(overrides, dict):
                raise ValueError(
                    f"overlays.profiles[{name!r}].pack_overrides must be a "
                    f"mapping of pack -> category -> enabled")
            for pack, cats in overrides.items():
                if not isinstance(cats, dict):
                    raise ValueError(
                        f"overlays.profiles[{name!r}].pack_overrides[{pack!r}] "
                        f"must be a mapping of category -> {{enabled: bool}} "
                        f"(got {type(cats).__name__}); the old flat "
                        f"pack_overrides.<category>.<bool> shape is not valid")
                for cat, ov in cats.items():
                    if not isinstance(ov, dict) or set(ov) != {"enabled"} \
                            or not isinstance(ov.get("enabled"), bool):
                        raise ValueError(
                            f"overlays.profiles[{name!r}].pack_overrides"
                            f"[{pack!r}][{cat!r}] must be exactly "
                            f"{{enabled: bool}}")
        return v



# ---------------------------------------------------------------------------
# collections + playlists
# ---------------------------------------------------------------------------

class Filter(_Strict):
    year_from: Optional[int] = Field(
        default=None,
        description="Minimum release year (inclusive).",
        json_schema_extra={"help": "Only include items released in this year or later. Empty = no "
        "lower bound."})
    year_to: Optional[int] = Field(
        default=None,
        description="Maximum release year (inclusive).",
        json_schema_extra={"help": "Only include items released in this year or earlier. Empty = no "
        "upper bound."})
    min_rating: Optional[float] = Field(
        default=None,
        description="Minimum rating threshold (0-10 scale).",
        json_schema_extra={"help": "Only include items with at least this TMDb rating (0-10). "
        "Empty = no minimum."})
    genres: Optional[List[str]] = Field(
        default=None,
        description="Restrict to these genres (match any).",
        json_schema_extra={"help": "Only include items with any of these genres (case-insensitive, "
        "match any). Empty = any genre."})
    studios: Optional[List[str]] = Field(
        default=None,
        description="Restrict to these studios (match any).",
        json_schema_extra={"help": "Only include items made by any of these production companies, named as on "
        "TMDb (case-insensitive, whole name). Empty = any studio."})
    networks: Optional[List[str]] = Field(
        default=None,
        description="Restrict to these TV networks (match any).",
        json_schema_extra={"help": "Only include shows from any of these networks or streaming services, named "
        "as on TMDb (case-insensitive, whole name). Movies have no network, so none match. Empty = "
        "any network."})
    actors: Optional[List[str]] = Field(
        default=None,
        description="Restrict to titles with these actors (match any).",
        json_schema_extra={"help": "Only include titles with any of these people in the cast, named as on TMDb "
        "(case-insensitive, whole name). Costs one extra TMDb request per title the first time; the "
        "answer is kept for a week. Empty = any cast."})
    directors: Optional[List[str]] = Field(
        default=None,
        description="Restrict to these directors (match any).",
        json_schema_extra={"help": "Only include titles by any of these directors, named as on TMDb "
        "(case-insensitive, whole name). For shows this also matches creators. Same extra lookup "
        "as `actors`. Empty = any director."})


class _CollectionBase(_Strict):
    name: str = Field(
        description="Display name of the collection.",
        json_schema_extra={"help": "The name shown in Jellyfin for this collection. Must be unique "
        "among collections you define."})
    library: str = Field(
        description="Library this collection is built from.",
        json_schema_extra={"help": "The library (key from `libraries`) whose items are used to build "
        "this collection. Must reference a configured library."})
    filter: Optional[Filter] = Field(
        default=None,
        description="Optional filter applied to the library items.",
        json_schema_extra={"help": "Optional constraints (years, rating, genres, studios, networks, "
        "actors, directors) applied on top of the library. Required for `filter`-type collections; ignored for `tmdb_collection`."})


class TmdbCollection(_CollectionBase):
    type: Literal["tmdb_collection"] = Field(
        description="Collection type discriminator (TMDb collection).",
        json_schema_extra={"help": "Not supported: Finmeta never builds this type. It is only "
        "accepted so older config files still load. For film series, use the Franchise "
        "collections preset instead."})
    min_items: int = Field(
        default=2,
        description="Not used (no effect).",
        json_schema_extra={"help": "Not used: `tmdb_collection` entries are never built."})


class FilterCollection(_CollectionBase):
    type: Literal["filter"] = Field(
        description="Collection type discriminator (filter-based).",
        json_schema_extra={"help": "Fixed value `filter`. Builds a collection from library items that "
        "match the `filter`. The `filter` is required for this type."})
    filter: Filter = Field(
        description="Filter that defines membership.",
        json_schema_extra={"help": "The rules that select which "
        "library items belong to this collection. Required for `filter` collections."})


class ListCollection(_CollectionBase):
    type: Literal["list"] = Field(
        description="Collection type discriminator (explicit TMDb id list).",
        json_schema_extra={"help": "Fixed value `list`. Builds a collection from an explicit list of "
        "TMDb ids. Useful for curated, hand-picked collections."})
    tmdb_ids: List[int] = Field(
        description="List of TMDb item ids to include.",
        json_schema_extra={"help": "Explicit TMDb numeric ids to include, e.g. `[27205, 157336, "
        "155]`. Each is matched against library items; unmatched ids are skipped."})


CollectionConfig = Annotated[
    Union[TmdbCollection, FilterCollection, ListCollection],
    Field(discriminator="type"),
]


class Playlist(_Strict):
    name: str = Field(
        description="Display name of the playlist.",
        json_schema_extra={"help": "The name shown in Jellyfin for this playlist. Must be unique among "
        "playlists you define."})
    user: str = Field(
        description="Jellyfin username the playlist is created for.",
        json_schema_extra={"help": "The user on the media server who owns the playlist and sees it. "
        "The name must exist there."})
    library: str = Field(
        description="Library the playlist is built from.",
        json_schema_extra={"help": "The movie library (key from `libraries`) whose items fill the "
        "playlist. TV libraries are skipped: the server would add every episode of a show."})
    filter: Optional[Filter] = Field(
        default=None,
        description="Optional filter selecting playlist items.",
        json_schema_extra={"help": "Optional rules, the same as for collections, selecting "
        "which items fill the playlist. Empty = all items in the library."})
    limit: int = Field(
        default=20,
        description="Maximum number of items in the playlist.",
        json_schema_extra={"help": "Cap on how many items go into the playlist. Default 20."})
    sort: str = Field(
        default="rating_desc",
        description="Sort order for the playlist.",
        json_schema_extra={"help": "How items are ordered in the playlist, e.g. `rating_desc` (best "
        "first), `rating_asc`, `year_desc`, `year_asc`, `title`. Default `rating_desc`."})


# ---------------------------------------------------------------------------
# schedules
# ---------------------------------------------------------------------------

class BackupConfig(_Strict):
    """Backup bundle settings (SPEC_S11 §D5).

    A bundle holds configuration, library profiles and artwork decisions. It
    NEVER holds secrets, auth, caches or media -- that is a hard rule in
    `engine/backup_bundle.py`, not a setting.
    """

    keep_bundles: int = Field(
        default=10, ge=0,
        description="How many snapshots to keep on disk (0 = keep every one).",
        json_schema_extra={"help": "Snapshots taken from the Backup page are stored under "
        "`<config>/backups/bundles/`. After each new one, older snapshots beyond this many are "
        "deleted. `0` keeps every snapshot forever. Downloaded bundles are not affected -- this "
        "only prunes the copies Finmeta keeps for you."})
    include_scan: bool = Field(
        default=False,
        description="Include the newest health-scan findings in a bundle.",
        json_schema_extra={"help": "Off by default: findings are a snapshot of a moment, they can "
        "be thousands of rows, and a new scan regenerates them in minutes. Turn on if you want a "
        "bundle to carry the last scan's results as a record."})
    keep_runs: int = Field(
        default=50, ge=0,
        description="How many plan files and apply run records to keep (0 = keep every one).",
        json_schema_extra={"tier": "advanced", "help": "How many plan files and apply records "
                                                       "Finmeta keeps in `<config>/runs/` (newest "
                                                       "first, default 50 of each). An apply "
                                                       "record is what `finmeta undo` reads; a run"
                                                       " whose record was pruned can still be "
                                                       "undone from its backups, which this "
                                                       "setting never deletes (see "
                                                       "`backup_retention_days`). Keeping fewer "
                                                       "also lets the overlay render cache shrink "
                                                       "sooner. `0` keeps everything. Leave it at "
                                                       "50 unless the config folder grows too "
                                                       "large."})


class ScanChecks(_Strict):
    """Which health-check groups a scan runs (SPEC_S10 §B).

    Every group defaults to on. Turning one off removes it from the scan
    entirely -- no findings, and no work either (the media-stream fetch SC3
    needs is skipped when `media` is off). SC7 (unmapped paths) has no switch:
    an unmapped path blinds every other disk check, so it is always reported.
    """

    artwork: bool = Field(
        default=True,
        description="Check that managed poster/backdrop/logo/landscape artwork exists.",
        json_schema_extra={"help": "Reports artwork that is missing on disk and on the server "
                                   "(Finmeta can download it), files the server has not picked up "
                                   "yet (it needs to re-read the folder), and images the server "
                                   "has but Finmeta owns no file for. Only the kinds a library "
                                   "manages are checked. On by default."})
    media: bool = Field(
        default=True,
        description="Check resolution/HDR information on the video streams.",
        json_schema_extra={"help": "Reports items the server never probed (no video stream or no "
                                   "height), 4K items with no HDR information (the HDR badge "
                                   "silently disappears) and files whose name claims something the"
                                   " streams deny (e.g. `2160p HDR` on a 1080p SDR stream). One "
                                   "extra batched server request per ~50 items. On by default."})
    duplicates: bool = Field(
        default=True,
        description="Check for the same title appearing twice.",
        json_schema_extra={"help": "Reports items in one library that share a TMDb or IMDb id, two"
                                   " movies that resolve to the same folder (they would fight over"
                                   " one `poster.jpg`) and items holding several versions. Report "
                                   "only: Finmeta never deletes or moves media. On by default."})
    metadata: bool = Field(
        default=True,
        description="Check for missing or wrong metadata.",
        json_schema_extra={"help": "Reports items with no TMDb or IMDb id (nothing else can work "
                                   "without one) and empty overview, year, genre or studio fields."
                                   " A deep scan also reports items TMDb cannot match and items "
                                   "whose year is more than a year off TMDb's, which usually means"
                                   " a wrong match. On by default."})
    episodes: bool = Field(
        default=True,
        description="Check for missing seasons and episodes (deep scan, needs Sonarr).",
        json_schema_extra={"help": "Deep scan only, and only with Sonarr set up. Asks Sonarr which"
                                   " monitored episodes have aired without a file, grouped per "
                                   "season, and flags a monitored season with no files at all. One"
                                   " Sonarr request per series. Finmeta never writes to Sonarr: "
                                   "the finding links there instead. On by default."})
    artwork_quality: bool = Field(
        default=True,
        description="Check the resolution and sanity of the artwork files on disk.",
        json_schema_extra={"help": "Reads the header of each artwork file Finmeta manages (no full"
                                   " decode) and reports images narrower than `min_artwork_width`,"
                                   " suspiciously small files (placeholders, truncated downloads) "
                                   "and files no image library can read. On by default."})


class ScanArtworkWidths(_Strict):
    """Minimum acceptable width per artwork kind, in pixels (SPEC_S10 SC6)."""

    poster: int = Field(
        default=680, ge=0,
        description="Minimum poster width in pixels (0 = do not check).",
        json_schema_extra={"help": "Posters below this width are reported as low-resolution. "
        "Default 680 -- the standard TVDB poster size (680x1000), so TV libraries are not "
        "flagged wholesale; TMDb's `w500` (500x750) still is. Note that artwork "
        "ranking already prefers higher resolution, so a low-res poster usually means the source "
        "has nothing better -- the fix is to pick a different candidate, not to re-apply. "
        "Set to 0 to disable."})
    backdrop: int = Field(
        default=1280, ge=0,
        description="Minimum backdrop width in pixels (0 = do not check).",
        json_schema_extra={"help": "Backdrops below this width are reported as low-resolution. "
        "Default 1280 (720p) -- older titles often have nothing wider at any source. "
        "Set 1920 to demand 1080p. Set to 0 to disable."})
    logo: int = Field(
        default=400, ge=0,
        description="Minimum logo width in pixels (0 = do not check).",
        json_schema_extra={"help": "Logos below this width are reported as low-resolution. "
        "Default 400. Logos are drawn small, so the bar is lower than for posters. "
        "Set to 0 to disable."})
    landscape: int = Field(
        default=1000, ge=0,
        description="Minimum landscape width in pixels (0 = do not check).",
        json_schema_extra={"help": "Landscape images below this width are reported as "
        "low-resolution. Default 1000 -- fanart.tv thumbs are 1000x562. Set to 0 to disable."})


class ScanConfig(_Strict):
    """Library health scanner settings (SPEC_S10 §D).

    A scan is read-only: it reports, it never writes. These settings only
    decide what gets reported and how much scan history is kept.
    """

    keep_scans: int = Field(
        default=5, ge=0,
        description="How many past scans to keep (0 = keep every scan).",
        json_schema_extra={"help": "After each scan, older scans and their findings are deleted "
        "beyond this many. A large library can produce thousands of findings per scan, so keeping "
        "them forever grows the job database for no benefit -- the newest scan is the one you act "
        "on. `0` disables pruning and keeps everything."})
    severity_floor: Literal["error", "warning", "info"] = Field(
        default="info",
        description="Lowest severity worth storing (info keeps everything).",
        json_schema_extra={"help": "Findings below this severity are not stored at all. `info` "
        "(the default) keeps everything; `warning` drops the 'probably deliberate' notes (multiple "
        "versions of one item, images Jellyfin has but Finmeta does not own); `error` keeps only "
        "what is visibly broken for someone browsing Jellyfin."})
    include_specials: bool = Field(
        default=False,
        description="Count season 0 (specials) as missing episodes.",
        json_schema_extra={"help": "Sonarr tracks specials as season 0. They are usually not "
        "something you are actively collecting, so they are excluded from the missing-episode "
        "check by default. Turn on to have them reported like any other season."})
    min_video_height: int = Field(
        default=0, ge=0,
        description="Report video shorter than this many pixels (0 = do not check).",
        json_schema_extra={"help": "Items whose video stream is shorter than this are reported as "
        "low-resolution (severity `info`). Off by default (`0`) -- a DVD-era film is not a problem "
        "to fix. Set e.g. `720` to find everything below 720p."})
    min_artwork_bytes: int = Field(
        default=20480, ge=0,
        description="Report artwork files smaller than this many bytes (0 = do not check).",
        json_schema_extra={"help": "An artwork file this small is almost always a placeholder or a "
        "truncated download rather than a real image. Default 20480 (20 kB). Set to 0 to disable."})
    min_artwork_width: ScanArtworkWidths = Field(
        default_factory=ScanArtworkWidths,
        description="Minimum acceptable artwork width per kind.",
        json_schema_extra={"help": "The narrowest artwork, in pixels, the quality check accepts "
                                   "per kind. Defaults: poster 680, backdrop 1280, logo 400, "
                                   "landscape 1000. Narrower images are reported as low "
                                   "resolution. `0` turns the check off for that kind."})
    checks: ScanChecks = Field(
        default_factory=ScanChecks,
        description="Which check groups the scan runs.",
        json_schema_extra={"help": "Turn individual health checks off. All on by default. "
        "See ScanChecks."})


class NotificationEvents(_Strict):
    """Which run outcomes send a notification (2.4). One message per run, never per item."""

    run_failed: bool = Field(
        default=True,
        description="Notify when a run (apply, scan, collections, scheduled job) fails.",
        json_schema_extra={"help": "Sends one message when any run ends with an error: a manual "
        "or scheduled apply, a health scan, a collections sync. The message names the run, its "
        "scope and the last error from its log. Refused runs (for example while `dry_run` is on) "
        "are not failures and send nothing."})
    apply_changes: bool = Field(
        default=True,
        description="Notify when an apply wrote files.",
        json_schema_extra={"help": "Sends one message when a library or whole-server apply "
        "finishes and wrote at least one file, with the number of files written. An apply that "
        "changed nothing sends nothing. Applies started by the server's webhook use "
        "`webhook_items` instead."})
    webhook_items: bool = Field(
        default=True,
        description="Notify when the server's webhook led to a new title being processed.",
        json_schema_extra={"help": "Sends one message per new title that the server's webhook "
        "handed to Finmeta, once its apply wrote files. A season import is one title, not one "
        "message per episode: the webhook is debounced before the apply runs."})
    scan_new_findings: bool = Field(
        default=True,
        description="Notify when a health scan finds issues the previous scan did not have.",
        json_schema_extra={"help": "Sends one message per health scan that found new issues "
        "compared with the previous scan of the same scope, counted by severity. Issues that were "
        "already there, or that you ignored, are not counted again, so a nightly scan only "
        "speaks up when something changed."})


class NtfyChannel(_Strict):
    enabled: bool = Field(
        default=False, description="Send notifications to ntfy.",
        json_schema_extra={"help": "Posts each notification to an ntfy topic. Set the topic URL "
        "below; for a protected topic, also set the ntfy access token under Secrets."})
    url: str = Field(
        default="", description="Full ntfy topic URL, e.g. https://ntfy.sh/my-finmeta.",
        json_schema_extra={"help": "The topic URL including the server, e.g. "
        "`https://ntfy.sh/my-finmeta` or `http://ntfy.lan/finmeta`. On the public ntfy.sh "
        "server anyone who knows the topic name can read it, and this URL is stored in config.yml "
        "and in backups, so pick a hard-to-guess name or use "
        "an access token. Must be http:// or https://."})


class DiscordChannel(_Strict):
    enabled: bool = Field(
        default=False, description="Send notifications to a Discord channel.",
        json_schema_extra={"help": "Posts each notification to a Discord channel through a "
        "webhook. Create one in Discord (channel settings, Integrations, Webhooks) and save its "
        "URL as the Discord webhook URL under Secrets: the URL itself is the password."})


class GotifyChannel(_Strict):
    enabled: bool = Field(
        default=False, description="Send notifications to Gotify.",
        json_schema_extra={"help": "Posts each notification to a Gotify server. Set the server "
        "URL below and the application token (created in Gotify under Apps) under Secrets."})
    url: str = Field(
        default="", description="Gotify server URL, e.g. http://gotify:80.",
        json_schema_extra={"help": "The base URL of your Gotify server, without `/message`, e.g. "
        "`http://gotify:80` or `https://gotify.example.com`. Must be http:// or https://."})


class EmailChannel(_Strict):
    enabled: bool = Field(
        default=False, description="Send notifications by e-mail (SMTP).",
        json_schema_extra={"help": "Sends each notification as an e-mail through your SMTP "
        "server. Fill in the server, sender and recipients below; the SMTP password goes under "
        "Secrets."})
    host: str = Field(
        default="", description="SMTP server host name.",
        json_schema_extra={"help": "Host name of the SMTP server, e.g. `smtp.gmail.com` or "
        "`mail.example.com`."})
    port: int = Field(
        default=587, ge=1, le=65535, description="SMTP server port.",
        json_schema_extra={"help": "Usually 587 with STARTTLS, 465 with SSL, or 25 without "
        "encryption."})
    security: Literal["starttls", "ssl", "none"] = Field(
        default="starttls", description="Connection encryption: starttls, ssl or none.",
        json_schema_extra={"help": "`starttls` upgrades a plain connection (port 587), `ssl` "
        "encrypts from the start (port 465), `none` sends unencrypted, only sensible on a "
        "trusted local network."})
    username: str = Field(
        default="", description="SMTP login user name (empty = no login).",
        json_schema_extra={"help": "The account to log in with. Leave empty for a relay that "
        "accepts mail without login. The password is the SMTP password under Secrets."})
    from_addr: str = Field(
        default="", description="Sender address, e.g. finmeta@example.com.",
        json_schema_extra={"help": "The From address. Many providers require it to match the "
        "login account."})
    to: List[str] = Field(
        default_factory=list, description="Recipient addresses.",
        json_schema_extra={"help": "One or more addresses that receive the notifications."})


class NotificationsConfig(_Strict):
    """Outbound notifications (2.4): ntfy, Discord, Gotify, e-mail.

    Tokens, the Discord webhook URL and the SMTP password are secrets in the
    Settings store, never in this file. A notification that fails is logged and
    never fails the run that triggered it.
    """

    events: NotificationEvents = Field(
        default_factory=NotificationEvents,
        description="Which run outcomes send a notification.",
        json_schema_extra={"help": "Choose what is worth a message. Every event sends at most "
        "one message per run. See NotificationEvents."})
    ntfy: NtfyChannel = Field(
        default_factory=NtfyChannel, description="ntfy channel.",
        json_schema_extra={"help": "Push notifications through ntfy (ntfy.sh or self-hosted)."})
    discord: DiscordChannel = Field(
        default_factory=DiscordChannel, description="Discord channel.",
        json_schema_extra={"help": "Messages in a Discord channel through a channel webhook."})
    gotify: GotifyChannel = Field(
        default_factory=GotifyChannel, description="Gotify channel.",
        json_schema_extra={"help": "Push notifications through a self-hosted Gotify server."})
    email: EmailChannel = Field(
        default_factory=EmailChannel, description="E-mail channel (SMTP).",
        json_schema_extra={"help": "Notifications by e-mail through an SMTP server."})


class Schedule(_Strict):
    cron: str = Field(
        description="Cron expression for when the schedule runs.",
        json_schema_extra={"help": "A 5-field cron expression, e.g. `0 4 * * *` (daily at 04:00) or "
        "`0 2 * * 1` (Mondays 02:00). Standard cron minute/hour/day/month/weekday fields."})
    action: Literal["plan", "apply", "scan", "collections"] = Field(
        default="plan",
        description="What the schedule does: plan (dry-run), apply, scan, or collections.",
        json_schema_extra={"help": "`plan` = build the WritePlan without writing anything (safe, "
        "default); `apply` = actually write files and call the Jellyfin API. `apply` is refused while "
        "`dry_run` is true. `scan` = run the library health scanner (read-only, so it works "
        "regardless of `dry_run`); its results appear on the Health page. `collections` = update "
        "only the Jellyfin collections (presets and your own), across all libraries, with no "
        "artwork/NFO work -- much faster than a full apply; refused while `dry_run` is true; "
        "`libraries` is ignored."})
    tier: int = Field(
        default=1, ge=1, le=2,
        description="Scan depth for `action: scan` (1 = quick, 2 = deep). Ignored otherwise.",
        json_schema_extra={"help": "Only meaningful with `action: scan`. `1` is the quick pass "
        "(Jellyfin and disk only -- safe to run often). `2` adds the checks that query TMDb per "
        "item and Sonarr per series, so it is much slower; nightly or weekly at most. A scheduled "
        "deep scan keeps its tier even for libraries that had to queue behind another run."})
    libraries: List[str] = Field(
        default_factory=list,
        description="Libraries to include (empty = all configured).",
        json_schema_extra={"help": "Restrict the run to these libraries (keys from `libraries`). "
        "Empty = run against all configured libraries."})

    @field_validator("cron")
    @classmethod
    def _check_cron(cls, v: str) -> str:
        return _check_cron_expr(v)


# ---------------------------------------------------------------------------
# top-level config
# ---------------------------------------------------------------------------

class AssistantConfig(_Strict):
    enabled: bool = Field(
        default=False,
        description="Turn the assistant on.",
        json_schema_extra={"help": "Off by default. When on, the Assistant page turns a sentence into a proposal "
        "for a collection, a playlist, a plan or a scan. It never changes anything: you accept "
        "or drop each proposal. What you write, the names of your libraries and the number of "
        "findings per health check are sent to the model server you choose here. Titles are only "
        "sent if you also turn on match suggestions. User names and full paths never are."})
    suggest_matches: bool = Field(
        default=False,
        description="Let the assistant look up titles, explain them and suggest corrections.",
        json_schema_extra={"help": "Off by default. When on, you can ask the assistant about a film or show "
        "(why it shows up where it does, whether its data is right), and Health can let it judge the findings that "
        "have no plain fix: the right title for a wrong match, duplicates, low quality. For those titles the "
        "metadata, the library, what Health found, and the names of the file and its folder are sent to the model server. It only suggests: you accept each "
        "correction, and it cannot delete or move anything."})
    url: str = Field(
        default="",
        description="Address of the model server, up to and including /v1.",
        json_schema_extra={"help": "Any server with an OpenAI-style chat API, for example Ollama "
        "(`http://192.168.1.10:11434/v1`), llama.cpp, LM Studio, or a cloud service with its key: "
        "ChatGPT `https://api.openai.com/v1`, Gemini `https://generativelanguage.googleapis.com/v1beta/openai`, "
        "Claude `https://api.anthropic.com/v1`. A model on "
        "your own network keeps everything at home."})
    model: str = Field(
        default="",
        description="Name of the model to use.",
        json_schema_extra={"help": "The model name as the server knows it. The Assistant page can "
        "list the models once the address is saved. A model that is good at following "
        "instructions matters more than a large one."})
    timeout: float = Field(
        default=300.0, ge=5, le=600,
        description="Seconds to wait for an answer.",
        json_schema_extra={"tier": "advanced", "help": "How long Finmeta waits for the model, 5 to 600 seconds. A "
        "server on your own network that has to load the model first can need several minutes."})

    @field_validator("url")
    @classmethod
    def _web_address(cls, v: str) -> str:
        if v and not v.startswith(("http://", "https://")):
            raise ValueError("the address must start with http:// or https://")
        return v.strip()


class Config(_Strict):
    dry_run: bool = Field(
        default=True,
        description="Plan-only mode; refuse to write files or call the write API.",
        json_schema_extra={"tier": "basic", "help": "Safety switch. While `true` (the shipped default), apply runs "
        "refuse to write anything — the API/CLI only produce a plan. Set to `false` to allow "
        "real writes. See `POST /api/runs`."})
    server: ServerConfig = Field(
        description="Media server connection settings.",
        json_schema_extra={"help": "Which media server Finmeta talks to (Jellyfin, Emby or Silo), "
                                   "where it is and where its API key comes from. Check it with "
                                   "the Test button."})
    path_mappings: List[PathMapping] = Field(
        default_factory=list,
        description="Server path -> Finmeta path translations.",
        json_schema_extra={"tier": "basic", "help": "Tells Finmeta where the media server's files "
                                                    "are inside Finmeta's own container. Each "
                                                    "mapping pairs a folder as the server sees it "
                                                    "with the same folder as Finmeta sees it. "
                                                    "Every path from the server goes through these"
                                                    " before Finmeta reads or writes a file; a "
                                                    "path with no mapping is skipped and reported,"
                                                    " never guessed. Add one mapping per media "
                                                    "root. With Silo, map its real library folders"
                                                    " (e.g. `/mnt/media`), not the `/silo/...` "
                                                    "paths its Jellyfin-compatible port shows."})
    language: str = Field(
        default="en-US",
        description="Preferred metadata/artwork language.",
        json_schema_extra={"tier": "basic", "help": "Preferred language for metadata and artwork (BCP-47, e.g. "
        "`en-US`, `en-GB`). Default `en-US`."})
    age_rating_countries: List[str] = Field(
        default_factory=list,
        description="Countries whose age rating is used first.",
        json_schema_extra={"tier": "basic", "help": "Two-letter country codes in the order you want, for example "
        "`NO, SE, DE`. Finmeta writes the age rating of the first of them that has one on TMDb, and otherwise "
        "goes on to the US, Britain and then any other country. Empty (default) starts with the US. Useful when "
        "films for adults show up for children: the US gives many older films `G`, allowed for all ages. A rating "
        "from another country than the US is written with its code, like `DE-12`. A change rewrites the metadata "
        "file of every title it affects on the next apply."})
    artwork_language_fallback: List[Optional[str]] = Field(
        default_factory=lambda: [None],
        description="Ordered artwork language fallbacks (null = textless).",
        json_schema_extra={"tier": "advanced", "help": "Languages to try for artwork, in order, "
                                                       "after your main `language`. `null` means "
                                                       "textless art. Default `[null]`: your "
                                                       "language first, then textless. Example: "
                                                       "`[en, null]` adds English before textless."})
    artwork_selection: ArtworkSelection = Field(
        default_factory=ArtworkSelection,
        description="Global automatic artwork selection settings.",
        json_schema_extra={"help": "How Finmeta automatically chooses among artwork candidates "
        "(preset + top_n). A library can override this under `libraries.<name>.artwork_selection`."})
    artwork_write_method: Literal["sidecar"] = Field(
        default="sidecar",
        description="How poster/backdrop/logo/landscape artwork is written (metadata NFO and "
        "theme songs are always sidecar files; Jellyfin has no API for either).",
        json_schema_extra={"tier": "expert", "help": "How artwork reaches the media server. "
                                                     "`sidecar` is the only method: Finmeta writes"
                                                     " `poster.jpg`, `backdrop.jpg` and the other "
                                                     "images into the media folder next to the "
                                                     "video file, and the server reads them on its"
                                                     " next refresh. Leave it at `sidecar`. An "
                                                     "upload-over-API method existed until October"
                                                     " 2026; servers kept preferring local image "
                                                     "files over uploaded ones, so it was removed."})
    backup_retention_days: int = Field(
        default=14,
        ge=0,
        description="Days a superseded backup copy spends in trash before permanent deletion.",
        json_schema_extra={"tier": "advanced", "help": "Every write backs up the file it replaces."
                                                       " For each path Finmeta always keeps the "
                                                       "first backup (the original from before "
                                                       "Finmeta, which overlays are drawn from so "
                                                       "badges never stack) and the newest one "
                                                       "(needed to undo the latest run). Backups "
                                                       "in between move to `<config>/trash/` on "
                                                       "each apply and are deleted after this many"
                                                       " days. Default 14. `0` turns the clean-up "
                                                       "off and keeps every backup."})
    sources: SourcesConfig = Field(
        default_factory=SourcesConfig,
        description="Metadata/artwork source settings + precedence.",
        json_schema_extra={"help": "Which sources (TMDb, fanart.tv, local, OMDb, MDBList, IMDb "
        "datasets) are enabled and in what order they are consulted. See the External services tab "
        "and each source's help."})
    media_apps: MediaAppsConfig = Field(
        default_factory=MediaAppsConfig,
        description="Sonarr and Radarr instances.",
        json_schema_extra={"tier": "basic", "help": "Your Sonarr (`media_apps.sonarr`) and Radarr (`media_apps.radarr`) "
        "instances. Each has a url, the name of the secret holding its API key, timeout, verify_ssl "
        "and enabled. Finmeta only reads from these, unless you ask for a change yourself: add missing films to "
        "Radarr or search for them, clean up duplicates, or turn their image writing on or off."})
    libraries: Dict[str, LibraryConfig] = Field(
        default_factory=dict,
        description="Named library profiles (the main config surface).",
        json_schema_extra={"help": "The libraries Finmeta manages, keyed by a name you choose (e.g. "
        "`Movies`, `Shows`). Each has a type, metadata and artwork options, theme song and overlays. "
        "Collections/playlists/schedules reference these by name."})
    overlays: OverlaysConfig = Field(
        default_factory=OverlaysConfig,
        description="Global overlay compositor style defaults.",
        json_schema_extra={"help": "Overlay settings shared by all libraries: the base style, "
                                   "saved styles, overlay profiles, format rules and badge packs. "
                                   "A library picks a profile, and the profile decides which "
                                   "badges are drawn. Edit them on the Overlays page (Overlay "
                                   "Studio)."})
    status_overlay: StatusOverlayConfig = Field(
        default_factory=StatusOverlayConfig,
        description="TV show status settings: recent-days window and optional collections.",
        json_schema_extra={"help": "Settings for the TV show `status` overlay element (computed "
        "from Sonarr -- new series, new season soon, upcoming finale, returning, ended, etc.). The "
        "element itself is enabled per overlay profile like any other (`elements: [status, ...]`); "
        "this section only controls the recent-days window and optional per-status collections."})
    trending: TrendingConfig = Field(
        default_factory=TrendingConfig,
        description="MDBList trending collections (K7b).",
        json_schema_extra={"help": "Lists of MDBList lists mirrored into Jellyfin collections, with "
        "an optional TOP 10 rank overlay element (`trending_rank`). Empty by default."})
    collections: List[CollectionConfig] = Field(
        default_factory=list,
        description="Collections to create in Jellyfin.",
        json_schema_extra={"help": "Your own collections, kept in sync on the media server. Each "
                                   "is a `tmdb_collection` (a TMDb movie collection), a `filter` "
                                   "(genre, year and rating rules) or a `list` (TMDb ids you "
                                   "pick). Finmeta creates them through the server's API; nothing "
                                   "is written into the media folders. The built-in presets "
                                   "(charts, studios, networks, holidays, awards) live on the "
                                   "Collections page."})
    collection_presets: List[str] = Field(
        default_factory=list,
        description="Active built-in preset collection ids (S9f2).",
        json_schema_extra={"help": "Ids of built-in preset collections to keep active (e.g. "
        "`adaptive_seasonal`, `top_popular_movies`) — see the Collections tab for the full catalog. "
        "`adaptive_seasonal` drives a whole calendar of holiday collections (New Year's, "
        "Valentine's Day, Easter, Halloween, Christmas and more; switch single ones off with "
        "`seasonal_disabled`), each only present on your media server "
        "during its own window and deleted automatically outside it (recreated next time it's "
        "active); chart presets (Top 50 Popular, Highest Rated) are always kept in sync. Applies "
        "automatically to every enabled library of the matching type — no per-library selection "
        "needed. Only evaluated on a "
        "full (all-libraries) plan/apply, not a single-library or single-item run."})
    seasonal_disabled: List[str] = Field(
        default_factory=list,
        description="Holidays the Adaptive Seasonal Collections preset skips.",
        json_schema_extra={"help": "Holiday ids (e.g. `labor_day`, `veterans_day`) that "
        "`adaptive_seasonal` should NOT create. Every other holiday in the calendar is on. A "
        "holiday you switch off has its Jellyfin collection removed on the next full apply. "
        "Easiest to change with the holiday checkboxes on the Collections page."})
    collection_posters: Literal["generated", "kometa"] = Field(
        default="generated",
        description="Default poster source for preset collections.",
        json_schema_extra={"help": "`generated` = Finmeta draws a title card (studios get their "
        "TMDb logo, networks Kometa's transparent network logo, franchises TMDb's own poster). `kometa` = use Kometa's "
        "ready-made collection posters (Kometa-Team/Default-Images on GitHub, downloaded by "
        "this server when a collection needs one) where Kometa has one, else the generated "
        "one. Changing it updates posters Finmeta set itself on the next run; a poster you "
        "uploaded yourself is never replaced."})
    sync_mode: Literal["sync", "append"] = Field(
        default="sync",
        description="Collection/playlist sync behaviour.",
        json_schema_extra={"help": "`sync` = add new members *and* remove ones that no longer match "
        "(default); `append` = only add, never remove. Applies to collections and playlists."})
    playlists: List[Playlist] = Field(
        default_factory=list,
        description="Playlists to create in Jellyfin.",
        json_schema_extra={"help": "Playlists Finmeta creates and keeps in sync in Jellyfin. Each "
        "picks items from a library by an optional filter, up to a limit, in a chosen sort order."})
    notifications: NotificationsConfig = Field(
        default_factory=NotificationsConfig,
        description="Outbound notifications: ntfy, Discord, Gotify, e-mail (2.4).",
        json_schema_extra={"help": "Where Finmeta sends a short message when a run fails, an "
        "apply wrote files, the webhook processed a new title, or a health scan found new issues. "
        "Each channel is switched on separately; its token or password lives under Secrets. A "
        "failed notification never fails the run. See NotificationsConfig."})
    assistant: AssistantConfig = Field(
        default_factory=AssistantConfig,
        description="The assistant: a language model that proposes collections, playlists and runs.",
        json_schema_extra={"help": "Connects Finmeta to a language model of your choice. Set it up on the "
        "Assistant page. Off by default. See AssistantConfig."})
    backup: BackupConfig = Field(
        default_factory=BackupConfig,
        description="Backup bundle settings (SPEC_S11).",
        json_schema_extra={"help": "How many snapshots Finmeta keeps and whether a bundle carries "
        "the last health scan's findings. Secrets, auth files, caches and media are never in a "
        "bundle at all. See BackupConfig."})
    scan: ScanConfig = Field(
        default_factory=ScanConfig,
        description="Library health scanner settings (SPEC_S10).",
        json_schema_extra={"help": "What the health scanner reports and how much scan history it "
        "keeps. A scan is read-only -- it never writes files or calls a write API -- and runs from "
        "the Health page or `POST /api/runs` with `action: scan`. See ScanConfig."})
    schedules: List[Schedule] = Field(
        default_factory=list,
        description="Recurring plan/apply runs (cron).",
        json_schema_extra={"help": "Recurring runs. Each has a cron schedule, an action (plan or "
        "apply) and an optional library subset. `apply` is refused while `dry_run` is true."})

    @field_validator("age_rating_countries")
    @classmethod
    def _check_countries(cls, v: List[str]) -> List[str]:
        for c in v:
            if len(c) != 2 or not (c.isascii() and c.isalpha()):
                raise ValueError(f"{c!r} is not a two-letter country code like NO, SE or DE")
        return list(dict.fromkeys(c.upper() for c in v))

    @model_validator(mode="after")
    def _migrate_overlays_list_to_auto_profile(self) -> "Config":
        """Single source of truth for overlays.

        A library with a non-empty (deprecated) ``overlays`` list and either
        no ``overlay_profile`` or a profile without an ``elements`` key gets
        an auto-generated profile ``<library>-auto`` holding that list
        (merged with the referenced profile's other keys, e.g.
        ``style``/``format_rules``), and ``overlay_profile`` points at it;
        only the profile is consulted from then on. A profile that already
        defines `elements` (even empty = "no overlays") is left alone, and so
        is a reference to a missing profile, which must still fail
        _check_references below.
        """
        for name, lc in self.libraries.items():
            overlay_list = list(getattr(lc, "overlays", None) or [])
            if not overlay_list:
                continue
            prof_name = getattr(lc, "overlay_profile", None)
            if prof_name is not None and prof_name not in self.overlays.profiles:
                continue
            prof = self.overlays.profiles.get(prof_name) if prof_name else None
            if isinstance(prof, dict) and "elements" in prof:
                continue
            auto_name = f"{name}-auto"
            self.overlays.profiles[auto_name] = {
                **(prof or {}), "elements": overlay_list,
            }
            lc.overlay_profile = auto_name
        return self

    @model_validator(mode="after")
    def _check_references(self) -> "Config":
        libs = set(self.libraries)
        seen_names: set = set()
        for c in self.collections:
            if c.name in seen_names:
                raise ValueError(f"duplicate collection name {c.name!r}")
            seen_names.add(c.name)
            if c.library not in libs:
                raise ValueError(f"collection {c.name!r} references unconfigured library {c.library!r}")
        for p in self.playlists:
            if p.library not in libs:
                raise ValueError(f"playlist {p.name!r} references unconfigured library {p.library!r}")
        for s in self.schedules:
            for lib in s.libraries:
                if lib not in libs:
                    raise ValueError(f"schedule references unconfigured library {lib!r}")
        profiles = set(self.overlays.profiles)
        for name, lc in self.libraries.items():
            prof = getattr(lc, "overlay_profile", None)
            if prof is not None and prof not in profiles:
                raise ValueError(
                    f"library {name!r} references unknown overlay profile {prof!r}; "
                    f"defined profiles: {sorted(profiles)}")
        return self


__all__ = [
    "ServerConfig", "PathMapping", "SourcesConfig", "TmdbSource", "FanartSource",
    "LocalSource", "Metadata", "MovieArtwork", "TvArtwork", "MovieLibrary",
    "TvLibrary", "LibraryConfig", "OverlayStyle", "OverlaysConfig", "Filter",
    "TmdbCollection", "FilterCollection", "ListCollection", "CollectionConfig",
    "Playlist", "Schedule", "OmdbSource", "MdblistSource", "ImdbDatasetsSource",
    "MediaAppInstance", "MediaAppsConfig", "Config", "PosterRotation",
]
