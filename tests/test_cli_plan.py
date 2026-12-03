"""CLI `finmeta plan` must read overrides.db (locks, overrides, skips) like the API does."""
from __future__ import annotations

import argparse
from types import SimpleNamespace

import finmeta.config.loading as loading
import finmeta.engine.plan_builder as plan_builder
import importlib

cli = importlib.import_module("finmeta.cli.main")


def test_cli_plan_passes_config_dir(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.yml"
    seen = {}
    fake_client = SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(loading, "load_config", lambda p: object())
    monkeypatch.setattr(cli, "_load_creds_env", lambda cfg: "token")
    monkeypatch.setattr(cli, "_make_jellyfin", lambda cfg, t: fake_client)
    monkeypatch.setattr(cli, "_make_tmdb", lambda cfg: fake_client)
    monkeypatch.setattr(cli, "_make_sources", lambda cfg: {})

    class _Plan:
        def to_json(self):
            return "{}"

    def fake_build_plan(*a, **kw):
        seen.update(kw)
        return _Plan()

    monkeypatch.setattr(plan_builder, "build_plan", fake_build_plan)
    monkeypatch.setattr("finmeta.engine.diff.diff_to_text", lambda p: "")
    rc = cli.cmd_plan(argparse.Namespace(config=str(cfg_path), library=None, item=None))
    assert rc == 0
    assert seen["config_dir"] == tmp_path
