"""2.4: path-mapping auto-detect (Settings "Detect" button).

Read-only: one sample file per server library is looked up under Finmeta's own
mounts and a mapping is SUGGESTED; nothing is saved here.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from finmeta.engine.path_detect import detect, find_mapping, finmeta_mounts
from finmeta.jellyfin_client import PathMapper
from tests.test_api import _new_context


def _file(path, size=5):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


MOUNTINFO = """\
21 1 0:20 / / rw,relatime - overlay overlay rw
22 21 0:21 / /proc rw - proc proc rw
23 21 8:1 /a/etc/hosts /etc/hosts rw - xfs /dev/sda1 rw
24 21 0:40 /user/appdata/finmeta /config rw - shfs shfs rw
25 21 0:40 /user/media /mnt/media\\040share rw - shfs shfs rw
26 21 0:40 /user/tv /tv rw - shfs shfs rw
27 21 0:40 /user/tv /tv rw - shfs shfs rw
"""


def test_finmeta_mounts_skips_system_and_config(tmp_path):
    mi = tmp_path / "mountinfo"
    mi.write_text(MOUNTINFO)
    assert finmeta_mounts(str(mi), exclude=["/config"]) == ["/mnt/media share", "/tv"]


def test_finmeta_mounts_unreadable_is_empty(tmp_path):
    assert finmeta_mounts(str(tmp_path / "missing")) == []


def test_find_mapping_under_a_different_mount(tmp_path):
    data = tmp_path / "data"
    _file(data / "media" / "Movies" / "A (2000)" / "a.mkv", size=7)
    got = find_mapping("/media/Movies/A (2000)/a.mkv", 7, [str(data)])
    assert got == ("/media", str(data / "media"))


def test_find_mapping_identity_when_mounted_at_same_path(tmp_path):
    media = tmp_path / "media"
    f = _file(media / "Movies" / "A (2000)" / "a.mkv")
    assert find_mapping(str(f), 5, [str(media)]) == (str(media), str(media))


def test_find_mapping_size_mismatch_is_no_match(tmp_path):
    data = tmp_path / "data"
    _file(data / "Movies" / "A (2000)" / "a.mkv", size=5)
    assert find_mapping("/media/Movies/A (2000)/a.mkv", 6, [str(data)]) is None


def test_find_mapping_unknown_size_still_matches(tmp_path):
    data = tmp_path / "data"
    _file(data / "Movies" / "A (2000)" / "a.mkv")
    assert find_mapping("/media/Movies/A (2000)/a.mkv", None, [str(data)]) == (
        "/media", str(data))


def test_find_mapping_needs_folder_plus_file_not_filename_alone(tmp_path):
    data = tmp_path / "data"
    _file(data / "a.mkv")
    assert find_mapping("/media/Movies/A (2000)/a.mkv", 5, [str(data)]) is None


def test_find_mapping_rejects_dotdot(tmp_path):
    _file(tmp_path / "x" / "a.mkv")
    (tmp_path / "data").mkdir()
    assert find_mapping("/media/../x/a.mkv", 5, [str(tmp_path / "data")]) is None


def test_find_mapping_never_searches_excluded_dirs(tmp_path):
    root = tmp_path / "root"
    _file(root / "config" / "Movies" / "A (2000)" / "a.mkv")
    assert find_mapping("/media/Movies/A (2000)/a.mkv", 5, [str(root)],
                        exclude=[str(root / "config")]) is None


class FakeServer:
    def __init__(self, libs):
        self._libs = libs  # name -> (path or None, size or None)

    def get_libraries(self):
        types = {"Playlists": "playlists", "Collections": "boxsets"}
        return [SimpleNamespace(name=n, item_id=f"lib-{n}", collection_type=types.get(n, ""))
                for n in self._libs]

    def get_items_page(self, *, parent_id, **kw):
        self.fields = kw.get("fields")
        path, _ = self._libs[parent_id[4:]]
        items = [SimpleNamespace(id=f"item-{parent_id}", path=path)] if path else []
        return SimpleNamespace(items=items, total=len(items))

    def get_items_media_sources(self, ids):
        name = ids[0][len("item-lib-"):]
        return [{"MediaSources": [{"Size": self._libs[name][1]}]}]


def test_detect_statuses(tmp_path):
    data = tmp_path / "data"
    _file(data / "Movies" / "A (2000)" / "a.mkv", size=9)
    mapped = _file(tmp_path / "already" / "Shows" / "S" / "e.mkv")
    server = FakeServer({
        "Films": ("/media/Movies/A (2000)/a.mkv", 9),
        "TV": ("/tv/Shows/S/e.mkv", 5),
        "Empty": (None, None),
        "Gone": ("/media/Other/B (2001)/b.mkv", 1),
    })
    mapper = PathMapper.from_config([{"jellyfin": "/tv", "local": str(tmp_path / "already")}])
    rows = {r["library"]: r for r in detect(server, mapper, mounts=[str(data)])}
    assert rows["Films"]["status"] == "found"
    assert rows["Films"]["suggestion"] == {"jellyfin": "/media", "local": str(data)}
    assert rows["Films"]["size_checked"] is True
    assert rows["TV"]["status"] == "mapped" and rows["TV"]["suggestion"] is None
    assert mapped.is_file()
    assert rows["Empty"]["status"] == "no_items"
    assert rows["Gone"]["status"] == "not_found"


def test_detect_skips_playlist_and_collection_libraries(tmp_path):
    """Emby lists its playlists as a library whose items are .m3u files in the
    server's own config dir, and a collections (boxsets) library has no files
    of its own: neither is a media share, so no row for them."""
    data = tmp_path / "data"
    _file(data / "Movies" / "A (2000)" / "a.mkv", size=9)
    server = FakeServer({
        "Films": ("/media/Movies/A (2000)/a.mkv", 9),
        "Playlists": ("/config/data/userplaylists/Night [playlist]/Night.m3u", 1),
        "Collections": (None, None),
    })
    rows = detect(server, PathMapper.from_config([]), mounts=[str(data)])
    assert [r["library"] for r in rows] == ["Films"]


def test_detect_asks_for_provider_ids():
    """Silo's client looks up a movie's real path by its provider ids; asked
    for Path alone, every Silo movie library came back "no items"."""
    server = FakeServer({"Films": (None, None)})
    detect(server, PathMapper.from_config([]), mounts=[])
    assert "ProviderIds" in server.fields.split(",")


def test_detect_route(client, context, tmp_path, monkeypatch):
    from finmeta.engine import path_detect
    data = tmp_path / "data"
    _file(data / "Movies" / "A (2000)" / "a.mkv", size=9)
    monkeypatch.setattr(context, "make_jellyfin", lambda cfg=None: _Closing(
        {"Films": ("/media/Movies/A (2000)/a.mkv", 9)}))
    monkeypatch.setattr(path_detect, "finmeta_mounts", lambda *a, **k: [str(data)])
    r = client.post("/api/path-mappings/detect")
    assert r.status_code == 200
    (row,) = r.json()["libraries"]
    assert row["suggestion"] == {"jellyfin": "/media", "local": str(data)}


class _Closing(FakeServer):
    def close(self):
        pass


@pytest.fixture
def client(context):
    from fastapi.testclient import TestClient
    from finmeta.api.app import create_app
    with TestClient(create_app(context)) as c:
        yield c


@pytest.fixture
def context(tmp_config):
    return _new_context(tmp_config)
