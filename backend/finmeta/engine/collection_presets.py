"""S9f2: known preset collections the operator can toggle on/off.

A small, hardcoded catalog of ready-made Jellyfin collections: one
"Adaptive Seasonal Collections" master toggle that drives a whole calendar
of holiday collections (``SEASONAL_CALENDAR`` below), and always-on "chart"
style ones (Top 50 Popular, Highest Rated). Activation state lives in
``Config.collection_presets`` (a list of preset ids); the actual
matching/sorting happens in ``engine.plan_builder._build_api_actions``.

The seasonal calendar mirrors Kometa's real ``defaults/movie/seasonal.yml``
(fetched from Kometa-Team/Kometa on GitHub) for the holidays it covers --
windows and keyword/MDBList values are copied from that file, not guessed.
Kometa's IMDb-list-based holidays (New Year, St. Patrick's, Easter,
Independence Day, Labor Day, Veteran's Day) can't use Kometa's source: IMDb's
list pages return an empty bot-protection response (HTTP 202) to a plain
server-side fetch. Operator 2026-11-30 chose TMDb keywords for them instead
-- Finmeta's own approximation, NOT copied from Kometa (keyword names checked
on themoviedb.org 2026-11-30); windows still come from Kometa. Memorial Day
is left out: TMDb's "memorial day" keyword has 2 movies and Kometa feeds it
the same IMDb list as Veteran's Day. Halloween also gets Kometa's own
tmdb_collection/tmdb_movie ids. The heritage/
awareness-month holidays (Pride, Black History, Women's History, AAPI
Heritage, Latinx Heritage, Disability Month) are intentionally excluded per
operator request, independent of the IMDb issue.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import List, Literal, Optional, Tuple

LibraryType = Literal["movies", "tvshows", "both"]
PresetKind = Literal["seasonal_adaptive", "chart", "studio", "franchise", "tv_status", "award", "network"]
HolidayMatch = Literal["genre", "keyword", "mdblist"]


@dataclass(frozen=True)
class CollectionPreset:
    id: str
    label: str
    description: str
    library_type: LibraryType
    kind: PresetKind
    min_rating: Optional[float] = None
    sort_by: Optional[str] = None  # TMDb details field, e.g. "popularity"
    limit: Optional[int] = None
    # kind "studio": TMDb production company ids (ids checked on themoviedb.org
    # 2026-11-30). Matched against each title's own TMDb details, so new
    # releases join automatically once they are in the library.
    company_ids: Tuple[int, ...] = ()
    # kind "tv_status": engine.tv_status keys (the TV status overlay's statuses).
    statuses: Tuple[str, ...] = ()
    # kind "tv_status": also require the status date (next episode) within this many days.
    within_days: Optional[int] = None
    # kind "award": Wikidata item id of the award (sources/wikidata_awards.py).
    award_qid: Optional[str] = None
    # kind "network": TMDb network names (case-insensitive); group = UI heading.
    network_names: Tuple[str, ...] = ()
    group: Optional[str] = None
    # Poster: small heading + accent colour for the generated card, and the
    # Kometa Default-Images path used when collection_posters is "kometa".
    kicker: Optional[str] = None
    accent: Optional[str] = None
    kometa_image: Optional[str] = None
    # kind "network": transparent logo (Kometa network/logos) for Finmeta's own poster.
    logo_image: Optional[str] = None


@dataclass(frozen=True)
class SeasonalHoliday:
    id: str
    label: str  # Jellyfin collection name
    start: Tuple[int, int]  # (month, day), inclusive
    end: Tuple[int, int]    # (month, day), inclusive
    match: HolidayMatch
    genres: List[str] = field(default_factory=list)
    keywords: List[str] = field(default_factory=list)
    mdblist_url: Optional[str] = None
    # Added on top of the match above (Kometa's Halloween uses these).
    tmdb_collections: List[int] = field(default_factory=list)
    tmdb_movies: List[int] = field(default_factory=list)
    kometa_source: bool = True  # False = Finmeta's TMDb-keyword approximation
    accent: Optional[str] = None
    kometa_image: Optional[str] = None  # Kometa Default-Images path


# Windows copied from Kometa's defaults/movie/seasonal.yml; sources too unless
# kometa_source=False (see module docstring). Ordered by start date.
SEASONAL_CALENDAR: List[SeasonalHoliday] = [
    SeasonalHoliday(
        id="new_year", label="New Year's", start=(12, 26), end=(1, 4),
        match="keyword", keywords=["new year's eve", "new year's day", "new year"],
        kometa_source=False,
    ),
    SeasonalHoliday(
        id="valentines", label="Valentine's Day", start=(2, 1), end=(2, 29),
        match="genre", genres=["Romance"],
    ),
    SeasonalHoliday(
        id="st_patricks", label="St. Patrick's Day", start=(3, 1), end=(3, 18),
        match="keyword", keywords=["st. patrick's day", "saint patrick's day"],
        kometa_source=False,
    ),
    SeasonalHoliday(
        id="easter", label="Easter", start=(3, 20), end=(4, 30),
        match="keyword", keywords=["easter", "easter bunny", "easter egg hunt"],
        kometa_source=False,
    ),
    SeasonalHoliday(
        id="mothers_day", label="Mother's Day", start=(5, 5), end=(5, 10),
        match="keyword", keywords=["motherhood", "pregnancy"],
    ),
    SeasonalHoliday(
        id="fathers_day", label="Father's Day", start=(6, 15), end=(6, 20),
        match="keyword", keywords=["fatherhood"],
    ),
    SeasonalHoliday(
        id="independence_day", label="Independence Day", start=(6, 23), end=(7, 11),
        match="keyword", keywords=["independence day", "fourth of july", "4th of july"],
        kometa_source=False,
    ),
    SeasonalHoliday(
        id="labor_day", label="Labor Day", start=(9, 1), end=(9, 10),
        match="keyword", keywords=["labor day", "labor union"],
        kometa_source=False,
    ),
    SeasonalHoliday(
        id="halloween", label="Halloween", start=(10, 1), end=(10, 31),
        match="genre", genres=["Horror"],
        tmdb_collections=[185103, 11716, 750822, 313086, 91361, 8581, 1733, 8091, 2980, 751156],
        tmdb_movies=[23437],
    ),
    SeasonalHoliday(
        id="veterans_day", label="Veteran's Day", start=(11, 1), end=(11, 30),
        match="keyword", keywords=["war veteran", "military veteran", "veterans"],
        kometa_source=False,
    ),
    SeasonalHoliday(
        id="thanksgiving", label="Thanksgiving", start=(11, 1), end=(11, 30),
        match="keyword", keywords=["thanksgiving"],
    ),
    SeasonalHoliday(
        id="christmas", label="Christmas", start=(12, 1), end=(12, 31),
        match="mdblist",
        mdblist_url="https://mdblist.com/lists/k0meta/christmas-extravaganza",
    ),
]


KNOWN_PRESETS: dict[str, CollectionPreset] = {
    "adaptive_seasonal": CollectionPreset(
        id="adaptive_seasonal", label="Adaptive Seasonal Collections",
        library_type="movies", kind="seasonal_adaptive",
        description="Automatically creates and removes holiday movie collections through the "
        "year -- pick which holidays below. Each is only present in Jellyfin during its own "
        "window. Christmas additionally needs MDBList enabled with a saved key (Settings > "
        "External services) -- same prerequisite as Trending.",
    ),
    "top_popular_movies": CollectionPreset(
        id="top_popular_movies", label="Top 50 Popular Movies",
        library_type="movies", kind="chart", sort_by="popularity", limit=50,
        description="The 50 most popular movies in the library (TMDb popularity).",
    ),
    "top_popular_shows": CollectionPreset(
        id="top_popular_shows", label="Top 50 Popular Shows",
        library_type="tvshows", kind="chart", sort_by="popularity", limit=50,
        description="The 50 most popular shows in the library (TMDb popularity).",
    ),
    "highest_rated_movies": CollectionPreset(
        id="highest_rated_movies", label="Highest Rated Movies",
        library_type="movies", kind="chart", sort_by="vote_average",
        min_rating=7.5, limit=50,
        description="Movies rated 7.5+ on TMDb, highest rated first.",
    ),
}


def _studio(pid: str, label: str, ids: Tuple[int, ...], who: str) -> CollectionPreset:
    return CollectionPreset(
        id=pid, label=label, library_type="both", kind="studio", company_ids=ids,
        description=f"Every movie and show in your libraries that TMDb lists {who} as a "
        "production company. New titles join automatically.")


STUDIO_PRESETS = [
    _studio("studio_marvel", "Marvel", (420, 7505, 19551),
            "Marvel Studios, Marvel Entertainment or Marvel Enterprises"),
    _studio("studio_dc", "DC", (429, 9993, 128064, 184898),
            "DC, DC Entertainment, DC Films or DC Studios"),
    _studio("studio_pixar", "Pixar", (3,), "Pixar"),
    _studio("studio_disney_animation", "Walt Disney Animation Studios", (6125,),
            "Walt Disney Animation Studios"),
    _studio("studio_dreamworks_animation", "DreamWorks Animation", (521,), "DreamWorks Animation"),
    _studio("studio_illumination", "Illumination", (6704,), "Illumination"),
    _studio("studio_ghibli", "Studio Ghibli", (10342,), "Studio Ghibli"),
    _studio("studio_lucasfilm", "Lucasfilm", (1,), "Lucasfilm"),
    _studio("studio_a24", "A24", (41077,), "A24"),
    _studio("studio_blumhouse", "Blumhouse", (3172,), "Blumhouse Productions"),
    # Company ids verified on themoviedb.org/company/<id> (2026-11-30).
    _studio("studio_warner_bros", "Warner Bros. Pictures", (174,), "Warner Bros. Pictures"),
    _studio("studio_universal", "Universal Pictures", (33,), "Universal Pictures"),
    _studio("studio_paramount", "Paramount Pictures", (4,), "Paramount Pictures"),
    _studio("studio_columbia", "Columbia Pictures", (5,), "Columbia Pictures"),
    _studio("studio_20th_century", "20th Century Studios", (25, 127928), "20th Century Fox or 20th Century Studios"),
    _studio("studio_disney", "Walt Disney Pictures", (2,), "Walt Disney Pictures"),
    _studio("studio_mgm", "Metro-Goldwyn-Mayer", (21,), "Metro-Goldwyn-Mayer"),
    _studio("studio_lionsgate", "Lionsgate", (1632, 35), "Lionsgate or Lions Gate Films"),
    _studio("studio_new_line", "New Line Cinema", (12,), "New Line Cinema"),
    _studio("studio_dreamworks_pictures", "DreamWorks Pictures", (7,), "DreamWorks Pictures"),
    _studio("studio_legendary", "Legendary Pictures", (923,), "Legendary Pictures"),
    _studio("studio_amblin", "Amblin Entertainment", (56,), "Amblin Entertainment"),
    _studio("studio_touchstone", "Touchstone Pictures", (9195,), "Touchstone Pictures"),
    _studio("studio_miramax", "Miramax", (14,), "Miramax"),
    _studio("studio_summit", "Summit Entertainment", (491,), "Summit Entertainment"),
    _studio("studio_focus", "Focus Features", (10146,), "Focus Features"),
    _studio("studio_searchlight", "Searchlight Pictures", (43,), "(Fox) Searchlight Pictures"),
    _studio("studio_tristar", "TriStar Pictures", (559,), "TriStar Pictures"),
    _studio("studio_orion", "Orion Pictures", (41,), "Orion Pictures"),
    _studio("studio_castle_rock", "Castle Rock Entertainment", (97,), "Castle Rock Entertainment"),
    _studio("studio_imagine", "Imagine Entertainment", (23,), "Imagine Entertainment"),
    _studio("studio_plan_b", "Plan B Entertainment", (81,), "Plan B Entertainment"),
    _studio("studio_bad_robot", "Bad Robot", (11461,), "Bad Robot"),
    _studio("studio_annapurna", "Annapurna Pictures", (13184,), "Annapurna Pictures"),
    _studio("studio_neon", "NEON", (90733,), "NEON"),
    _studio("studio_skydance", "Skydance", (82819,), "Skydance Media"),
    _studio("studio_working_title", "Working Title", (10163,), "Working Title"),
    _studio("studio_village_roadshow", "Village Roadshow Pictures", (79,), "Village Roadshow Pictures"),
    _studio("studio_regency", "Regency Enterprises", (508,), "Regency Enterprises"),
    _studio("studio_dimension", "Dimension Films", (7405,), "Dimension Films"),
    _studio("studio_screen_gems", "Screen Gems", (3287,), "Screen Gems"),
    _studio("studio_platinum_dunes", "Platinum Dunes", (2481,), "Platinum Dunes"),
    _studio("studio_syncopy", "Syncopy", (9996,), "Syncopy"),
    _studio("studio_eon", "EON Productions", (7576,), "EON Productions"),
    # Netflix, Amazon, Apple and HBO live under Networks (STREAMER_STUDIOS below).
    _studio("studio_sony_animation", "Sony Pictures Animation", (2251,), "Sony Pictures Animation"),
    _studio("studio_wb_animation", "Warner Bros. Animation", (2785,), "Warner Bros. Animation"),
    _studio("studio_laika", "LAIKA", (11537,), "LAIKA"),
    _studio("studio_aardman", "Aardman", (297,), "Aardman"),
    _studio("studio_blue_sky", "Blue Sky Studios", (9383,), "Blue Sky Studios"),
    _studio("studio_toho", "TOHO", (882,), "TOHO"),
    _studio("studio_studiocanal", "StudioCanal", (694,), "StudioCanal"),
    _studio("studio_atomic_monster", "Atomic Monster", (76907,), "Atomic Monster"),
    _studio("studio_bruckheimer", "Jerry Bruckheimer Films", (130,), "Jerry Bruckheimer Films"),
    _studio("studio_nickelodeon", "Nickelodeon Movies", (2348,), "Nickelodeon Movies"),
    _studio("studio_original_film", "Original Film", (333,), "Original Film"),
]
KNOWN_PRESETS.update({p.id: p for p in STUDIO_PRESETS})

# TV networks (operator 2026-12-01): Kometa's network list (defaults/show/network.yml,
# fetched 2026-12-01), matched like Kometa does: on the network NAME, here TMDb's own
# `networks` of each show. The grouping is Finmeta's own, for the UI only.
NETWORK_GROUPS: dict[str, Tuple[str, ...]] = {
    "Streaming": (
        "Acorn TV", "Amazon Kids+", "AMC+", "Angel Studios", "Apple TV", "BET+", "BritBox",
        "Crackle", "Criterion Channel", "Crunchyroll", "Curiosity Stream", "DC Universe",
        "discovery+", "Disney+", "Dropout", "Facebook Watch", "Freevee", "funnyordie.com",
        "HBO Max", "Hulu", "IMDb TV", "Lionsgate+", "MasterClass", "MGM+", "Netflix",
        "Paramount+", "Peacock", "Prime Video", "Quibi", "Seeso", "Shudder", "The Daily Wire",
        "The Roku Channel", "tubi", "Xbox Live", "YouTube"),
    "United States": (
        "A&E", "ABC", "ABC Family", "Adult Swim", "AHC", "AMC", "Animal Planet", "Audience",
        "BET", "Boomerang", "Bravo", "Cartoon Network", "Cartoonito", "CBS", "Cinemax", "CNN",
        "Comedy Central", "Cooking Channel", "Discovery", "Discovery Kids", "Disney Channel",
        "Disney Junior", "Disney XD", "E!", "Epix", "ESPN", "Food Network", "FOX", "Fox Kids",
        "Freeform", "FX", "FXX", "Game Show Network", "Hallmark", "HBO", "HGTV", "History",
        "IFC", "Investigation Discovery", "ION Television", "Kids WB", "Lifetime", "Logo",
        "Magnolia Network", "MTV", "National Geographic", "NBC", "NFL Network", "Nick",
        "Nick Jr", "Nickelodeon", "Nicktoons", "Oxygen", "Paramount Network", "PBS",
        "PBS Kids", "Reelz", "Science", "Showtime", "Smithsonian", "Spectrum", "Spike",
        "Starz", "Sundance TV", "Syfy", "Syndication", "TBS", "Telemundo", "The CW", "The WB",
        "TLC", "TNT", "Travel Channel", "truTV", "Turner Classic Movies", "TV Land", "UniMás",
        "Universal Kids", "Universal TV", "Univision", "UPN", "USA Network", "VH1", "Vice",
        "WE tv", "BBC America", "Pantaya"),
    "UK & Ireland": (
        "5", "BBC Four", "BBC iPlayer", "BBC One", "BBC Scotland", "BBC Three", "BBC Two",
        "Cbeebies", "Channel 4", "E4", "ITV", "ITV Encore", "ITV1", "ITV2", "ITV3", "ITV4",
        "ITVBe", "ITVX", "RTÉ One", "S4C", "Sky", "U", "U&Alibi", "U&Dave", "U&Drama",
        "U&Eden", "U&Gold", "U&W", "U&Yesterday", "Virgin Media One", "W"),
    "Nordic": (
        "C More", "DR1", "Elisa Viihde", "Elisa Viihde Viaplay", "Kanal 5", "NRK1", "RÚV",
        "Stöð 2", "SVT", "SVT Play", "SVT1", "TV 2", "TV3", "TV4", "TV4 Play", "Viaplay", "YLE"),
    "Europe": (
        "#0", "Antena 3", "ARD", "Arte", "AXN", "Atres Player", "Atresplayer Premium", "BluTV",
        "Canal+", "Canale 5", "Cuatro", "EXXEN", "Ficción Producciones", "Flooxer", "France 2",
        "GAİN", "ICTV", "joyn", "La 1", "La Une", "mitele", "Movistar Plus+", "OCS City",
        "OCS Max", "ORF", "Planète+ A&E", "Rai 1", "RTL", "RTL Télé", "RTP1", "SAT.1",
        "Telecinco", "Televisión de Galicia", "TF1", "TVP1", "VRT 1", "VRT Max", "VTM", "ZDF"),
    "Canada": (
        "CBC", "CBC Television", "CHCH-DT", "Citytv", "Crave", "CTV", "Family Channel",
        "Global TV", "Showcase", "Space"),
    "Australia & New Zealand": (
        "7mate", "ABC Kids", "ABC TV", "Binge", "Network 10", "Nine Network", "SBS",
        "Seven Network", "Stan", "TVNZ 1", "TVNZ 2"),
    "Asia": (
        "ABS-CBN", "ALTBalaji", "ANIMAX", "AT-X", "bilibili", "Channel 3", "ENA", "Fuji TV",
        "GMA Network", "iQiyi", "JioCinema", "JTBC", "KBS2", "MBC", "MBN", "NHK", "Nippon TV",
        "Tencent Video", "Tokyo MX", "tv asahi", "TV Tokyo", "TVB Jade", "tving", "tvN",
        "U+ Mobile TV", "ViuTV", "Youku", "ZEE5"),
    "Latin America": (
        "Azteca Uno", "Globoplay", "Las Estrellas", "STAR+", "Telefe",
        "Televisión Pública Argentina", "TV Globo", "ViX+"),
    "Middle East & Africa": ("HOT3", "Kan 11", "M-Net", "Shahid", "Showmax"),
}
#: Former TMDb names of a network, also matched (Kometa renames these the same way).
NETWORK_ALIASES = {"Apple TV": ("Apple TV+",), "HBO Max": ("Max",)}


def _network_id(name: str) -> str:
    return "network_" + "_".join(re.findall(r"[a-z0-9]+", name.lower().replace("+", " plus")))


# Operator 2026-12-01: a streamer and its own studio are ONE preset (one toggle, one
# collection): shows it airs (TMDb network) + movies and shows its studio made (TMDb
# production company, ids checked on themoviedb.org 2026-11-30).
STREAMER_STUDIOS: dict[str, Tuple[Tuple[int, ...], str]] = {
    "Netflix": ((178464,), "Netflix"),
    "Prime Video": ((20580,), "Amazon Studios"),
    "Apple TV": ((194232,), "Apple Studios"),
    "HBO": ((3268, 7429), "HBO or HBO Films"),
}
#: Old studio preset ids -> the network preset that took them over.
PRESET_ALIASES = {"studio_netflix": "network_netflix", "studio_amazon": "network_prime_video",
                  "studio_apple": "network_apple_tv", "studio_hbo": "network_hbo"}


def _network(group: str, name: str) -> CollectionPreset:
    ids, studio = STREAMER_STUDIOS.get(name, ((), ""))
    return CollectionPreset(
        id=_network_id(name), label=name, library_type="both" if ids else "tvshows",
        kind="network", group=group, network_names=(name, *NETWORK_ALIASES.get(name, ())),
        company_ids=ids,
        description=(f"Every show TMDb lists {name} as a network for"
                     + (f", plus every movie and show {studio} produced" if ids else "")
                     + ". New titles join automatically."))


NETWORK_PRESETS = [_network(group, name) for group, names in NETWORK_GROUPS.items() for name in names]
KNOWN_PRESETS.update({p.id: p for p in NETWORK_PRESETS})
KNOWN_PRESETS["franchises"] = CollectionPreset(
    id="franchises", label="Franchise collections", library_type="movies", kind="franchise",
    description="One collection per movie series (TMDb collection, e.g. 'The Example Saga "
    "Collection') you have at least 2 movies of, named exactly as on TMDb. New titles join "
    "automatically. If Jellyfin already made a collection with the same name, Finmeta leaves it "
    "alone until you choose 'Let Finmeta manage' on the In Jellyfin tab.",
)

# TV status collections (operator 2026-11-30): shows whose current Sonarr
# status -- the same one the TV status overlay badge shows -- matches.
_TV_NOTE = (" Needs Sonarr (Settings > Local services); shows move in and out "
            "automatically as their status changes.")
for _p in (
    CollectionPreset(id="tv_coming_soon", label="Coming Soon", library_type="tvshows",
                     kind="tv_status", statuses=("new_season_soon",),
                     description="Shows whose next season has a premiere date (the 'NEW SEASON' "
                     "badge with a date)." + _TV_NOTE),
    # Operator 2026-12-01: "ongoing" = an episode is due within 3 weeks; a show
    # in its between-seasons break (or ended) drops out.
    CollectionPreset(id="tv_currently_airing", label="Currently Airing", library_type="tvshows",
                     kind="tv_status", statuses=("upcoming_episode", "upcoming_finale"),
                     within_days=21,
                     description="Shows putting out episodes right now: the next episode airs "
                     "within 3 weeks. A show leaves when its season ends or the gap to the next "
                     "episode is longer." + _TV_NOTE),
):
    KNOWN_PRESETS[_p.id] = _p

#: Presets that were removed (operator 2026-12-01) -> their collection name. A config
#: that still lists one gets that collection deleted on the next full run.
RETIRED_PRESETS = {"tv_new_season": "New Season Added", "tv_new_show": "New Show"}
#: Presets whose collection was renamed -> the old name, deleted when the preset is on.
RENAMED_COLLECTIONS = {"network_prime_video": "Amazon Studios", "network_apple_tv": "Apple Studios"}

# Award collections (operator 2026-12-01): winners from Wikidata, matched on TMDb id.
# Only awards whose Wikidata data is complete (measured 2026-12-01); BAFTA, Golden
# Globes and Emmys lag or are too thin there and are left out on purpose.
_AWARD_NOTE = (" Source: Wikidata (refreshed weekly). Films you don't have are simply "
               "not in the collection.")
AWARD_PRESETS = [
    CollectionPreset(id="award_oscar_picture", label="Oscar Best Picture Winners",
                     library_type="movies", kind="award", award_qid="Q102427",
                     description="Every Academy Award for Best Picture winner in your "
                     "library." + _AWARD_NOTE),
    CollectionPreset(id="award_oscar_director", label="Oscar Best Director Winners",
                     library_type="movies", kind="award", award_qid="Q103360",
                     description="Movies whose director won the Academy Award for Best "
                     "Director for that film." + _AWARD_NOTE),
    CollectionPreset(id="award_oscar_actor", label="Oscar Best Actor Winners",
                     library_type="movies", kind="award", award_qid="Q103916",
                     description="Movies that won an actor the Academy Award for Best "
                     "Actor." + _AWARD_NOTE),
    CollectionPreset(id="award_oscar_actress", label="Oscar Best Actress Winners",
                     library_type="movies", kind="award", award_qid="Q103618",
                     description="Movies that won an actress the Academy Award for Best "
                     "Actress." + _AWARD_NOTE),
    CollectionPreset(id="award_palme_dor", label="Palme d'Or Winners",
                     library_type="movies", kind="award", award_qid="Q179808",
                     description="Every Cannes Palme d'Or winner in your library." + _AWARD_NOTE),
]
KNOWN_PRESETS.update({p.id: p for p in AWARD_PRESETS})

# -- Posters (operator 2026-12-01): heading + accent for the generated card, and the
# matching Kometa-Team/Default-Images file (paths checked against the repo 2026-12-01).
KOMETA_IMAGES_BASE = "https://raw.githubusercontent.com/Kometa-Team/Default-Images/master/"
_KIND_POSTER = {"chart": ("Top charts", "#2563EB"), "studio": ("Studio", None),
                "network": ("Network", None), "tv_status": ("TV", None),
                "award": ("Awards", "#D4AF37"), "franchise": ("Collection", None)}
_POSTER_OVERRIDES: dict[str, dict] = {
    "top_popular_movies": {"kometa_image": "chart/color/TMDb Popular.jpg"},
    "top_popular_shows": {"kometa_image": "chart/color/TMDb Popular.jpg"},
    "highest_rated_movies": {"kometa_image": "chart/color/TMDb Top Rated.jpg"},
    # Kometa's "Returning Soon" carries a Plex logo -> Finmeta's own card instead.
    "tv_coming_soon": {"accent": "#0D9488"},
    "tv_currently_airing": {"accent": "#4F46E5"},
    "award_oscar_picture": {"kicker": "Academy Awards",
                            "kometa_image": "award/oscars/best_picture_winner.jpg"},
    "award_oscar_director": {"kicker": "Academy Awards",
                             "kometa_image": "award/oscars/best_director_winner.jpg"},
    "award_oscar_actor": {"kicker": "Academy Awards"},
    "award_oscar_actress": {"kicker": "Academy Awards"},
    "award_palme_dor": {"kicker": "Festival de Cannes",
                        # not chart/color/Cannes...: that one carries a Letterboxd logo
                        "kometa_image": "award/cannes/best_picture_winner.jpg"},
}
# Kometa's file name where it differs from our label; None = Kometa has none.
_KOMETA_STUDIO = {
    "Marvel": "Marvel Studios", "DC": "DC Comics", "Illumination": "Illumination Entertainment",
    "Lucasfilm": "Lucasfilm Ltd", "Blumhouse": "Blumhouse Productions",
    "Working Title": "Working Title Films", "Regency Enterprises": "Regency Pictures",
    "EON Productions": "Eon Productions", "LAIKA": "Laika Entertainment",
    "DreamWorks Animation": None, "Imagine Entertainment": None, "Platinum Dunes": None,
    "Warner Bros. Animation": None, "Atomic Monster": None,
    "Nickelodeon Movies": None,
}
_KOMETA_NETWORK = {"ALTBalaji": "AltBalaji", "U&Eden": "U&eden"}
_KOMETA_NETWORK_LOGO = {"U&Eden": "U&eden"}  # network/logos file names (all 272 exist, 2026-12-01)


def _with_poster(p: CollectionPreset) -> CollectionPreset:
    kicker, accent = _KIND_POSTER.get(p.kind, (None, None))
    image = logo = None
    if p.kind == "studio":
        name = _KOMETA_STUDIO.get(p.label, p.label)
        image = f"studio/{name}.jpg" if name else None
    elif p.kind == "network":
        image = f"network/color/{_KOMETA_NETWORK.get(p.label, p.label)}.jpg"
        logo = f"network/logos/{_KOMETA_NETWORK_LOGO.get(p.label, p.label)}.png"
    return replace(p, **{"kicker": kicker, "accent": accent, "kometa_image": image, "logo_image": logo,
                         **_POSTER_OVERRIDES.get(p.id, {})})


KNOWN_PRESETS.update({pid: _with_poster(p) for pid, p in KNOWN_PRESETS.items()})
STUDIO_PRESETS = [KNOWN_PRESETS[p.id] for p in STUDIO_PRESETS]
NETWORK_PRESETS = [KNOWN_PRESETS[p.id] for p in NETWORK_PRESETS]
AWARD_PRESETS = [KNOWN_PRESETS[p.id] for p in AWARD_PRESETS]

_HOLIDAY_POSTERS = {
    "new_year": ("#CA8A04", "years"), "valentines": ("#DB2777", "valentine"),
    "st_patricks": ("#16A34A", "patrick"), "easter": ("#9333EA", "easter"),
    "mothers_day": ("#EC4899", "mother"), "fathers_day": ("#0284C7", "father"),
    "independence_day": ("#DC2626", "independence"), "labor_day": ("#2563EB", "labor"),
    "halloween": ("#EA580C", "halloween"), "veterans_day": ("#4D7C0F", "veteran"),
    "thanksgiving": ("#B45309", "thanksgiving"), "christmas": ("#B91C1C", "christmas"),
}
SEASONAL_CALENDAR[:] = [
    replace(h, accent=_HOLIDAY_POSTERS[h.id][0], kometa_image=f"seasonal/{_HOLIDAY_POSTERS[h.id][1]}.jpg")
    for h in SEASONAL_CALENDAR]

#: A franchise needs this many movies in the library before it gets a collection.
FRANCHISE_MIN_ITEMS = 2


def is_holiday_active_now(holiday: SeasonalHoliday, now: Optional[datetime] = None) -> bool:
    """(month, day) range check; a window with start > end (New Year's,
    Dec 26 - Jan 4) wraps the year boundary."""
    now = now or datetime.now(timezone.utc)
    md = (now.month, now.day)
    if holiday.start <= holiday.end:
        return holiday.start <= md <= holiday.end
    return md >= holiday.start or md <= holiday.end


__all__ = [
    "CollectionPreset", "SeasonalHoliday", "SEASONAL_CALENDAR", "KNOWN_PRESETS",
    "KOMETA_IMAGES_BASE", "STUDIO_PRESETS", "NETWORK_PRESETS", "NETWORK_GROUPS", "AWARD_PRESETS", "RETIRED_PRESETS", "RENAMED_COLLECTIONS", "PRESET_ALIASES", "FRANCHISE_MIN_ITEMS",
    "is_holiday_active_now",
]
