"""finmeta CLI (SPEC §10, §11).

Commands:
  plan   Compute a WritePlan, print summary, write plan JSON.
  apply  Apply the most recent (or given) plan to disk + Jellyfin.
  undo   Undo a previous run (restore backups, delete created files).
  runs   List recorded runs (from SQLite job log).
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger("finmeta.cli")


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(level=level, format="%(levelname)s %(name)s: %(message)s")


def _secrets(config_dir: Path):
    """The keys saved in Settings."""
    from finmeta.api.secrets import SecretsStore
    return SecretsStore(config_dir / "secrets.yml", secret_key=os.environ.get("FINMETA_SECRET_KEY"))


def _load_creds_env(cfg, config_dir: Path) -> Optional[str]:
    """The media server's API key: from the environment, else from Settings."""
    from finmeta.config.secretspec import resolve_secret, server_secret_name
    value = resolve_secret(cfg, _secrets(config_dir), server_secret_name(cfg.server.type))
    if not value:
        logger.error("no API key: save one in Settings or set the environment variable %s",
                     cfg.server.api_key_env)
        return None
    return value


def _make_jellyfin(cfg, token: str):
    """Create an authenticated media-server client (``server.type``)."""
    from finmeta.media_server import make_media_server
    jf = make_media_server(cfg.server, token)
    users = jf._request("GET", "/Users") or []
    user_id = users[0]["Id"] if users else None
    if user_id:
        jf.user_id = user_id
    return jf


def _make_tmdb(cfg, config_dir: Path):
    """Create a TmdbClient from config."""
    from finmeta.config.secretspec import resolve_secret
    from finmeta.sources.tmdb import TmdbClient
    key = resolve_secret(cfg, _secrets(config_dir), "tmdb_key") or ""
    return TmdbClient(api_key=key, cache_path=str(config_dir / "cache.db"))


def _make_sources(cfg, config_dir: Path):
    """Build the sources dict from config."""
    from finmeta.sources.factory import build_sources
    return build_sources(cfg, cache_path=str(config_dir / "cache.db"), secrets=_secrets(config_dir))


def _config_dir(config_path: str) -> Path:
    return Path(config_path).parent


def _id_fixes(config_path: str):
    """Matches corrected in the web interface."""
    from finmeta.api.overrides import OverrideStore
    return OverrideStore(_config_dir(config_path) / "overrides.db").id_fixes()


def cmd_plan(args: argparse.Namespace) -> int:
    """Execute the 'plan' subcommand."""
    from finmeta.config.loading import load_config, ConfigError
    from finmeta.engine.plan_builder import build_plan
    from finmeta.engine.diff import diff_to_text

    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1

    token = _load_creds_env(cfg, _config_dir(args.config))
    if token is None:
        return 1

    jf = _make_jellyfin(cfg, token)
    jf.id_fixes = _id_fixes(args.config)
    tmdb = _make_tmdb(cfg, _config_dir(args.config))
    sources = _make_sources(cfg, _config_dir(args.config))

    try:
        plan = build_plan(
            cfg, jf, tmdb, sources,
            library=args.library, item_id=args.item, config_dir=_config_dir(args.config),
        )
    except Exception as exc:
        print(f"plan error: {exc}", file=sys.stderr)
        return 1
    finally:
        jf.close()
        tmdb.close()

    text = diff_to_text(plan)
    print(text)

    config_dir = _config_dir(args.config)
    runs_dir = config_dir / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    ts = int(time.time())
    plan_path = runs_dir / f"plan-{ts}.json"
    plan_path.write_text(plan.to_json() + "\n")
    print(f"\nPlan written to: {plan_path}")

    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    """Execute the 'apply' subcommand."""
    from finmeta.config.loading import load_config, ConfigError
    from finmeta.engine.executor import DryRunRefused, apply_plan
    from finmeta.engine.plan import WritePlan
    from finmeta.engine.runs import write_lock

    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1

    token = _load_creds_env(cfg, _config_dir(args.config))
    if token is None:
        return 1

    # Load the plan
    if args.plan:
        plan_path = Path(args.plan)
    else:
        # Find the most recent plan
        config_dir = _config_dir(args.config)
        plans_dir = config_dir / "runs"
        plans = sorted(plans_dir.glob("plan-*.json"), reverse=True)
        if not plans:
            print("no plan found; run 'finmeta plan' first", file=sys.stderr)
            return 1
        plan_path = plans[0]

    plan = WritePlan.from_json(plan_path.read_text())
    run_id = f"run-{int(time.time())}"

    jf = _make_jellyfin(cfg, token)
    jf.id_fixes = _id_fixes(args.config)
    config_dir = _config_dir(args.config)
    tmdb = _make_tmdb(cfg, config_dir)
    db_path = config_dir / "jobs.db"

    try:
        with write_lock(config_dir):
            result = apply_plan(
                plan, run_id, cfg, jf, tmdb,
                config_dir=config_dir, db_path=db_path,
                plan_path=str(plan_path),
            )
    except DryRunRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    finally:
        jf.close()
        tmdb.close()

    print(f"run_id: {result.run_id}")
    print(f"files written:   {result.files_written}")
    print(f"files unchanged: {result.files_unchanged}")
    print(f"api calls:       {result.api_calls}")
    if result.errors:
        print(f"errors ({len(result.errors)}):", file=sys.stderr)
        for e in result.errors:
            print(f"  {e}", file=sys.stderr)
    return 0 if not result.errors else 1


def cmd_undo(args: argparse.Namespace) -> int:
    """Execute the 'undo' subcommand."""
    from finmeta.engine.runs import has_effects, undo, write_lock

    config_dir = Path(args.config).parent
    # undo() falls back to a best-effort reconstruction from backups when
    # there is no manifest (audit B2), so don't pre-check load_manifest; an
    # unknown run_id reports nothing-to-undo via unrecoverable_note below.
    with write_lock(config_dir):
        result = undo(args.run_id, config_dir=config_dir, force=args.force)
    if result.incomplete:
        print(f"warning: {result.unrecoverable_note}", file=sys.stderr)
        if not result.restored:
            return 1
    print(f"restored: {len(result.restored)}")
    for p in result.restored:
        print(f"  + {p}")
    print(f"deleted:  {len(result.deleted)}")
    for p in result.deleted:
        print(f"  - {p}")
    # Audit B3: paths whose current content matched neither
    # what this run wrote nor the backed-up original -- something else
    # changed them since, so they were left alone.
    if result.skipped:
        print("skipped (content changed since -- rerun with --force to override):",
              file=sys.stderr)
        for p in result.skipped:
            print(f"  ! {p}", file=sys.stderr)
    if result.missing:
        print("not restored (backup is gone):", file=sys.stderr)
        for p in result.missing:
            print(f"  ! {p}", file=sys.stderr)
    if result.failed:
        print("failed:", file=sys.stderr)
        for p in result.failed:
            print(f"  ! {p}", file=sys.stderr)
    if has_effects(args.run_id, config_dir=config_dir):
        print("note: collections and playlists this run changed are only put back by "
              "Undo on the Activity page", file=sys.stderr)
    return 1 if result.failed else 0


def cmd_runs(args: argparse.Namespace) -> int:
    """Execute the 'runs' subcommand."""
    from finmeta.engine.jobs import list_runs

    config_dir = Path(args.config).parent
    db_path = config_dir / "jobs.db"

    if not db_path.is_file():
        print("no runs recorded yet")
        return 0

    runs = list_runs(db_path)
    if not runs:
        print("no runs recorded yet")
        return 0

    for r in runs:
        status = r["status"]
        icon = {"ok": "✓", "partial": "⚠", "running": "…", "error": "✗"}.get(status, "?")
        print(f"{icon} {r['run_id']}  {status:8s}  "
              f"written={r['files_written']} unchanged={r['files_unchanged']} "
              f"api={r['api_calls']}  started={r['started_at']}")
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="finmeta", description="Finmeta — Jellyfin metadata manager")
    sub = parser.add_subparsers(dest="command")

    # plan
    p_plan = sub.add_parser("plan", help="Compute a WritePlan and print a summary")
    p_plan.add_argument("--config", required=True, help="Path to config.yml")
    p_plan.add_argument("--library", help="Library name (e.g. Movies)")
    p_plan.add_argument("--item", help="Jellyfin item ID")
    p_plan.add_argument("-v", "--verbose", action="store_true")

    # apply
    p_apply = sub.add_parser("apply", help="Apply the most recent plan")
    p_apply.add_argument("--config", required=True, help="Path to config.yml")
    p_apply.add_argument("--plan", help="Path to a specific plan JSON (default: most recent)")
    p_apply.add_argument("-v", "--verbose", action="store_true")

    # undo
    p_undo = sub.add_parser("undo", help="Undo a previous run")
    p_undo.add_argument("run_id", help="Run ID to undo")
    p_undo.add_argument("--config", required=True, help="Path to config.yml")
    p_undo.add_argument("-v", "--verbose", action="store_true")
    p_undo.add_argument(
        "--force", action="store_true",
        help="Revert even paths whose current content no longer matches what "
             "this run wrote or backed up (audit 2026-11-11 'B3'); without "
             "this, such paths are left alone and reported instead.")

    # runs
    p_runs = sub.add_parser("runs", help="List recorded runs")
    p_runs.add_argument("--config", required=True, help="Path to config.yml")
    p_runs.add_argument("-v", "--verbose", action="store_true")

    args = parser.parse_args(argv)
    _setup_logging(getattr(args, "verbose", False))

    if args.command == "plan":
        return cmd_plan(args)
    elif args.command == "apply":
        return cmd_apply(args)
    elif args.command == "undo":
        return cmd_undo(args)
    elif args.command == "runs":
        return cmd_runs(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
