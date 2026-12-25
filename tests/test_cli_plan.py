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
    monkeypatch.setattr(cli, "_load_creds_env", lambda cfg, d: "token")
    monkeypatch.setattr(cli, "_make_jellyfin", lambda cfg, t: fake_client)
    monkeypatch.setattr(cli, "_make_tmdb", lambda cfg, d: fake_client)
    monkeypatch.setattr(cli, "_make_sources", lambda cfg, d: {})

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


def test_the_cli_uses_the_keys_saved_in_settings_and_the_configs_own_folder(tmp_path, monkeypatch):
    from finmeta.api.secrets import SecretsStore
    from finmeta.config.models import Config
    # Names no real environment has: a developer's own key must never reach the test.
    cfg = Config(server={"url": "http://x", "api_key_env": "TEST_ONLY_SERVER_KEY"},
                 sources={"tmdb": {"api_key_env": "TEST_ONLY_TMDB_KEY"}})
    monkeypatch.delenv("FINMETA_SECRET_KEY", raising=False)
    assert cli._load_creds_env(cfg, tmp_path) is None
    store = SecretsStore(tmp_path / "secrets.yml")
    store.set("jellyfin_api_key", "saved-server-key")
    store.set("tmdb_key", "saved-tmdb-key")
    assert cli._load_creds_env(cfg, tmp_path) == "saved-server-key"
    assert cli._make_tmdb(cfg, tmp_path).api_key == "saved-tmdb-key"
    assert (tmp_path / "cache.db").is_file()
