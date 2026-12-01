"""2026-11-30: collection posters (TMDb for franchises, generated otherwise)."""
import io
from unittest.mock import MagicMock, patch

from PIL import Image

from finmeta.config import Config, ServerConfig
from finmeta.engine import executor
from finmeta.engine.collection_poster import generated_poster, is_image, logo_poster, tmdb_poster_url
from finmeta.engine.plan import ApiAction, ItemPlan
from finmeta.engine.plan_builder import _build_api_actions
from finmeta.jellyfin_client.types import Item

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20


def test_generated_poster_is_a_2x3_jpeg_even_for_awkward_titles():
    for title in ["A24", "Walt Disney Animation Studios", "Supercalifragilisticexpialidocious" * 3, "Ünïcødé 🎃"]:
        data = generated_poster(title)
        assert is_image(data) == "image/jpeg"
        assert Image.open(io.BytesIO(data)).size == (1000, 1500)


def test_tmdb_poster_url_only_accepts_plain_tmdb_paths():
    base = "https://image.tmdb.org/t/p"
    assert tmdb_poster_url(base, "/abc_D-1.jpg") == "https://image.tmdb.org/t/p/w780/abc_D-1.jpg"
    for bad in [None, "", "/../x.jpg", "//evil.example/x.jpg", "/a/b.jpg", "/x.svg"]:
        assert tmdb_poster_url(base, bad) is None


def _coll(cid, name, image=False):
    return Item(id=cid, name=name, type="BoxSet", image_tags={"Primary": "t"} if image else {})


def test_posters_only_for_managed_collections_without_an_image(tmp_path):
    jf = MagicMock()
    jf.get_collections.return_value = [
        _coll("1", "Pixar"), _coll("2", "Has Image", image=True), _coll("3", "Not Ours"),
        _coll("4", "Not In Run"), _coll("5", "Franchise"),
    ]
    actions = [ApiAction(action="sync", kind="collection", name=n) for n in
               ["Pixar", "Has Image", "Not Ours"]]
    actions.append(ApiAction(action="sync", kind="collection", name="Franchise",
                             poster_url="https://image.tmdb.org/t/p/w780/p.jpg"))
    with patch.object(executor, "fetch_bytes", return_value=PNG) as fetch:
        n, warns = executor._ensure_collection_posters(actions, jf, {"1", "2", "4", "5"}, tmp_path)
    assert (n, warns) == (2, [])
    fetch.assert_called_once_with("https://image.tmdb.org/t/p/w780/p.jpg")
    calls = {c.args[0]: c.args for c in jf.upload_image.call_args_list}
    assert set(calls) == {"1", "5"}
    assert calls["5"][2:] == (PNG, "image/png")
    assert calls["1"][3] == "image/jpeg"


def test_bad_tmdb_bytes_fall_back_to_generated_and_upload_errors_warn(tmp_path):
    jf = MagicMock()
    jf.get_collections.return_value = [_coll("5", "F")]
    jf.upload_image.side_effect = [None]
    a = [ApiAction(action="sync", kind="collection", name="F", poster_url="https://image.tmdb.org/t/p/w780/p.jpg")]
    with patch.object(executor, "fetch_bytes", return_value=b"<html>nope"):
        n, _ = executor._ensure_collection_posters(a, jf, {"5"}, tmp_path)
    assert n == 1 and jf.upload_image.call_args.args[3] == "image/jpeg"
    jf.upload_image.side_effect = RuntimeError("boom")
    n, warns = executor._ensure_collection_posters(a, jf, {"5"}, tmp_path)
    assert n == 0 and "boom" in warns[0]


def test_franchise_action_carries_tmdb_poster_url():
    tmdb = MagicMock(image_base="https://image.tmdb.org/t/p")
    coll = {"id": 1, "name": "Saga Collection", "poster_path": "/saga.jpg"}
    tmdb.movie_details.side_effect = lambda tid, language=None: {"belongs_to_collection": coll}
    cfg = Config(dry_run=True, server=ServerConfig(url="http://x"), collection_presets=["franchises"])
    items = [ItemPlan(item_id=f"m{i}", item_name="x", media_type="movie", tmdb_id=i) for i in (1, 2)]
    (a,) = _build_api_actions(cfg, items, tmdb=tmdb, language="en")
    assert a.poster_url == "https://image.tmdb.org/t/p/w780/saga.jpg"


def _png(color, size=(400, 120)):
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    img.paste(Image.new("RGBA", (300, 80), color), (50, 20))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def test_logo_poster_background_contrasts_with_the_logo():
    # 2026-12-01 design (operator): dark fade in a logo-derived colour for every logo;
    # black/grey logos are turned white. The logo must stand out from the background.
    for color in [(0, 0, 0, 255), (255, 255, 255, 255), (15, 25, 70, 255), (40, 140, 60, 255)]:
        img = Image.open(io.BytesIO(logo_poster(_png(color), "Studio"))).convert("L")
        assert img.size == (1000, 1500)
        logo, corner = img.getpixel((500, 750)), img.getpixel((5, 5))
        assert logo - corner > 90, (color, logo, corner)
    # fully transparent logo must not crash
    assert is_image(logo_poster(_png((0, 0, 0, 0)))) == "image/jpeg"


def test_studio_collection_gets_logo_poster_and_falls_back_to_generated(tmp_path):
    jf = MagicMock()
    jf.get_collections.return_value = [_coll("1", "Paramount Pictures")]
    a = [ApiAction(action="sync", kind="collection", name="Paramount Pictures",
                   poster_logo_url="https://image.tmdb.org/t/p/w500/logo.png")]
    with patch.object(executor, "fetch_bytes", return_value=_png((0, 0, 200, 255))):
        assert executor._ensure_collection_posters(a, jf, {"1"}, tmp_path) == (1, [])
    data = jf.upload_image.call_args.args[2]
    assert Image.open(io.BytesIO(data)).getpixel((500, 750))[2] > 150  # the logo, centred
    with patch.object(executor, "fetch_bytes", side_effect=RuntimeError("offline")):
        assert executor._ensure_collection_posters(a, jf, {"1"}, tmp_path) == (1, [])
    assert jf.upload_image.call_args.args[3] == "image/jpeg"


def test_studio_action_carries_company_logo_url():
    tmdb = MagicMock(image_base="https://image.tmdb.org/t/p")
    tmdb.movie_details.side_effect = lambda tid, language=None: {"production_companies": [{"id": 4}]}
    tmdb.company_details.return_value = {"name": "Paramount", "logo_path": "/pm.png"}
    cfg = Config(dry_run=True, server=ServerConfig(url="http://x"), collection_presets=["studio_paramount"])
    items = [ItemPlan(item_id="m1", item_name="x", media_type="movie", tmdb_id=1)]
    (a,) = _build_api_actions(cfg, items, tmdb=tmdb, language="en")
    assert a.add_ids == ["m1"]
    assert a.poster_logo_url == "https://image.tmdb.org/t/p/w500/pm.png"
    tmdb.company_details.assert_called_once_with(4)
    tmdb.company_details.side_effect = RuntimeError("TMDb down")
    (a,) = _build_api_actions(cfg, items, tmdb=tmdb, language="en")
    assert a.add_ids == ["m1"] and a.poster_logo_url is None


# -- 2026-12-01: styled cards, Kometa posters, redrawing Finmeta's own posters --

def test_generated_poster_takes_kicker_and_accent_and_ignores_a_bad_colour():
    for accent in ("#D4AF37", "not-a-colour", None):
        data = generated_poster("Oscar Best Picture Winners", "Academy Awards", accent)
        assert is_image(data) == "image/jpeg"
        assert Image.open(io.BytesIO(data)).size == (1000, 1500)


def test_kometa_poster_is_tried_first_then_falls_back(tmp_path):
    jf = MagicMock()
    jf.get_collections.return_value = [_coll("1", "Pixar")]
    a = [ApiAction(action="sync", kind="collection", name="Pixar",
                   poster_kometa_url="https://raw.githubusercontent.com/k/Pixar.jpg",
                   poster_logo_url="https://image.tmdb.org/t/p/w500/logo.png")]
    jpeg = b"\xff\xd8\xff" + b"x" * 20
    with patch.object(executor, "fetch_bytes", return_value=jpeg) as fetch:
        executor._ensure_collection_posters(a, jf, {"1"}, tmp_path)
    assert fetch.call_args_list[0].args[0].endswith("Pixar.jpg")
    assert jf.upload_image.call_args.args[2:] == (jpeg, "image/jpeg")
    with patch.object(executor, "fetch_bytes", side_effect=[OSError("404"), _png((0, 0, 200, 255))]):
        executor._ensure_collection_posters(a, jf, {"1"}, tmp_path)  # Kometa fails -> logo poster
    assert jf.upload_image.call_count == 2 and jf.upload_image.call_args.args[3] == "image/jpeg"


def test_only_finmetas_own_poster_is_redrawn_when_its_look_changes(tmp_path):
    from finmeta.engine import managed_collections
    jf = MagicMock()
    ours = Item(id="1", name="Coming Soon", type="BoxSet", image_tags={"Primary": "t1"})
    users = Item(id="2", name="Currently Airing", type="BoxSet", image_tags={"Primary": "u9"})
    jf.get_collections.side_effect = lambda: [ours, users]
    acts = [ApiAction(action="sync", kind="collection", name="Coming Soon", poster_kicker="TV"),
            ApiAction(action="sync", kind="collection", name="Currently Airing", poster_kicker="TV")]
    managed_collections.save_posters(tmp_path, {"1": {"tag": "t1", "sig": "old"},
                                                "2": {"tag": "t2", "sig": "old"}})
    assert executor._ensure_collection_posters(acts, jf, {"1", "2"}, tmp_path) == (1, [])
    assert [c.args[0] for c in jf.upload_image.call_args_list] == ["1"]  # "2" was re-uploaded by the user
    # Re-run with the same look: nothing to redraw.
    assert executor._ensure_collection_posters(acts, jf, {"1", "2"}, tmp_path) == (0, [])


def test_plan_styles_preset_posters_and_uses_kometa_only_when_chosen():
    items = [ItemPlan(item_id="m", item_name="m", media_type="movie", tmdb_id=1)]
    tmdb = MagicMock()
    tmdb.movie_details.return_value = {"popularity": 5}
    for source in ("generated", "kometa"):
        cfg = Config(dry_run=True, server=ServerConfig(url="http://x:8096"),
                     collection_presets=["top_popular_movies"], collection_posters=source)
        a = next(x for x in _build_api_actions(cfg, items, tmdb=tmdb, language="en")
                 if x.name == "Top 50 Popular Movies")
        assert (a.poster_kicker, a.poster_accent) == ("Top charts", "#2563EB")
        assert (a.poster_kometa_url or "").endswith(
            "chart/color/TMDb%20Popular.jpg" if source == "kometa" else "")
        assert (a.poster_kometa_url is None) == (source == "generated")


def test_logo_poster_background_takes_the_logos_colour():
    from PIL import ImageStat
    for logo_rgb, channel in [((30, 160, 50, 255), 1), ((40, 70, 200, 255), 2)]:
        img = Image.open(io.BytesIO(logo_poster(_png(logo_rgb), "x"))).convert("RGB")
        bg = img.crop((0, 600, 120, 900))  # left edge, clear of the logo
        mean = ImageStat.Stat(bg).mean
        assert max(range(3), key=lambda i: mean[i]) == channel, (logo_rgb, mean)


def test_logo_with_light_detail_is_not_flattened_to_white():
    img = Image.new("RGBA", (600, 240), (0, 0, 0, 0))
    img.paste(Image.new("RGBA", (580, 220), (200, 20, 30, 255)), (10, 10))
    img.paste(Image.new("RGBA", (200, 40), (255, 255, 255, 255)), (60, 100))  # "text"
    out = io.BytesIO()
    img.save(out, "PNG")
    poster = Image.open(io.BytesIO(logo_poster(out.getvalue(), "x"))).convert("RGB")
    r, g, b = poster.getpixel((500, 650))  # inside the red block, away from the "text"
    assert r > 150 and g < 90 and b < 90
