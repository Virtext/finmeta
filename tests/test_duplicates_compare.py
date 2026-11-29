"""S15 D1: duplicate comparison (read-only). Made-up titles only."""
from __future__ import annotations

from pathlib import Path

from finmeta.engine.duplicates import compare, edition_of, side_files
from finmeta.jellyfin_client import PathMapper


def _touch(p: Path, data: bytes = b"x") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def test_side_files_are_narrow_and_never_another_videos(tmp_path: Path):
    d = tmp_path / "Example Film (2001)"
    video = _touch(d / "Example Film.mkv")
    _touch(d / "Example Film.Part2.mkv")
    keep = {_touch(d / n) for n in ("Example Film.nfo", "Example Film.en.srt",
                                    "Example Film.srt", "Example Film-thumb.jpg")}
    for n in ("Example Film.Part2.en.srt", "Example Film.Part2-thumb.jpg",
              "poster.jpg", "movie.nfo", "Example Film.txt", "Example Film-sample.mkv",
              "Example Film-extra.jpg"):
        _touch(d / n)
    assert set(side_files(video)) == keep


def test_edition_of():
    assert edition_of("Example Film {edition-Director's Cut}.mkv") == "Director's Cut"
    assert edition_of("Example.Film.2001.Extended.1080p.mkv") == "Extended"
    assert edition_of("Example Film (2001).mkv") is None


class _Jf:
    def __init__(self, items):
        self.items = items

    def get_items_media_sources(self, ids):
        return [i for i in self.items if i["Id"] in ids]


class _Radarr:
    def __init__(self, movie):
        self.movie = movie

    def movie_by_tmdb(self, tmdb_id):
        return self.movie


def _src(path, w, h, rng):
    return {"Path": path, "Container": "mkv", "RunTimeTicks": 6_600 * 10**7,
            "MediaStreams": [{"Type": "Video", "Codec": "hevc", "Width": w, "Height": h,
                              "VideoRangeType": rng},
                             {"Type": "Audio", "Codec": "eac3", "Channels": 6, "Language": "eng"}]}


def test_compare_marks_differences_and_radarrs_file(tmp_path: Path):
    a = _touch(tmp_path / "local/movies/Example Film (2001)/Example Film.mkv", b"a" * 10)
    _touch(tmp_path / "local/movies/Example Film (2001)/poster.jpg")
    b = _touch(tmp_path / "local/movies/Example Film (2001) copy/Example Film.mkv", b"b" * 20)
    items = [
        {"Id": "1", "Name": "Example Film", "ProviderIds": {"Tmdb": "42"},
         "MediaSources": [_src("/data/movies/Example Film (2001)/Example Film.mkv", 3840, 2160, "HDR10")]},
        {"Id": "2", "Name": "Example Film", "ProviderIds": {"Tmdb": "42"},
         "MediaSources": [_src("/data/movies/Example Film (2001) copy/Example Film.mkv", 1920, 1080, "SDR")]},
    ]
    mapper = PathMapper.from_config([{"jellyfin": "/data", "local": str(tmp_path / "local")}])
    movie = {"path": "/movies/Example Film (2001)",
             "movieFile": {"path": "/movies/Example Film (2001)/Example Film.mkv", "size": 10}}
    out = compare(_Jf(items), mapper, [("Radarr", _Radarr(movie))], ["1", "2"])
    rows = {r["key"]: r for r in out["rows"]}
    assert rows["resolution"]["values"] == ["3840x2160", "1920x1080"]
    assert rows["resolution"]["differs"] and rows["video"]["differs"]
    assert not rows["audio"]["differs"] and not rows["runtime"]["differs"]
    assert rows["folder_art"]["values"] == ["poster", "none"]
    # same name in both folders: only the exact size decides which one is Radarr's
    assert [f["radarr_tracked"] for f in out["files"]] == [["Radarr"], []]
    assert [f["path"] for f in out["files"]] == [str(a), str(b)]
    assert out["warnings"] == []
