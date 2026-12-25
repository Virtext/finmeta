"""Multi-server: server.type + the MediaServer factory (Phase 1/2)."""
import json

import httpx
import pytest
import respx
from pydantic import ValidationError

from finmeta.config.models import ServerConfig
from finmeta.jellyfin_client import JellyfinClient
from finmeta.jellyfin_client.emby import EmbyClient
from finmeta.jellyfin_client.silo import SiloClient
from finmeta.engine.plan import ApiAction
from finmeta.engine.plan_builder import _server_supported
from finmeta.media_server import make_media_server


def test_server_type_defaults_to_jellyfin_and_builds_jellyfin_client():
    srv = ServerConfig(url="http://jf:8096")
    assert srv.type == "jellyfin"
    client = make_media_server(srv, "t")
    assert type(client) is JellyfinClient
    assert {"collections", "image_upload", "item_paths"} <= client.capabilities
    client.close()


def test_silo_requires_its_api_url():
    with pytest.raises(ValidationError, match="silo_api_url"):
        ServerConfig(url="http://x", type="silo")


def test_unknown_server_type_is_rejected():
    with pytest.raises(ValidationError):
        ServerConfig(url="http://x", type="plex")


@respx.mock
def test_emby_prefix_keeps_reverse_proxy_path_and_reads_items_under_user():
    client = make_media_server(ServerConfig(url="http://h", type="emby", base_path="/proxy"), "t")
    assert isinstance(client, EmbyClient)
    client.user_id = "u1"
    # Emby answers 404 on /Items/{id}; the item lives under the user
    respx.get("http://h/proxy/emby/Users/u1/Items/7").mock(return_value=httpx.Response(
        200, json={"Id": "7", "Type": "BoxSet", "Name": "C", "LockData": True}))
    post = respx.post("http://h/proxy/emby/Items/7").mock(return_value=httpx.Response(204))
    assert client.get_item("7").type == "BoxSet"
    client.unlock_item("7")
    assert post.called
    client.close()


@respx.mock
@pytest.mark.parametrize("path, folder", [
    ("/media/Movies/A/A.mkv", "/media/Movies/A"), (r"D:\Movies\A\A.mkv", r"D:\Movies\A")])
def test_emby_refresh_reports_the_item_folder_so_new_theme_songs_are_found(path, folder):
    client = make_media_server(ServerConfig(url="http://h", type="emby"), "t")
    client.user_id = "u1"
    respx.post("http://h/emby/Items/7/Refresh").mock(return_value=httpx.Response(204))
    respx.get("http://h/emby/Users/u1/Items/7").mock(return_value=httpx.Response(
        200, json={"Id": "7", "Type": "Movie", "Path": path, "IsFolder": False}))
    upd = respx.post("http://h/emby/Library/Media/Updated").mock(return_value=httpx.Response(204))
    client.refresh_item("7")
    assert json.loads(upd.calls.last.request.content) == {
        "Updates": [{"Path": folder, "UpdateType": "Modified"}]}
    client.close()


def _silo():
    srv = ServerConfig(url="http://jf", type="silo", silo_api_url="http://web")
    client = make_media_server(srv, "sa_x")
    assert isinstance(client, SiloClient)
    client.user_id = "u1"
    return client


def _silo_info(major=2, digest="fb59f0762a44a0653911500434a04f740ce9668cf3c7599bc4ce25d415449444"):
    """GET /api/v2/system/info as Silo sends it (no auth; measured 2026-12-03)."""
    return respx.get("http://web/api/v2/system/info").mock(return_value=httpx.Response(200, json={
        "server_version": "cf67b46d", "api_major": major, "contract_digest": digest}))


@respx.mock
def test_silo_replaces_synthetic_paths_and_refreshes_via_v2():
    client = _silo()
    _silo_info()
    respx.get("http://jf/Items").mock(return_value=httpx.Response(200, json={"Items": [
        {"Id": "m1", "Type": "Movie", "Path": "/silo/1.mkv", "ProviderIds": {"Tmdb": "105"}},
        {"Id": "s1", "Type": "Series", "Path": "/silo/2", "ProviderIds": {"Tmdb": "1396"}},
        {"Id": "e1", "Type": "Episode", "Path": "/silo/3.mkv"}], "TotalRecordCount": 3}))
    catalog = {  # Silo keys this series by tvdb although it has a tmdb id (seen 2026-12-02)
        "movie": [{"type": "movie", "content_id": "movie-tmdb-105", "tmdb_id": "105",
                   "versions": [{"file_path": "/mnt/media/Movies/A/A.mkv"}]}],
        "series": [{"type": "series", "content_id": "series-tvdb-81189", "tmdb_id": "1396"}]}
    respx.get("http://web/api/v2/admin/catalog/items").mock(side_effect=lambda req: httpx.Response(
        200, json={"items": catalog[req.url.params["type"]], "page": {"has_more": False}}))
    files = respx.get("http://web/api/v2/admin/items/series-tvdb-81189/files").mock(
        return_value=httpx.Response(200, json={"items": [
            {"file_path": "/mnt/media/Shows/B/Season 01/e1.mkv", "observed_root_path": "/mnt/media/Shows/B"},
            {"file_path": "/mnt/media/Shows/B/Season 01/e2.mkv", "observed_root_path": "/mnt/media/Shows/B"}]}))
    refresh = respx.post("http://web/api/v2/admin/items/movie-tmdb-105/refresh-metadata").mock(
        return_value=httpx.Response(202))

    items = client.get_items()
    assert [i.path for i in items] == ["/mnt/media/Movies/A/A.mkv", "/mnt/media/Shows/B", "/silo/3.mkv"]
    client.get_items()
    assert files.call_count == 1  # series folder looked up once
    client.refresh_item("m1")
    assert refresh.called
    assert refresh.calls.last.request.headers["Authorization"] == "Bearer sa_x"
    client.close()


@respx.mock
def test_silo_fills_community_rating_from_the_catalog():
    """Silo's Jellyfin port sends no CommunityRating, so poster rotation found no
    rated titles; the v2 catalog's rating_tmdb fills it (2026-12-03)."""
    client = _silo()
    _silo_info()
    respx.get("http://jf/Items").mock(return_value=httpx.Response(200, json={"Items": [
        {"Id": "m1", "Type": "Movie", "ProviderIds": {"Tmdb": "105"}},
        {"Id": "m2", "Type": "Movie", "ProviderIds": {"Tmdb": "106"}},
        {"Id": "m3", "Type": "Movie", "ProviderIds": {"Tmdb": "107"}, "CommunityRating": 6.1}],
        "TotalRecordCount": 3}))
    respx.get("http://web/api/v2/admin/catalog/items").mock(return_value=httpx.Response(200, json={
        "items": [{"type": "movie", "content_id": f"movie-tmdb-{t}", "tmdb_id": t, "rating_tmdb": r}
                  for t, r in (("105", 7.84), ("106", None), ("107", "8.0"))],
        "page": {"has_more": False}}))
    assert [i.community_rating for i in client.get_items()] == [7.8, None, 6.1]
    client.close()


def test_plan_skips_what_the_server_cannot_do():
    acts = [ApiAction(action="create", kind="collection", name="C", add_ids=["1"]),
            ApiAction(action="create", kind="playlist", name="P", add_ids=["1"])]
    kept, warnings = _server_supported(_silo(), acts)  # Silo level B: collections, no playlists
    assert kept == acts[:1] and warnings[0].count == 1
    full = make_media_server(ServerConfig(url="http://jf"), "t")
    assert _server_supported(full, acts) == (acts, [])


def test_server_capabilities_without_connecting():
    from finmeta.media_server import server_capabilities
    assert "collections" in server_capabilities("emby")
    assert "collections" in server_capabilities("silo")
    assert "playlists" not in server_capabilities("silo")


@pytest.mark.parametrize("given, server_type, expected", [
    (None, "silo", "SILO_API_KEY"), (None, "jellyfin", "JELLYFIN_API_KEY"),
    ("JELLYFIN_API_KEY", "emby", "EMBY_API_KEY"),   # the UI saves defaults back explicitly
    ("SILO_API_KEY", "jellyfin", "JELLYFIN_API_KEY"),
    ("MY_KEY", "emby", "MY_KEY")])                   # a name of the user's own is kept
def test_api_key_env_follows_the_server_type(given, server_type, expected):
    kw = {"api_key_env": given} if given else {}
    srv = ServerConfig(url="http://x", type=server_type, silo_api_url="http://w", **kw)
    assert srv.api_key_env == expected


@respx.mock
def test_silo_collections_go_through_v2_with_content_ids():
    client = _silo()
    _silo_info()
    respx.get("http://jf/Items").mock(return_value=httpx.Response(200, json={"Items": [
        {"Id": "aa-1", "Type": "Movie", "Path": "/silo/1.mkv", "ProviderIds": {"Tmdb": "105"}},
        {"Id": "aa-2", "Type": "Movie", "Path": "/silo/2.mkv", "ProviderIds": {"Tmdb": "129"}}],
        "TotalRecordCount": 2}))
    respx.get("http://web/api/v2/admin/catalog/items").mock(return_value=httpx.Response(200, json={
        "items": [{"type": "movie", "content_id": f"movie-tmdb-{t}", "tmdb_id": t,
                   "library_ids": ["1"], "versions": [{"file_path": f"/m/{t}.mkv"}]}
                  for t in ("105", "129")], "page": {"has_more": False}}))
    created = respx.post("http://web/api/v2/admin/collections").mock(return_value=httpx.Response(
        201, json={"id": "77", "title": "Nolan", "item_count": 0, "poster_url": ""}))
    put = respx.put(url__regex=r"http://web/api/v2/admin/collections/77/items/.*").mock(
        return_value=httpx.Response(204))
    respx.get("http://web/api/v2/admin/collections").mock(return_value=httpx.Response(200, json={
        "items": [{"id": "77", "title": "Nolan", "item_count": 2, "poster_url": ""}]}))
    respx.get("http://web/api/v2/admin/collections/77/items").mock(return_value=httpx.Response(
        200, json={"items": [{"media_item_id": "movie-tmdb-105", "title": "A", "position": 0}],
                   "page": {"has_more": False}}))
    respx.get("http://web/api/v2/admin/collections/77").mock(return_value=httpx.Response(
        200, json={"id": "77"}, headers={"ETag": '"v1"'}))
    deleted = respx.delete("http://web/api/v2/admin/collections/77").mock(
        return_value=httpx.Response(204))

    client.get_items()  # the engine has seen the items: compat id <-> content id is known
    assert client.create_collection("Nolan", ["aa-1", "aa-2"]) == {"Id": "77"}
    assert json.loads(created.calls.last.request.content) == {
        "title": "Nolan", "library_id": "1", "library_ids": ["1"]}
    assert [c.request.url.path.rsplit("/", 1)[1] for c in put.calls] == ["movie-tmdb-105", "movie-tmdb-129"]
    assert [(i.id, i.type) for i in client.get_items(parent_id="77", recursive=False)] == [("aa-1", "Movie")]
    assert client.get_collection_by_name("Nolan").type == "BoxSet"
    client.delete_collection("77")
    assert deleted.calls.last.request.headers["If-Match"] == '"v1"'
    client.close()


@respx.mock
def test_silo_maps_seasons_and_episodes_from_the_series_file_list():
    client = _silo()
    _silo_info()
    series = {"Id": "s1", "Type": "Series", "ProviderIds": {"Tmdb": "1396"}}
    respx.get("http://jf/Items/s1").mock(return_value=httpx.Response(200, json=series))
    respx.get("http://jf/Items").mock(return_value=httpx.Response(200, json={"Items": [
        {"Id": "se1", "Type": "Season", "IndexNumber": 1, "SeriesId": "s1"},
        {"Id": "e1", "Type": "Episode", "Path": "/silo/14.mkv", "ParentIndexNumber": 1,
         "IndexNumber": 1, "SeriesId": "s1"},
        {"Id": "e2", "Type": "Episode", "Path": "/silo/15.mkv", "ParentIndexNumber": 1,
         "IndexNumber": 2, "SeriesId": "s1"},   # double episode stored as E01 only: not guessed
        {"Id": "e9", "Type": "Episode", "Path": "/silo/99.mkv", "IndexNumber": 1}],
        "TotalRecordCount": 4}))
    respx.get("http://web/api/v2/admin/catalog/items").mock(return_value=httpx.Response(200, json={
        "items": [{"type": "series", "content_id": "series-tvdb-81189", "tmdb_id": "1396"}],
        "page": {"has_more": False}}))
    root = "/mnt/media/Shows/B"
    pages = [{"items": [{"file_path": f"{root}/Season 01/B S01E01.mkv", "observed_root_path": root,
                         "season_number": 1, "episode_number": 1}],
              "page": {"has_more": True, "next_cursor": "c2"}},
             {"items": [{"file_path": f"{root}/Season 02/B S02E01.mkv", "observed_root_path": root,
                         "season_number": 2, "episode_number": 1}], "page": {"has_more": False}}]
    files = respx.get("http://web/api/v2/admin/items/series-tvdb-81189/files").mock(
        side_effect=lambda req: httpx.Response(200, json=pages[1 if req.url.params.get("cursor") else 0]))
    refresh = respx.post("http://web/api/v2/admin/items/series-tvdb-81189/refresh-metadata").mock(
        return_value=httpx.Response(202))

    items = client.get_items(parent_id="s1", recursive=True)
    assert [(i.id, i.path) for i in items] == [
        ("se1", f"{root}/Season 01"), ("e1", f"{root}/Season 01/B S01E01.mkv"),
        ("e2", None), ("e9", "/silo/99.mkv")]  # no SeriesId: synthetic path, unmapped
    assert files.call_count == 2  # both pages, once per series
    client.refresh_item("se1")    # a season refreshes its series folder
    client.refresh_item("e1")
    assert refresh.call_count == 2
    client.close()


@respx.mock
def test_silo_refuses_an_unknown_api_major_before_any_v2_call():
    from finmeta.jellyfin_client.client import JellyfinError
    client = _silo()
    _silo_info(major=3)
    catalog = respx.get("http://web/api/v2/admin/catalog/items").mock(
        return_value=httpx.Response(200, json={"items": []}))
    with pytest.raises(JellyfinError, match=r"API v3 \(build cf67b46d\).*supports Silo API v2 only"):
        client.get_collections()
    assert not catalog.called
    client.close()


@respx.mock
def test_silo_unknown_contract_digest_is_only_logged(caplog):
    client = _silo()
    info = _silo_info(digest="other")
    respx.get("http://web/api/v2/admin/collections").mock(return_value=httpx.Response(
        200, json={"items": []}))
    with caplog.at_level("WARNING"):
        assert client.get_collections() == []
        client.get_collections()
    assert info.call_count == 1  # checked once per client
    assert "not tested" in caplog.text
    client.close()


@respx.mock
def test_silo_v2_waits_out_a_429_and_retries(monkeypatch):
    """Silo rate-limits v2 (one file listing per series): a TV apply failed on
    "429 for GET /api/v2/admin/items/.../files" (2026-12-03). Honour Retry-After."""
    from finmeta.jellyfin_client import silo
    slept = []
    monkeypatch.setattr(silo.time, "sleep", slept.append)
    client = _silo()
    _silo_info()
    route = respx.get("http://web/api/v2/admin/collections").mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "3"}, json={"status": 429}),
        httpx.Response(429, json={"status": 429}),
        httpx.Response(200, json={"items": []})])
    assert client.get_collections() == []
    assert route.call_count == 3
    assert slept[0] == 3 and len(slept) == 2
    client.close()


@respx.mock
def test_silo_v2_gives_up_after_repeated_429(monkeypatch):
    from finmeta.jellyfin_client import silo
    from finmeta.jellyfin_client.client import JellyfinError
    monkeypatch.setattr(silo.time, "sleep", lambda s: None)
    client = _silo()
    _silo_info()
    respx.get("http://web/api/v2/admin/collections").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "9999"}, json={"status": 429}))
    with pytest.raises(JellyfinError, match="429"):
        client.get_collections()
    client.close()


@respx.mock
def test_silo_pins_a_written_local_image_its_current_one_overrides():
    """Seen 2026-12-04: after apply + refresh Silo listed the new local poster.jpg but kept
    a TVDB poster as current, so the overlay never showed. Pin the local one; leave a type
    whose current image is already local (Silo follows that file itself)."""
    client = _silo()
    _silo_info()
    client._content_ids["s1"] = "series-tvdb-9"
    local = "file:///mnt/data/Show; X (2011)/poster.jpg?v=10-20"
    respx.get("http://web/api/v2/admin/items/series-tvdb-9/images").mock(
        return_value=httpx.Response(200, json={
            "items": [
                {"provider_id": "local", "type": "poster", "original_url": local},
                {"provider_id": "local", "type": "backdrop",
                 "original_url": "file:///mnt/data/Show; X (2011)/backdrop.jpg?v=1-2"},
                {"provider_id": "tvdb", "type": "poster", "original_url": "tvdb://p/1.jpg"}],
            "page": {"has_more": False},
            "current": {"poster_url": "tvdb/series/9/poster/original.ab.webp",
                        "backdrop_url": "local/series/series-tvdb-9/cd/backdrop/original.ef.webp"}}))
    apply = respx.post("http://web/api/v2/admin/items/series-tvdb-9/images/apply").mock(
        return_value=httpx.Response(200, json={"content_id": "series-tvdb-9", "stored_path": "x",
                                               "thumbhash": "y"}))

    assert client.pin_local_images("s1", {"poster": "poster.jpg", "backdrop": "backdrop.jpg",
                                          "logo": "logo.png"}) == 1
    assert apply.call_count == 1
    assert json.loads(apply.calls.last.request.content) == {
        "original_url": local, "type": "poster", "provider_id": "local"}
    assert "pin_local_images" in client.capabilities
    client.close()


@respx.mock
def test_silo_maps_a_series_without_a_tmdb_provider_id_by_tvdb_or_imdb():
    """Silo's compat item for a series can carry only Imdb/Tvdb ids (seen
    2026-12-05): without a fallback it got no content id, so adding it to a
    collection failed with "no Silo content id for item ..."."""
    client = _silo()
    _silo_info()
    respx.get("http://jf/Items").mock(return_value=httpx.Response(200, json={"Items": [
        {"Id": "s1", "Type": "Series", "ProviderIds": {"Tvdb": "81189", "Imdb": "tt1"}},
        {"Id": "s2", "Type": "Series", "ProviderIds": {"Imdb": "tt2"}},
        {"Id": "s3", "Type": "Series", "ProviderIds": {"Imdb": "tt9"}}], "TotalRecordCount": 3}))
    respx.get("http://web/api/v2/admin/catalog/items").mock(return_value=httpx.Response(200, json={
        "items": [{"type": "series", "content_id": "series-tvdb-81189", "tmdb_id": 1396,
                   "tvdb_id": 81189, "imdb_id": "tt1", "library_ids": ["2"]},
                  {"type": "series", "content_id": "series-tvdb-5", "tvdb_id": 5, "imdb_id": "tt2",
                   "library_ids": ["2"]}],
        "page": {"has_more": False}}))
    respx.get(url__regex=r"http://web/api/v2/admin/items/.*/files").mock(
        return_value=httpx.Response(200, json={"items": [], "page": {"has_more": False}}))
    respx.get("http://jf/Items/s3").mock(return_value=httpx.Response(200, json={
        "Id": "s3", "Type": "Series", "ProviderIds": {"Imdb": "tt9"}}))
    client.get_items()
    assert client._content_id("s1") == ("s1", "series-tvdb-81189")
    assert client._content_id("s2") == ("s2", "series-tvdb-5")
    with pytest.raises(ValueError, match="no Silo content id"):
        client._content_id("s3")
    client.close()


@respx.mock
def test_silo_maps_a_title_it_has_not_matched_itself():
    """A title Silo has no TMDb/TVDB/IMDb id for is "local-<28 hex>" in the catalog, and its
    compat id ends in the same 28 hex digits (seen 2026-12-25). It got no content id, so one
    such film made the whole collection fail."""
    client = _silo()
    _silo_info()
    film, unknown = "02c4aaaa-bbbb-cccc-dddd-eeeeffff0001", "02c4aaaa-bbbb-cccc-dddd-eeeeffff0002"
    respx.get("http://jf/Items").mock(return_value=httpx.Response(200, json={"Items": [
        {"Id": film, "Type": "Movie", "Path": "/silo/1.mkv", "ProviderIds": {}},
        {"Id": unknown, "Type": "Movie", "Path": "/silo/2.mkv"}], "TotalRecordCount": 2}))
    catalog = respx.get("http://web/api/v2/admin/catalog/items").mock(
        return_value=httpx.Response(200, json={
            "items": [{"type": "movie", "content_id": "local-aaaabbbbccccddddeeeeffff0001",
                       "library_ids": ["1"], "versions": [{"file_path": "/media/A/a.mkv"}]}],
            "page": {"has_more": False}}))
    respx.get("http://web/api/v2/admin/collections").mock(return_value=httpx.Response(200, json={
        "items": [{"id": "7", "title": "Genre"}]}))
    respx.get("http://web/api/v2/admin/collections/7/items").mock(
        return_value=httpx.Response(200, json={
            "items": [{"media_item_id": "local-aaaabbbbccccddddeeeeffff0001", "title": "A"}],
            "page": {"has_more": False}}))
    assert [i.path for i in client.get_items()] == ["/media/A/a.mkv", None]
    assert catalog.call_count == 1  # an unknown one does not load the whole catalog again
    assert client._content_id(film)[1] == "local-aaaabbbbccccddddeeeeffff0001"
    assert [(m.id, m.type) for m in client.get_items(parent_id="7")] == [(film, "Movie")]
    client.close()


@respx.mock
def test_silo_collage_is_no_poster_and_the_tag_ignores_the_url_signature():
    """Silo shows a collage for a collection without a poster, so Finmeta took it
    for someone else's poster and never set its own (2026-12-05). Its poster URLs
    carry exp/sig query values that change over time."""
    client = _silo()
    _silo_info()
    respx.get("http://web/api/v2/admin/collections").mock(return_value=httpx.Response(200, json={
        "items": [
            {"id": "1", "title": "Top", "poster_is_collage": True,
             "poster_url": "/api/v2/artwork/collection-images/a/collage/w300.b.webp?exp=1&sig=x"},
            {"id": "2", "title": "Own", "poster_is_collage": False,
             "poster_url": "/api/v2/artwork/collection-images/c/poster/w300.d.webp?exp=1&sig=y"}]}))
    tags = {c.name: c.image_tags for c in client.get_collections()}
    assert tags == {"Top": {}, "Own": {
        "Primary": "/api/v2/artwork/collection-images/c/poster/w300.d.webp"}}
    client.close()


@respx.mock
def test_silo_poster_on_another_host_is_not_fetched_with_the_key():
    # Audit 2026-12-05 #13: urljoin with an absolute/protocol-relative URL
    # would have sent the Bearer key to that other host.
    client = _silo()
    _silo_info()
    respx.get("http://web/api/v2/admin/collections").mock(return_value=httpx.Response(200, json={
        "items": [{"id": "1", "title": "A", "poster_url": "https://cdn.example/p.jpg"},
                  {"id": "2", "title": "B", "poster_url": "//cdn.example/p.jpg"}]}))
    other = respx.get(url__regex=r"https://cdn\.example/.*").mock(return_value=httpx.Response(200))
    client.get_collections()
    assert client.get_image_bytes("1", "Primary") is None
    assert client.get_image_bytes("2", "Primary") is None
    assert not other.called
    client.close()


@respx.mock
def test_silo_collection_whose_member_add_fails_is_still_returned():
    # Audit 2026-12-05 #12: without the id the run never records the collection
    # as Finmeta's, and every later run refuses it as "not created by Finmeta".
    client = _silo()
    _silo_info()
    respx.get("http://jf/Items").mock(return_value=httpx.Response(200, json={"Items": [
        {"Id": "aa-1", "Type": "Movie", "Path": "/silo/1.mkv", "ProviderIds": {"Tmdb": "105"}}],
        "TotalRecordCount": 1}))
    respx.get("http://web/api/v2/admin/catalog/items").mock(return_value=httpx.Response(200, json={
        "items": [{"type": "movie", "content_id": "movie-tmdb-105", "tmdb_id": "105",
                   "library_ids": ["1"], "versions": [{"file_path": "/m/105.mkv"}]}],
        "page": {"has_more": False}}))
    respx.post("http://web/api/v2/admin/collections").mock(return_value=httpx.Response(
        201, json={"id": "77", "title": "N", "item_count": 0, "poster_url": ""}))
    respx.put(url__regex=r"http://web/api/v2/admin/collections/77/items/.*").mock(
        return_value=httpx.Response(500))
    client.get_items()
    assert client.create_collection("N", ["aa-1"]) == {"Id": "77"}
    client.close()


@respx.mock
def test_silo_add_widens_the_collection_to_a_new_members_library():
    """A collection created with movies only was tied to the movie library; adding a
    series later failed with 404 "Item not found in collection libraries"."""
    client = _silo()
    _silo_info()
    respx.get("http://jf/Items").mock(return_value=httpx.Response(200, json={"Items": [
        {"Id": "aa-1", "Type": "Movie", "Path": "/silo/1.mkv", "ProviderIds": {"Tmdb": "105"}},
        {"Id": "bb-1", "Type": "Series", "ProviderIds": {"Tvdb": "81189"}}],
        "TotalRecordCount": 2}))
    respx.get("http://web/api/v2/admin/catalog/items").mock(return_value=httpx.Response(200, json={
        "items": [{"type": "movie", "content_id": "movie-tmdb-105", "tmdb_id": "105",
                   "library_ids": ["1"], "versions": [{"file_path": "/m/105.mkv"}]},
                  {"type": "series", "content_id": "series-tvdb-81189", "tvdb_id": 81189,
                   "library_ids": ["2"]}],
        "page": {"has_more": False}}))
    respx.get(url__regex=r"http://web/api/v2/admin/items/.*/files").mock(
        return_value=httpx.Response(200, json={"items": [], "page": {"has_more": False}}))
    respx.get("http://web/api/v2/admin/collections/77").mock(return_value=httpx.Response(
        200, json={"id": "77", "library_ids": ["1"]}, headers={"ETag": '"v1"'}))
    patched = respx.patch("http://web/api/v2/admin/collections/77").mock(
        return_value=httpx.Response(200, json={"id": "77", "library_ids": ["1", "2"]}))
    respx.get("http://web/api/v2/admin/collections/77/items").mock(return_value=httpx.Response(
        200, json={"items": [{"media_item_id": "movie-tmdb-105", "position": 0}],
                   "page": {"has_more": False}}))
    put = respx.put("http://web/api/v2/admin/collections/77/items/series-tvdb-81189").mock(
        return_value=httpx.Response(204))

    client.get_items()
    client.add_to_collection("77", ["bb-1"])
    assert patched.calls.last.request.headers["If-Match"] == '"v1"'
    assert json.loads(patched.calls.last.request.content) == {"library_ids": ["1", "2"]}
    assert json.loads(put.calls.last.request.content) == {"position": 1}

    # A member already inside the collection's libraries needs no PATCH.
    respx.put("http://web/api/v2/admin/collections/77/items/movie-tmdb-105").mock(
        return_value=httpx.Response(204))
    client.add_to_collection("77", ["aa-1"])
    assert patched.call_count == 1
    client.close()
