"""A title that is gone from the server, or a server that is down, is explained
to the user; it is never an "Internal Server Error"."""
from __future__ import annotations

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from finmeta.api import create_app
from test_activity_api import _client, ctx_factory  # noqa: F401 -- fixture

ITEM_ROUTES = [
    ("GET", "/api/items/gone/candidates", None),
    ("GET", "/api/items/gone/seasons", None),
    ("GET", "/api/items/gone/seasons/1/candidates", None),
    ("GET", "/api/items/gone/plan", None),
    ("GET", "/api/items/gone/match", None),
    ("PUT", "/api/items/gone/match", {"tmdb_id": 1}),
    ("GET", "/api/items/gone/field-locks", None),
    ("PUT", "/api/items/gone/candidates", {"kind": "poster", "ref": None}),
]


def _server(ctx, monkeypatch, **reply):
    monkeypatch.setenv("TMDB_KEY", "fake-key")  # none on a build server
    monkeypatch.setattr(ctx._cfg.server, "url", "http://jf")
    respx.get("http://jf/Users").mock(return_value=httpx.Response(200, json=[{"Id": "u", "Name": "u"}]))
    respx.route(host="jf").mock(**reply)


@respx.mock
@pytest.mark.parametrize("method,url,body", ITEM_ROUTES)
def test_a_title_that_is_gone_is_404(ctx_factory, monkeypatch, method, url, body):  # noqa: F811
    ctx = ctx_factory()
    _server(ctx, monkeypatch, return_value=httpx.Response(404, json={}))
    with _client(ctx) as client:
        r = client.request(method, url, json=body)
    assert r.status_code == 404, r.text
    assert "no longer on the media server" in r.json()["detail"]


@respx.mock
@pytest.mark.parametrize("method,url,body", ITEM_ROUTES)
def test_a_server_that_is_down_is_502(ctx_factory, monkeypatch, method, url, body):  # noqa: F811
    ctx = ctx_factory()
    _server(ctx, monkeypatch, side_effect=httpx.ConnectError("refused"))
    with _client(ctx) as client:
        r = client.request(method, url, json=body)
    assert r.status_code == 502, r.text


@respx.mock
def test_an_id_that_cannot_be_an_id_is_404(ctx_factory, monkeypatch):  # noqa: F811
    ctx = ctx_factory()
    _server(ctx, monkeypatch, return_value=httpx.Response(200, json={}))
    with _client(ctx) as client:
        assert client.get("/api/items/%00/candidates").status_code == 404


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/activity?offset=100000000000000000000"),
    ("GET", "/api/activity?limit=100000000000000000000"),
    ("GET", "/api/activity?offset=-1"),
    ("POST", "/api/duplicates/trash/%00/restore"),
])
def test_odd_numbers_and_ids_are_refused_not_a_crash(ctx_factory, method, path):  # noqa: F811
    with TestClient(create_app(ctx_factory()), raise_server_exceptions=False) as c:
        assert c.request(method, path, json={} if method == "POST" else None).status_code < 500
