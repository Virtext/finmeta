"""Undo of the collections and playlists a run changed on the media server."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from finmeta.engine import managed_collections
from finmeta.engine.executor import apply_plan
from finmeta.engine.jobs import finish_run, get_job_log, get_run
from finmeta.engine.plan import ApiAction, WritePlan
from test_activity_api import _client, ctx_factory  # noqa: F401 -- fixture
from test_undo_api import _wait


class FakeServer:
    capabilities = frozenset({"collections", "playlists"})

    def __init__(self, colls):
        self.colls = {k: list(v) for k, v in colls.items()}   # name (= id) -> members

    def get_collections(self):
        return [SimpleNamespace(id=n, name=n, image_tags={"Primary": "t"}) for n in self.colls]

    def get_collection_by_name(self, name):
        return next((c for c in self.get_collections() if c.name == name), None)

    def get_items(self, *, parent_id, recursive):
        return [SimpleNamespace(id=i) for i in self.colls[parent_id]]

    def create_collection(self, name, ids):
        self.colls[name] = list(ids)
        return {"Id": name}

    def add_to_collection(self, cid, ids):
        self.colls[cid] += ids

    def remove_from_collection(self, cid, ids):
        self.colls[cid] = [i for i in self.colls[cid] if i not in ids]

    def delete_collection(self, cid):
        del self.colls[cid]

    def close(self):
        pass


START = {"Changed": ["a", "b"], "Gone": ["g"], "Same": ["s"]}


@pytest.fixture
def ran(ctx_factory, monkeypatch):  # noqa: F811
    ctx = ctx_factory(dry_run=False)
    jf = FakeServer(START)
    monkeypatch.setattr(ctx, "make_jellyfin", lambda *a, **k: jf)
    managed_collections.update(ctx.config_dir, add=list(START))
    sync = lambda name, ids: ApiAction(action="sync", kind="collection", name=name, add_ids=ids)  # noqa: E731
    rid = "run-1700000000-cccccc"
    apply_plan(WritePlan(items=[], api_actions=[
        sync("Changed", ["b", "c"]), sync("Gone", []), sync("Same", ["s"]), sync("New", ["n"]),
    ]), rid, ctx.config, jf, None, config_dir=ctx.config_dir, db_path=ctx.db_path)
    assert {k: sorted(v) for k, v in jf.colls.items()} == {
        "Changed": ["b", "c"], "Same": ["s"], "New": ["n"]}
    return ctx, jf, rid


def _undo(ctx, rid):
    with _client(ctx) as client:
        row = next(r for r in client.get("/api/activity").json()["runs"] if r["run_id"] == rid)
        assert row["undoable"] is True and row["files_written"] == 0
        r = client.post(f"/api/activity/{rid}/undo")
        assert r.status_code == 200, r.text
        return _wait(ctx, r.json()["job_id"])


def test_undo_puts_collections_back(ran):
    ctx, jf, rid = ran
    row = _undo(ctx, rid)
    assert row["status"] == "ok"
    assert {k: sorted(v) for k, v in jf.colls.items()} == START
    # A re-created collection is Finmeta's again, the removed one is forgotten.
    assert managed_collections.load(ctx.config_dir) == {"Changed", "Gone", "Same"}


def test_undo_leaves_collections_changed_since(ran):
    ctx, jf, rid = ran
    jf.colls["New"].append("added by hand")
    row = _undo(ctx, rid)
    assert jf.colls["New"] == ["n", "added by hand"]
    assert sorted(jf.colls["Changed"]) == ["a", "b"]
    warnings = [e["message"] for e in get_job_log(ctx.db_path, row["run_id"]) if e["level"] == "warn"]
    assert len(warnings) == 1 and "New" in warnings[0]


def test_undo_twice_changes_nothing_more(ran):
    ctx, jf, rid = ran
    _undo(ctx, rid)
    row = _undo(ctx, rid)
    assert {k: sorted(v) for k, v in jf.colls.items()} == START
    assert not [e for e in get_job_log(ctx.db_path, row["run_id"]) if e["level"] in ("warn", "error")]


def test_a_run_that_changed_nothing_on_the_server_has_no_undo(ctx_factory, monkeypatch):  # noqa: F811
    ctx = ctx_factory(dry_run=False)
    jf = FakeServer({"Same": ["s"]})
    managed_collections.update(ctx.config_dir, add=["Same"])
    rid = "run-1700000000-dddddd"
    apply_plan(WritePlan(items=[], api_actions=[
        ApiAction(action="sync", kind="collection", name="Same", add_ids=["s"])]),
        rid, ctx.config, jf, None, config_dir=ctx.config_dir, db_path=ctx.db_path)
    if get_run(ctx.db_path, rid)["status"] == "running":
        finish_run(ctx.db_path, rid, "ok")
    with _client(ctx) as client:
        assert client.get("/api/activity").json()["runs"][0]["undoable"] is False
