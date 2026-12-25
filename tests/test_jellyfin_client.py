"""Unit tests for finmeta.jellyfin_client (respx-mocked HTTP)."""
from __future__ import annotations

import pytest
import respx
import httpx

from finmeta.jellyfin_client import (
    JellyfinClient, JellyfinError,
    PathMapper, translate_path,
    Item, Library, ItemPage,
)
from jf_bootstrap_lib import BootstrapJellyfinClient, ServerResetRequired

BASE = "http://testserver"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _auth_ok():
    """Mock a successful /Users/AuthenticateByName."""
    return respx.post(f"{BASE}/Users/AuthenticateByName").mock(
        return_value=httpx.Response(200, json={
            "AccessToken": "tok123",
            "User": {"Id": "uid-1", "Name": "finmeta"},
        })
    )


def _wizard_not_done():
    return respx.get(f"{BASE}/System/Info/Public").mock(
        return_value=httpx.Response(200, json={
            "ServerName": "test", "Version": "13.0.0",
            "StartupWizardCompleted": False,
        })
    )


def _wizard_done():
    return respx.get(f"{BASE}/System/Info/Public").mock(
        return_value=httpx.Response(200, json={
            "ServerName": "test", "Version": "13.0.0",
            "StartupWizardCompleted": True,
        })
    )


# ---------------------------------------------------------------------------
# system_info
# ---------------------------------------------------------------------------

class TestSystemInfo:
    @respx.mock
    def test_basic(self):
        respx.get(f"{BASE}/System/Info/Public").mock(
            return_value=httpx.Response(200, json={
                "ServerName": "myserver", "Version": "13.0.0",
                "StartupWizardCompleted": False,
            })
        )
        with JellyfinClient(BASE) as c:
            info = c.system_info()
        assert info.server_name == "myserver"
        assert info.version == "13.0.0"
        assert info.startup_wizard_completed is False


# ---------------------------------------------------------------------------
# authenticate
# ---------------------------------------------------------------------------

class TestAuthenticate:
    @respx.mock
    def test_success(self):
        _auth_ok()
        with BootstrapJellyfinClient(BASE) as c:
            auth = c.authenticate("finmeta", "pass")
        assert auth.access_token == "tok123"
        assert auth.user_id == "uid-1"
        assert auth.user_name == "finmeta"
        assert c.token == "tok123"
        assert c.user_id == "uid-1"

    @respx.mock
    def test_error(self):
        respx.post(f"{BASE}/Users/AuthenticateByName").mock(
            return_value=httpx.Response(400, text="Error processing request.")
        )
        with BootstrapJellyfinClient(BASE) as c:
            with pytest.raises(JellyfinError, match="400"):
                c.authenticate("finmeta", "bad")


# ---------------------------------------------------------------------------
# complete_wizard
# ---------------------------------------------------------------------------

class TestCompleteWizard:
    @respx.mock
    def test_full_wizard_flow(self):
        """All wizard steps succeed, user is persisted, auth works."""
        # Step 0: check wizard status
        _wizard_not_done()
        # Step 1: configuration
        respx.post(f"{BASE}/Startup/Configuration").mock(
            return_value=httpx.Response(204)
        )
        # Step 2a: GET /Startup/User (initializes)
        # Step 2b: POST /Startup/User
        respx.post(f"{BASE}/Startup/User").mock(
            return_value=httpx.Response(204)
        )
        # Step 3: GET /Startup/User (verify) -> returns the user
        def _get_user(request):
            # First GET (initialize) returns empty, second GET (verify) returns user
            # We need to differentiate by call count
            return httpx.Response(200, json={"Name": "finmeta", "Password": None})
        respx.get(f"{BASE}/Startup/User").mock(side_effect=_get_user)
        # Step 4: remote access + complete
        respx.post(f"{BASE}/Startup/RemoteAccess").mock(
            return_value=httpx.Response(204)
        )
        respx.post(f"{BASE}/Startup/Complete").mock(
            return_value=httpx.Response(204)
        )
        # Step 5: auth
        _auth_ok()

        with BootstrapJellyfinClient(BASE) as c:
            auth = c.complete_wizard("finmeta", "testpass")
        assert auth.access_token == "tok123"

    @respx.mock
    def test_user_not_persisted_stops(self):
        """POST /Startup/User returns 204 but GET shows Name is empty -> STOP."""
        _wizard_not_done()
        respx.post(f"{BASE}/Startup/Configuration").mock(
            return_value=httpx.Response(204)
        )
        respx.post(f"{BASE}/Startup/User").mock(
            return_value=httpx.Response(204)
        )
        # GET /Startup/User: first call (init) returns {}, second call (verify) returns {}
        call_count = {"n": 0}
        def _get_user(request):
            call_count["n"] += 1
            return httpx.Response(200, json={})
        respx.get(f"{BASE}/Startup/User").mock(side_effect=_get_user)
        # /Startup/Complete should NOT be called
        complete_route = respx.post(f"{BASE}/Startup/Complete").mock(
            return_value=httpx.Response(204)
        )

        with BootstrapJellyfinClient(BASE) as c:
            with pytest.raises(ServerResetRequired, match="test server needs reset"):
                c.complete_wizard("finmeta", "testpass")

        # /Startup/Complete must not have been called
        assert complete_route.call_count == 0

    @respx.mock
    def test_wizard_done_auth_fails(self):
        """Wizard already completed but auth fails -> ServerResetRequired."""
        _wizard_done()
        respx.post(f"{BASE}/Users/AuthenticateByName").mock(
            return_value=httpx.Response(400, text="Error processing request.")
        )
        with BootstrapJellyfinClient(BASE) as c:
            with pytest.raises(ServerResetRequired, match="test server needs reset"):
                c.complete_wizard("finmeta", "badpass")

    @respx.mock
    def test_wizard_done_auth_succeeds(self):
        """Wizard already completed and auth works -> returns AuthResult."""
        _wizard_done()
        _auth_ok()
        with BootstrapJellyfinClient(BASE) as c:
            auth = c.complete_wizard("finmeta", "pass")
        assert auth.access_token == "tok123"


# ---------------------------------------------------------------------------
# least-privilege split (audit 2026-11-11 "D8")
# ---------------------------------------------------------------------------

class TestLeastPrivilegeSplit:
    """The production JellyfinClient must not carry library create/delete,
    the startup wizard, or authenticate -- none of them ever had a
    production caller, and a DELETE /Library/VirtualFolders wrapper plus
    an admin-user-creating wizard shipped in the base client is capability
    nobody needs. BootstrapJellyfinClient (scripts/jf_bootstrap.py + the
    test suite only) carries all of it, on top of everything the base
    client already does."""

    _BOOTSTRAP_ONLY = (
        "authenticate", "wizard_configuration", "wizard_get_user",
        "wizard_create_user", "wizard_remote_access", "wizard_complete",
        "complete_wizard", "library_scan_options", "create_library",
        "delete_library", "refresh_library", "wait_for_scan",
        "count_items", "get_items_by_type",
    )

    def test_base_client_has_none_of_the_bootstrap_methods(self):
        for name in self._BOOTSTRAP_ONLY:
            assert not hasattr(JellyfinClient, name), (
                f"JellyfinClient.{name} should not exist -- it belongs on "
                "BootstrapJellyfinClient only")

    def test_bootstrap_client_has_every_bootstrap_method(self):
        for name in self._BOOTSTRAP_ONLY:
            assert hasattr(BootstrapJellyfinClient, name)

    def test_bootstrap_client_is_a_jellyfin_client(self):
        """It's an addition, not a fork -- base behaviour (get_library,
        get_items, etc.) still works unchanged."""
        assert issubclass(BootstrapJellyfinClient, JellyfinClient)

    @respx.mock
    def test_bootstrap_client_still_has_base_functionality(self):
        respx.get(f"{BASE}/Library/VirtualFolders").mock(
            return_value=httpx.Response(200, json=[
                {"Name": "Movies", "ItemId": "lib-1"},
            ])
        )
        with BootstrapJellyfinClient(BASE) as c:
            lib = c.get_library("Movies")
        assert lib is not None and lib.item_id == "lib-1"


# ---------------------------------------------------------------------------
# path mapping
# ---------------------------------------------------------------------------

class TestPathMapping:
    def test_basic_translate(self):
        entries = [{"jellyfin": "/media", "local": "/work/fixture/library"}]
        local = translate_path("/media/Movies/The Matrix (1999) [tmdbid-603]/The Matrix (1999).mkv", entries)
        assert local == "/work/fixture/library/Movies/The Matrix (1999) [tmdbid-603]/The Matrix (1999).mkv"

    def test_unmapped(self):
        entries = [{"jellyfin": "/media", "local": "/work/fixture/library"}]
        assert translate_path("/opt/other/file.mkv", entries) is None

    def test_none_path(self):
        entries = [{"jellyfin": "/media", "local": "/work/fixture/library"}]
        assert translate_path(None, entries) is None

    def test_empty_path(self):
        entries = [{"jellyfin": "/media", "local": "/work/fixture/library"}]
        assert translate_path("", entries) is None

    def test_exact_prefix(self):
        entries = [{"jellyfin": "/media", "local": "/work/fixture/library"}]
        assert translate_path("/media", entries) == "/work/fixture/library"

    def test_longer_prefix_wins(self):
        entries = [
            {"jellyfin": "/media", "local": "/A"},
            {"jellyfin": "/media/Movies", "local": "/B"},
        ]
        mapper = PathMapper.from_config(entries)
        assert mapper.translate("/media/Movies/x.mkv") == "/B/x.mkv"
        assert mapper.translate("/media/Shows/y.mkv") == "/A/Shows/y.mkv"


# ---------------------------------------------------------------------------
# types
# ---------------------------------------------------------------------------

class TestTypes:
    def test_item_from_dict(self):
        d = {
            "Id": "abc",
            "Name": "The Matrix",
            "Type": "Movie",
            "ParentId": "parent1",
            "Path": "/media/Movies/The Matrix/The Matrix.mkv",
            "ProviderIds": {"Tmdb": "603", "Imdb": "tt0133093"},
            "ImageTags": {"Primary": "tag1"},
            "BackdropImageTags": ["tag2"],
        }
        item = Item.from_dict(d)
        assert item.id == "abc"
        assert item.name == "The Matrix"
        assert item.type == "Movie"
        assert item.path == "/media/Movies/The Matrix/The Matrix.mkv"
        assert item.provider_ids == {"Tmdb": "603", "Imdb": "tt0133093"}
        assert item.tmdb_id() == "603"

    def test_item_tmdb_id_none(self):
        d = {"Id": "x", "Name": "X", "Type": "Movie", "ProviderIds": {}}
        item = Item.from_dict(d)
        assert item.tmdb_id() is None

    def test_library_from_dict(self):
        d = {
            "Name": "Movies",
            "ItemId": "lib1",
            "CollectionType": "movies",
            "Locations": ["/media/Movies"],
            "RefreshStatus": "",
            "RefreshProgress": 0.0,
        }
        lib = Library.from_dict(d)
        assert lib.name == "Movies"
        assert lib.item_id == "lib1"
        assert lib.collection_type == "movies"
        assert lib.locations == ["/media/Movies"]


# ---------------------------------------------------------------------------
# _join / _params
# ---------------------------------------------------------------------------

class TestParams:
    def test_join_none(self):
        from finmeta.jellyfin_client.client import _join
        assert _join(None) is None

    def test_join_list(self):
        from finmeta.jellyfin_client.client import _join
        assert _join(["a", "b", "c"]) == "a,b,c"

    def test_join_bool(self):
        from finmeta.jellyfin_client.client import _join
        assert _join(True) == "true"
        assert _join(False) == "false"

    def test_join_scalar(self):
        from finmeta.jellyfin_client.client import _join
        assert _join(42) == "42"
        assert _join("hello") == "hello"

    def test_params_skips_none(self):
        with JellyfinClient(BASE) as c:
            p = c._params(a="x", b=None, c=1)
        assert p == {"a": "x", "c": "1"}


# ---------------------------------------------------------------------------
# get_items (mocked)
# ---------------------------------------------------------------------------

class TestGetItems:
    @respx.mock
    def test_get_items(self):
        respx.get(f"{BASE}/Items").mock(
            return_value=httpx.Response(200, json={
                "Items": [
                    {"Id": "1", "Name": "Movie A", "Type": "Movie",
                     "Path": "/media/Movies/A/A.mkv", "ProviderIds": {"Tmdb": "100"}},
                    {"Id": "2", "Name": "Movie B", "Type": "Movie",
                     "Path": "/media/Movies/B/B.mkv", "ProviderIds": {"Tmdb": "200"}},
                ],
                "TotalRecordCount": 2,
            })
        )
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            items = c.get_items()
        assert len(items) == 2
        assert items[0].id == "1"
        assert items[0].tmdb_id() == "100"
        assert items[1].tmdb_id() == "200"

    @respx.mock
    def test_count_items(self):
        respx.get(f"{BASE}/Items").mock(
            return_value=httpx.Response(200, json={
                "Items": [{"Id": "1", "Name": "A", "Type": "Movie"}] * 10,
                "TotalRecordCount": 10,
            })
        )
        with BootstrapJellyfinClient(BASE, token="tok", user_id="uid") as c:
            count = c.count_items("lib1")
        assert count == 10


# ---------------------------------------------------------------------------
# get_items_page / iter_items (pagination fix)
# ---------------------------------------------------------------------------

class TestGetItemsPage:
    @respx.mock
    def test_pages_always_have_a_tie_breaker(self):
        route = respx.get(f"{BASE}/Items").mock(return_value=httpx.Response(200, json={"Items": []}))
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            c.get_items_page(limit=50, start_index=0, sort_by=["SortName"])
        assert route.calls[0].request.url.params["sortBy"] == "SortName,Id"

    @respx.mock
    def test_sends_limit_start_index_types_sort(self):
        route = respx.get(f"{BASE}/Items").mock(
            return_value=httpx.Response(200, json={
                "Items": [{"Id": "1", "Name": "A", "Type": "Movie"}],
                "TotalRecordCount": 1,
            })
        )
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            page = c.get_items_page(
                parent_id="lib1", include_item_types=["Movie", "Series"],
                limit=50, start_index=100, sort_by=["SortName", "Id"],
                sort_order="Ascending",
            )
        assert route.called
        req = route.calls[0].request
        qs = dict(httpx.QueryParams(req.url.query))
        assert qs["limit"] == "50"
        assert qs["startIndex"] == "100"
        assert qs["includeItemTypes"] == "Movie,Series"
        assert qs["sortBy"] == "SortName,Id"
        assert qs["sortOrder"] == "Ascending"
        assert qs["enableTotalRecordCount"] == "true"
        assert isinstance(page, ItemPage)
        assert page.total_record_count == 1
        assert page.start_index == 100

    @respx.mock
    def test_total_falls_back_to_page_length_when_missing(self):
        respx.get(f"{BASE}/Items").mock(
            return_value=httpx.Response(200, json={
                "Items": [{"Id": "1", "Name": "A", "Type": "Movie"},
                         {"Id": "2", "Name": "B", "Type": "Movie"}],
                # No TotalRecordCount key at all.
            })
        )
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            page = c.get_items_page(parent_id="lib1", limit=2)
        assert page.total_record_count == 2

    @respx.mock
    def test_get_items_wrapper_still_returns_plain_list(self):
        """get_items() stays a backward-compatible List[Item] wrapper."""
        respx.get(f"{BASE}/Items").mock(
            return_value=httpx.Response(200, json={
                "Items": [{"Id": "1", "Name": "A", "Type": "Movie"}],
                "TotalRecordCount": 1,
            })
        )
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            items = c.get_items(parent_id="lib1")
        assert isinstance(items, list)
        assert items[0].id == "1"


class TestIterItems:
    def _pages(self, all_items, page_size):
        """Build a side_effect that slices `all_items` by startIndex/limit."""
        def _responder(request):
            qs = dict(httpx.QueryParams(request.url.query))
            start = int(qs.get("startIndex", "0"))
            limit = int(qs.get("limit", str(page_size)))
            chunk = all_items[start:start + limit]
            return httpx.Response(200, json={
                "Items": chunk, "TotalRecordCount": len(all_items),
            })
        return _responder

    @respx.mock
    def test_pages_with_offsets_0_n_2n_no_duplicates(self):
        all_items = [{"Id": str(i), "Name": f"Item {i}", "Type": "Movie"}
                    for i in range(7)]
        respx.get(f"{BASE}/Items").mock(side_effect=self._pages(all_items, 3))
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            result = list(c.iter_items(parent_id="lib1", page_size=3))
        assert [it.id for it in result] == [str(i) for i in range(7)]
        assert len(set(it.id for it in result)) == 7

    @respx.mock
    def test_sends_stable_sort_every_page(self):
        all_items = [{"Id": str(i), "Name": f"Item {i}", "Type": "Movie"}
                    for i in range(5)]
        route = respx.get(f"{BASE}/Items").mock(side_effect=self._pages(all_items, 2))
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            list(c.iter_items(parent_id="lib1", page_size=2))
        for call in route.calls:
            qs = dict(httpx.QueryParams(call.request.url.query))
            assert qs["sortBy"] == "SortName,Id"
            assert qs["sortOrder"] == "Ascending"

    @respx.mock
    def test_stops_on_empty_page(self):
        respx.get(f"{BASE}/Items").mock(
            return_value=httpx.Response(200, json={"Items": [], "TotalRecordCount": 0})
        )
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            result = list(c.iter_items(parent_id="lib1", page_size=10))
        assert result == []

    @respx.mock
    def test_stops_when_offset_reaches_total(self):
        all_items = [{"Id": str(i), "Name": f"Item {i}", "Type": "Movie"}
                    for i in range(4)]
        route = respx.get(f"{BASE}/Items").mock(side_effect=self._pages(all_items, 4))
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            result = list(c.iter_items(parent_id="lib1", page_size=4))
        assert len(result) == 4
        assert route.call_count == 1

    @respx.mock
    def test_stops_on_short_page(self):
        all_items = [{"Id": str(i), "Name": f"Item {i}", "Type": "Movie"}
                    for i in range(3)]

        def _responder(request):
            qs = dict(httpx.QueryParams(request.url.query))
            start = int(qs.get("startIndex", "0"))
            limit = int(qs.get("limit", "10"))
            chunk = all_items[start:start + limit]
            # Deliberately omit/garble TotalRecordCount so the "short page"
            # stop condition is exercised independently of the total check.
            return httpx.Response(200, json={"Items": chunk, "TotalRecordCount": 999})

        route = respx.get(f"{BASE}/Items").mock(side_effect=_responder)
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            result = list(c.iter_items(parent_id="lib1", page_size=10))
        assert len(result) == 3
        assert route.call_count == 1

    @respx.mock
    def test_stops_on_page_with_no_new_ids(self):
        """A page that repeats only already-seen IDs stops the walk (dedupe)."""
        page1 = [{"Id": "1", "Name": "A", "Type": "Movie"},
                {"Id": "2", "Name": "B", "Type": "Movie"}]
        call_count = {"n": 0}

        def _responder(request):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return httpx.Response(200, json={"Items": page1, "TotalRecordCount": 999})
            # Second page repeats id "2" only -- no new IDs -> must stop.
            return httpx.Response(200, json={
                "Items": [{"Id": "2", "Name": "B", "Type": "Movie"}],
                "TotalRecordCount": 999,
            })

        respx.get(f"{BASE}/Items").mock(side_effect=_responder)
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            result = list(c.iter_items(parent_id="lib1", page_size=2))
        assert [it.id for it in result] == ["1", "2"]
        assert call_count["n"] == 2

    @respx.mock
    def test_page_size_is_clamped(self):
        respx.get(f"{BASE}/Items").mock(
            return_value=httpx.Response(200, json={"Items": [], "TotalRecordCount": 0})
        )
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            list(c.iter_items(parent_id="lib1", page_size=99999))
            list(c.iter_items(parent_id="lib1", page_size=0))
        # No crash, no assertion on the exact clamp value beyond "it ran".


# ---------------------------------------------------------------------------
# S9b2: base_path normalization + client prefixing + verify_ssl/timeout
# ---------------------------------------------------------------------------

class TestNormalizeBasePath:
    def test_none_and_empty(self):
        from finmeta.jellyfin_client import normalize_base_path
        assert normalize_base_path(None) == ""
        assert normalize_base_path("") == ""
        assert normalize_base_path("   ") == ""
        assert normalize_base_path("/") == ""

    def test_adds_leading_slash_strips_trailing(self):
        from finmeta.jellyfin_client import normalize_base_path
        assert normalize_base_path("jellyfin") == "/jellyfin"
        assert normalize_base_path("/jellyfin") == "/jellyfin"
        assert normalize_base_path("/jellyfin/") == "/jellyfin"
        assert normalize_base_path("a/b") == "/a/b"
        assert normalize_base_path("a/b/c//") == "/a/b/c"


class TestBasePathPrefixing:
    @respx.mock
    def test_system_info_is_prefixed(self):
        route = respx.get("http://testserver/jellyfin/System/Info/Public").mock(
            return_value=httpx.Response(200, json={
                "ServerName": "s", "Version": "13.0.0", "StartupWizardCompleted": True,
            }))
        with JellyfinClient(BASE, base_path="/jellyfin") as c:
            info = c.system_info()
        assert info.server_name == "s"
        assert route.called

    @respx.mock
    def test_no_base_path_is_unprefixed(self):
        route = respx.get(f"{BASE}/System/Info/Public").mock(
            return_value=httpx.Response(200, json={
                "ServerName": "s", "Version": "13.0.0", "StartupWizardCompleted": True,
            }))
        with JellyfinClient(BASE) as c:
            c.system_info()
        assert route.called

    @respx.mock
    def test_authenticate_prefixed(self):
        route = respx.post("http://testserver/jellyfin/Users/AuthenticateByName").mock(
            return_value=httpx.Response(200, json={
                "AccessToken": "tok", "User": {"Id": "uid", "Name": "u"}}))
        with BootstrapJellyfinClient(BASE, base_path="/jellyfin") as c:
            auth = c.authenticate("u", "p")
        assert auth.access_token == "tok"
        assert route.called


class TestClientConnectionOptions:
    def test_timeout_base_path_verify_forwarded_to_httpx(self):
        import finmeta.jellyfin_client.client as mod
        from unittest import mock
        with mock.patch.object(mod.httpx, "Client") as fake_client:
            fake_client.return_value = mock.MagicMock()
            c = JellyfinClient("http://testserver", timeout=12.5,
                               base_path="/jellyfin", verify_ssl=False)
        fake_client.assert_called_once()
        kw = fake_client.call_args.kwargs
        assert kw["base_url"] == "http://testserver"
        assert kw["timeout"] == 12.5
        assert kw["verify"] is False
        # base_path is normalized before being stored
        assert c.base_path == "/jellyfin"

    def test_default_timeout_and_verify(self):
        import finmeta.jellyfin_client.client as mod
        from unittest import mock
        with mock.patch.object(mod.httpx, "Client") as fake_client:
            fake_client.return_value = mock.MagicMock()
            c = JellyfinClient("http://testserver")
        kw = fake_client.call_args.kwargs
        assert kw["timeout"] == 30.0
        assert kw["verify"] is True
        assert c.base_path == ""


# --- S10a step 1: ImageTags is a dict ----------------------------------------
def test_item_image_tags_parses_as_dict():
    """Jellyfin's ImageTags is a dict {kind: tag}, and the scanner reads it by key.

    It used to be annotated Optional[str]; only the annotation was wrong (the
    executor already compared it as a dict), but SC1 of SPEC_S10 indexes it.
    """
    from finmeta.jellyfin_client.types import Item

    it = Item.from_dict({
        "Id": "1", "Name": "X", "Type": "Movie",
        "ImageTags": {"Primary": "aaa", "Logo": "bbb"},
        "BackdropImageTags": ["ccc"],
    })
    assert it.image_tags == {"Primary": "aaa", "Logo": "bbb"}
    assert it.image_tags.get("Primary") == "aaa"
    assert it.backdrop_image_tags == ["ccc"]


def test_item_image_tags_missing_is_empty_dict():
    """No ImageTags key (or null) -> {}, never None: 'no image yet'."""
    from finmeta.jellyfin_client.types import Item

    for payload in ({}, {"ImageTags": None}):
        it = Item.from_dict({"Id": "1", "Name": "X", "Type": "Movie", **payload})
        assert it.image_tags == {}
        assert it.backdrop_image_tags == []


# ---------------------------------------------------------------------------
# get_image_bytes (SPEC_S14_UI.md P3, decision D8 -- the modern UI's poster
# grid needs a cheap per-item image fetch with no TMDb matching)
# ---------------------------------------------------------------------------

class TestGetImageBytes:
    @respx.mock
    def test_returns_bytes_and_content_type(self):
        respx.get(f"{BASE}/Items/abc/Images/Primary/0").mock(
            return_value=httpx.Response(200, content=b"\xff\xd8fake-jpeg",
                                        headers={"Content-Type": "image/jpeg"})
        )
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            result = c.get_image_bytes("abc", "Primary")
        assert result == (b"\xff\xd8fake-jpeg", "image/jpeg")

    @respx.mock
    def test_follows_a_redirect_to_the_image(self):
        """Silo's Jellyfin port redirects image requests to /api/v2/artwork/..."""
        respx.get(f"{BASE}/Items/abc/Images/Primary/0").mock(
            return_value=httpx.Response(302, headers={"Location": "/api/v2/artwork/abc.webp"}))
        respx.get(f"{BASE}/api/v2/artwork/abc.webp").mock(
            return_value=httpx.Response(200, content=b"RIFFwebp", headers={"Content-Type": "image/webp"}))
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            assert c.get_image_bytes("abc", "Primary") == (b"RIFFwebp", "image/webp")

    @respx.mock
    def test_404_returns_none_not_an_error(self):
        """A missing image is normal library state, not a failure."""
        respx.get(f"{BASE}/Items/abc/Images/Logo/0").mock(
            return_value=httpx.Response(404)
        )
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            assert c.get_image_bytes("abc", "Logo") is None

    @respx.mock
    def test_server_error_raises(self):
        respx.get(f"{BASE}/Items/abc/Images/Primary/0").mock(
            return_value=httpx.Response(500, text="boom")
        )
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            with pytest.raises(JellyfinError):
                c.get_image_bytes("abc", "Primary")


class TestRefreshItem:
    @respx.mock
    def test_default_refresh_never_replaces_images(self):
        """A replace-all-images refresh makes Jellyfin delete Finmeta's poster.jpg
        on unlocked series (it saves a fresh folder.jpg instead), 2026-11-26."""
        route = respx.post(f"{BASE}/Items/abc/Refresh").mock(return_value=httpx.Response(204))
        with JellyfinClient(BASE, token="tok", user_id="uid") as c:
            c.refresh_item("abc")
        params = route.calls.last.request.url.params
        assert params["replaceAllImages"] == "false"
        assert params["replaceAllMetadata"] == "false"


# ---------------------------------------------------------------------------
# delete_collection: never a non-collection (that would delete media files)
# ---------------------------------------------------------------------------

@respx.mock
def test_delete_collection_deletes_a_boxset():
    respx.get(f"{BASE}/Items/c1").mock(return_value=httpx.Response(
        200, json={"Id": "c1", "Name": "Coll", "Type": "BoxSet"}))
    route = respx.delete(f"{BASE}/Items/c1").mock(return_value=httpx.Response(204))
    with JellyfinClient(BASE, token="t", user_id="u") as c:
        c.delete_collection("c1")
    assert route.called


@pytest.mark.parametrize("kind", ["Movie", "Series", "Episode", "Folder"])
@respx.mock
def test_delete_collection_refuses_non_collections(kind):
    respx.get(f"{BASE}/Items/m1").mock(return_value=httpx.Response(
        200, json={"Id": "m1", "Name": "Title", "Type": kind}))
    route = respx.delete(f"{BASE}/Items/m1").mock(return_value=httpx.Response(204))
    with JellyfinClient(BASE, token="t", user_id="u") as c:
        with pytest.raises(JellyfinError, match="not a collection"):
            c.delete_collection("m1")
    assert not route.called
