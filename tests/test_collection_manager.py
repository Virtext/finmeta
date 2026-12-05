"""Collection manager API (/api/collections): every Jellyfin collection, N3 ownership."""
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from finmeta.api import AppContext, create_app
from finmeta.engine import managed_collections
from finmeta.jellyfin_client.types import Item

A = "a" * 32
B = "b" * 32


def _client(tmp_path, monkeypatch, dry_run):
    monkeypatch.setenv("JELLYFIN_API_KEY", "fake-key")
    monkeypatch.setenv("FINMETA_AUTH", "off")
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "config.yml").write_text(
        f"dry_run: {str(dry_run).lower()}\nserver:\n  url: http://fake:8096\n"
        "  api_key_env: JELLYFIN_API_KEY\nlibraries: {}\n")
    ctx = AppContext(str(cfg / "config.yml"), config_dir=str(cfg),
                     db_path=str(cfg / "jobs.db"), overrides_path=str(cfg / "overrides.db"))
    jf = MagicMock()
    jf.get_items.return_value = [
        Item(id=A, name="Zeta", type="BoxSet", child_count=3, image_tags={"Primary": "t"}),
        Item(id=B, name="alpha", type="BoxSet"),
    ]
    jf.create_collection.return_value = {"Id": "c" * 32}
    ctx.make_jellyfin = lambda cfg=None: jf
    return TestClient(create_app(ctx)), jf, cfg


@pytest.fixture
def live(tmp_path, monkeypatch):
    c, jf, cfg = _client(tmp_path, monkeypatch, dry_run=False)
    with c:
        yield c, jf, cfg


def test_list_marks_managed_and_sorts_by_name(live):
    c, jf, cfg = live
    managed_collections.update(cfg, add=[A])
    r = c.get("/api/collections").json()["collections"]
    assert [x["name"] for x in r] == ["alpha", "Zeta"]
    assert r[1] == {"id": A, "name": "Zeta", "child_count": 3, "managed": True,
                    "has_image": True, "image_tag": "t"}
    assert r[0]["managed"] is False


def test_delete_removes_from_jellyfin_and_registry(live):
    c, jf, cfg = live
    managed_collections.update(cfg, add=[A])
    assert c.delete(f"/api/collections/{A}").status_code == 200
    jf.delete_collection.assert_called_once_with(A)
    assert managed_collections.load(cfg) == set()


def test_adopt_and_release(live):
    c, jf, cfg = live
    c.put(f"/api/collections/{B}/managed", json={"managed": True})
    assert managed_collections.load(cfg) == {B}
    c.put(f"/api/collections/{B}/managed", json={"managed": False})
    assert managed_collections.load(cfg) == set()


def test_edit_members_and_create(live):
    c, jf, cfg = live
    assert c.post(f"/api/collections/{A}/items", json={"add": [B], "remove": []}).status_code == 200
    jf.add_to_collection.assert_called_once_with(A, [B])
    jf.remove_from_collection.assert_not_called()
    r = c.post("/api/collections", json={"name": " Mine ", "ids": [B]})
    assert r.json() == {"ok": True, "id": "c" * 32}
    jf.create_collection.assert_called_once_with("Mine", [B])


@pytest.mark.parametrize("bad", ["../../System", "abc", "x" * 32])
def test_ids_are_validated(live, bad):
    c, jf, cfg = live
    assert c.delete(f"/api/collections/{bad}").status_code in (404, 405, 422)  # 405: path normalised, never routed
    assert c.post(f"/api/collections/{A}/items", json={"add": [bad]}).status_code == 422
    jf.delete_collection.assert_not_called()
    jf.add_to_collection.assert_not_called()


def test_dry_run_refuses_jellyfin_writes(tmp_path, monkeypatch):
    c, jf, cfg = _client(tmp_path, monkeypatch, dry_run=True)
    with c:
        assert c.delete(f"/api/collections/{A}").status_code == 409
        assert c.post("/api/collections", json={"name": "x"}).status_code == 409
        assert c.post(f"/api/collections/{A}/items", json={"add": [B]}).status_code == 409
        assert c.get("/api/collections").status_code == 200
    jf.delete_collection.assert_not_called()
    jf.create_collection.assert_not_called()
    jf.add_to_collection.assert_not_called()


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20


def test_custom_poster_upload(live):
    c, jf, cfg = live
    jf.get_item.return_value = Item(id=A, name="Zeta", type="BoxSet")
    assert c.put(f"/api/collections/{A}/poster", content=PNG).status_code == 200
    jf.upload_image.assert_called_once_with(A, "Primary", PNG, "image/png")


def test_custom_poster_rejects_non_images_and_non_collections(live):
    c, jf, cfg = live
    assert c.put(f"/api/collections/{A}/poster", content=b"<svg/>").status_code == 415
    jf.get_item.return_value = Item(id=A, name="Some film", type="Movie")
    assert c.put(f"/api/collections/{A}/poster", content=PNG).status_code == 400
    jf.upload_image.assert_not_called()


def test_custom_poster_over_cap_is_refused_before_buffering(live, monkeypatch):
    # Audit 2026-12-05 #6: the cap is enforced while streaming, not after reading it all.
    import finmeta.api.routes_collections as rc
    monkeypatch.setattr(rc, "MAX_POSTER_BYTES", 16)
    c, jf, cfg = live
    jf.get_item.return_value = Item(id=A, name="Zeta", type="BoxSet")
    big = (PNG * 4 for _ in range(1))  # generator body: no Content-Length shortcut
    assert c.put(f"/api/collections/{A}/poster", content=big).status_code == 413
    jf.upload_image.assert_not_called()


def test_custom_poster_refused_in_dry_run(tmp_path, monkeypatch):
    c, jf, cfg = _client(tmp_path, monkeypatch, dry_run=True)
    with c:
        assert c.put(f"/api/collections/{A}/poster", content=PNG).status_code == 409
    jf.upload_image.assert_not_called()


# -- 2026-12-01: poster previews on the Collections page --------------------

def _jpeg_size(data):
    import io

    from PIL import Image
    return Image.open(io.BytesIO(data)).size


def test_poster_preview_generated_thumbnail_and_unknown_id(live, monkeypatch):
    c, _, _ = live
    from finmeta.api import routes_collections
    monkeypatch.setattr(routes_collections, "_PREVIEWS", routes_collections.OrderedDict())
    r = c.get("/api/collection-presets/poster", params={"preset": "tv_currently_airing", "w": 120})
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert _jpeg_size(r.content) == (120, 180)
    assert c.get("/api/collection-presets/poster", params={"holiday": "christmas"}).status_code == 200
    assert c.get("/api/collection-presets/poster", params={"preset": "nope"}).status_code == 404
    assert c.get("/api/collection-presets/poster", params={"preset": "tv_coming_soon",
                                                           "w": 5000}).status_code == 422


def test_poster_preview_kometa_falls_back_and_is_not_cached_on_failure(live, monkeypatch):
    c, _, _ = live
    from finmeta.api import routes_collections
    monkeypatch.setattr(routes_collections, "_PREVIEWS", routes_collections.OrderedDict())
    urls = []

    def boom(url, **kw):
        urls.append(url)
        raise OSError("offline")
    monkeypatch.setattr(routes_collections, "fetch_bytes", boom)
    q = {"preset": "award_oscar_picture", "source": "kometa", "w": 100}
    assert c.get("/api/collection-presets/poster", params=q).status_code == 200  # generated card
    assert urls == [routes_collections.KOMETA_IMAGES_BASE + "award/oscars/best_picture_winner.jpg"]
    c.get("/api/collection-presets/poster", params=q)
    assert len(urls) == 2  # the failure was not cached
    # Kometa has no Best Actor poster: Finmeta's own, no download attempted.
    c.get("/api/collection-presets/poster", params={**q, "preset": "award_oscar_actor"})
    assert len(urls) == 2


def test_catalog_carries_the_poster_design_version(live):
    from finmeta.engine.collection_poster import DESIGN_VERSION
    c, _, _ = live
    assert c.get("/api/collection-presets").json()["poster_design"] == DESIGN_VERSION


def test_network_preview_draws_the_kometa_network_logo(live, monkeypatch):
    import io

    from PIL import Image

    from finmeta.api import routes_collections
    monkeypatch.setattr(routes_collections, "_PREVIEWS", routes_collections.OrderedDict())
    logo = io.BytesIO()
    Image.new("RGBA", (300, 100), (40, 140, 60, 255)).save(logo, "PNG")
    urls = []
    monkeypatch.setattr(routes_collections, "fetch_bytes",
                        lambda url, **kw: urls.append(url) or logo.getvalue())
    r = live[0].get("/api/collection-presets/poster", params={"preset": "network_the_cw"})
    assert r.status_code == 200 and urls == [
        routes_collections.KOMETA_IMAGES_BASE + "network/logos/The%20CW.png"]
    px = Image.open(io.BytesIO(r.content)).convert("RGB").getpixel((120, 180))  # logo centre
    assert px[1] > px[0] and px[1] > px[2]  # the green logo is on the poster


def test_a_server_without_collections_gets_409_not_a_crash(live):
    c, jf, cfg = live
    jf.capabilities = frozenset({"item_paths"})  # Silo level A
    r = c.get("/api/collections")
    assert r.status_code == 409 and "does not support collections" in r.json()["detail"]
    jf.get_items.assert_not_called()


def test_config_reports_the_server_capabilities(live):
    c, jf, cfg = live
    caps = c.get("/api/config").json()["server_capabilities"]
    assert "collections" in caps and caps == sorted(caps)


def test_silo_collection_ids_are_digit_strings(live):
    """Silo's v2 collection ids are digits, not GUIDs (HTTP 422 before, 2026-12-05)."""
    c, jf, cfg = live
    sid = "154953144806207019"
    assert c.post(f"/api/collections/{sid}/items", json={"add": [A], "remove": []}).status_code == 200
    jf.add_to_collection.assert_called_once_with(sid, [A])
    assert c.put(f"/api/collections/{sid}/managed", json={"managed": True}).status_code == 200
    assert c.delete(f"/api/collections/{sid}").status_code == 200
    jf.delete_collection.assert_called_once_with(sid)
