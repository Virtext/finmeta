#!/usr/bin/env python3
"""End-to-end test: generate → bootstrap → plan → apply → assert → undo.

Runs the full Finmeta pipeline against the throwaway Jellyfin test server.
Prints a summary line per step. Exits non-zero on the first failure.

Human note (Open issues): regenerated MKVs are not byte-identical, so the
tree_hash is snapshotted right after step 1 and step 8 compares undo against
that snapshot; we never regenerate to compare.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

PYTHON = "/work/.venv/bin/python"
LIB = ROOT / "fixture" / "library"
ASSETS = ROOT / "fixture" / "assets"
# E2E_SERVER=emby runs the same pipeline against finmeta-emby (multi-server Phase 2).
SERVER = os.environ.get("E2E_SERVER", "jellyfin")
_DIR = {"emby": ".emby-test", "silo": ".silo-test"}.get(SERVER, ".jf-test")
# Silo: Jellyfin-compat port 8100 for reads, web port 8099 for /api/v2; it sees the fixture at /mnt/media.
# Test servers run on one LAN host; set E2E_HOST to it (the default is a placeholder).
HOST = os.environ.get("E2E_HOST", "192.168.1.10")
SILO_API = os.environ.get("SILO_API_URL", f"http://{HOST}:8099")
MEDIA_ROOT = "/mnt/media" if SERVER == "silo" else "/media"
CREDS = ROOT / _DIR / "creds.json"
CFG_PATH = ROOT / _DIR / "config.yml"

# Theme-song asset IDs (3 movies + 1 show) and poster asset IDs (1 movie).
THEME_IDS = (603, 27205, 238, 1396)
POSTER_IDS = (155,)

# The "Christopher Nolan" list collection members (tmdb_ids).
NOLAN_TMDB_IDS = (27205, 157336, 155)


def _run(cmd: list, *, env=None, label="") -> subprocess.CompletedProcess:
    """Run a command, printing its tail on failure."""
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    print(f"  $ {' '.join(cmd)}")
    r = subprocess.run(cmd, capture_output=True, text=True, env=full_env, cwd=str(ROOT))
    if r.returncode != 0:
        print(f"  STDERR: {r.stderr[-500:]}")
        print(f"  STDOUT: {r.stdout[-500:]}")
        raise SystemExit(f"step failed ({label}): returncode={r.returncode}")
    return r


def _tree_hash(root: Path) -> str:
    """Stable hash of a directory tree (same as fixture/generate.py)."""
    import hashlib
    h = hashlib.sha256()
    for p in sorted(q for q in root.rglob("*") if q.is_file()):
        data = p.read_bytes()
        h.update(str(p.relative_to(root)).encode())
        h.update(b"\x00")
        h.update(str(len(data)).encode())
        h.update(b"\x00")
        h.update(hashlib.sha256(data).digest())
        h.update(b"\x00")
    return h.hexdigest()


def _write_config() -> None:
    """Write the e2e test config (dry_run: false, test server, fixture paths)."""
    CFG_PATH.parent.mkdir(parents=True, exist_ok=True)
    default_url = {"emby": f"http://{HOST}:8098", "silo": f"http://{HOST}:8100"}.get(
        SERVER, f"http://{HOST}:8097")
    test_url = os.environ.get("JF_TEST_URL", default_url)
    cfg = f"""\
dry_run: false
server:
  type: {SERVER}
  url: {test_url}
{"  silo_api_url: " + SILO_API if SERVER == "silo" else ""}
  api_key_env: {SERVER.upper()}_API_KEY
path_mappings:
  - jellyfin: {MEDIA_ROOT}
    local: /work/fixture/library
language: en-US
artwork_language_fallback: [en, null]
sources:
  tmdb:   {{ enabled: true, api_key_env: TMDB_KEY }}
  fanart: {{ enabled: false, api_key_env: FANART_KEY }}
  local:  {{ enabled: true, path: /work/fixture/assets }}
  precedence: [local, fanart, tmdb]
libraries:
  Movies:
    type: movies
    enabled: true
    metadata:   {{ enabled: true }}
    artwork:    {{ poster: true, backdrop: true, logo: false, landscape: false }}
    theme_song: true
    overlays:   []
  Shows:
    type: tvshows
    enabled: true
    metadata:   {{ enabled: true }}
    artwork:    {{ poster: true, backdrop: true, logo: false, season_posters: false, episode_thumbs: false }}
    theme_song: true
    overlays:   []
collections:
  - name: "Christopher Nolan"
    type: list
    library: Movies
    tmdb_ids: [27205, 157336, 155]
playlists:
  - name: "Movie Night"
    user: finmeta
    library: Movies
    filter: {{ genres: [Action, Science Fiction], min_rating: 7.5 }}
    limit: 20
    sort: rating_desc
"""
    CFG_PATH.write_text(cfg)


def _creds() -> dict:
    c = json.loads(CREDS.read_text())
    if SERVER == "emby":  # .emby-test holds a user/password; log in for a token
        import httpx
        c["url"] = os.environ.get("JF_TEST_URL", f"http://{HOST}:8098")
        r = httpx.post(c["url"] + "/emby/Users/AuthenticateByName", json={
            "Username": c["user"], "Pw": c["password"]}, headers={"Authorization":
            'MediaBrowser Client="finmeta-e2e", Device="e2e", DeviceId="finmeta-e2e", Version="0"'})
        r.raise_for_status()
        c.update(api_key=r.json()["AccessToken"], username=c["user"])
    if SERVER == "silo":  # .silo-test holds an sa_ key that works on both Silo ports
        c.update(url=os.environ.get("JF_TEST_URL", f"http://{HOST}:8100"), username=c["user"])
    return c


def _make_jf(creds: dict):
    from types import SimpleNamespace
    from finmeta.media_server import make_media_server
    jf = make_media_server(SimpleNamespace(type=SERVER, url=creds["url"], timeout=30.0,
                                           base_path=None, verify_ssl=True, silo_api_url=SILO_API),
                           creds["api_key"])
    users = jf._request("GET", "/Users") or []
    uid = None
    for u in users:
        if u.get("Name") == creds.get("username", "finmeta"):
            uid = u.get("Id")
            break
    if uid:
        jf.user_id = uid
    return jf


def _silo_scan(jf, timeout: float = 300) -> None:
    """Silo: scan each library through /api/v2 and wait for the jobs."""
    import time
    try:
        libs = jf._v2_request("GET", "/libraries").get("items", [])
        jobs = [jf._v2_request("POST", "/scan", json={"library_id": str(lib["id"])}) or {} for lib in libs]
        deadline = time.time() + timeout
        for job in jobs:
            jid = job.get("job_id") or job.get("id")
            while jid and time.time() < deadline:
                state = (jf._v2_request("GET", f"/library-jobs/{jid}") or {}).get("status", "")
                if state in ("completed", "succeeded", "failed", "cancelled", "done"):
                    break
                time.sleep(2)
    finally:
        jf.close()


def _rescan(jf, timeout: float = 300) -> None:
    """Refresh the libraries and wait for the scan (Emby has no bootstrap reset)."""
    import time
    jf._request("POST", "/Library/Refresh")
    deadline = time.time() + timeout
    time.sleep(3)
    try:
        while time.time() < deadline:
            busy = [t for t in jf._request("GET", "/ScheduledTasks") or []
                    if t.get("Key") == "RefreshLibrary" and t.get("State") != "Idle"]
            if not busy:
                return
            time.sleep(2)
    finally:
        jf.close()
    raise SystemExit("emby library scan did not finish")


def main() -> int:
    creds = _creds()
    env = {
        f"{SERVER.upper()}_API_KEY": creds["api_key"],
        "TMDB_KEY": os.environ.get("TMDB_KEY", ""),
    }
    if not env["TMDB_KEY"]:
        print("FATAL: TMDB_KEY env var not set", file=sys.stderr)
        return 1

    _write_config()
    cfg = str(CFG_PATH)
    steps: list[str] = []

    # -- Step 1: generate --clean ------------------------------------------
    print("Step 1: generate --clean")
    _run([PYTHON, "fixture/generate.py", "--clean"], env=env, label="generate")
    # A stale NFO of Finmeta's own (an NFO of another tool is never touched) the apply must
    # overwrite with a backup and undo must restore byte for byte -- otherwise only the
    # create/delete path is exercised.
    from finmeta.engine.nfo import _OWN_PREFIXES
    original_nfo = next((LIB / "Movies").glob("*[[]tmdbid-603[]]")) / "movie.nfo"
    original_bytes = _OWN_PREFIXES[0] + b"603</uniqueid>\n  <title>Stale</title>\n</movie>\n"
    original_nfo.write_bytes(original_bytes)
    snapshot_hash = _tree_hash(LIB)
    steps.append(f"1. generate --clean + original movie.nfo  OK  tree_hash={snapshot_hash[:16]}…")
    print(f"  tree_hash={snapshot_hash[:16]}…")

    # -- Step 2: rescan the existing libraries (Jellyfin: --reset with E2E_RESET=1) --
    if SERVER == "silo":
        print("Step 2: silo library scan")
        _silo_scan(_make_jf(creds))
        steps.append("2. silo scan  OK")
    elif SERVER == "emby" or os.environ.get("E2E_RESET") != "1":
        # Jellyfin too unless E2E_RESET=1: resetting the test server needs the operator's yes.
        print(f"Step 2: {SERVER} library rescan")
        _rescan(_make_jf(creds))
        steps.append(f"2. {SERVER} rescan  OK")
    else:
        print("Step 2: jf_bootstrap --reset")
        _run([PYTHON, "scripts/jf_bootstrap.py", "--reset"], env=env, label="bootstrap")
        steps.append("2. jf_bootstrap --reset  OK")
    print("  OK")

    # -- Step 3: plan -------------------------------------------------------
    print("Step 3: plan")
    r = _run(
        [PYTHON, "-m", "finmeta.cli.main", "plan", "--config", cfg],
        env=env, label="plan",
    )
    plan_line = [l for l in r.stdout.strip().split("\n") if l.startswith("Files:")]
    plan_summary = plan_line[0] if plan_line else "(no summary)"
    steps.append(f"3. plan  OK  {plan_summary}")
    print(f"  {plan_summary}")

    # -- Step 4: apply ------------------------------------------------------
    print("Step 4: apply")
    r = _run(
        [PYTHON, "-m", "finmeta.cli.main", "apply", "--config", cfg],
        env=env, label="apply",
    )
    run_id = ""
    for line in r.stdout.strip().split("\n"):
        if line.startswith("run_id:"):
            run_id = line.split(":", 1)[1].strip()
    written = 0
    for line in r.stdout.strip().split("\n"):
        if line.startswith("files written:"):
            written = int(line.split(":")[1].strip())
    steps.append(f"4. apply  OK  run_id={run_id}  written={written}")
    print(f"  run_id={run_id}  written={written}")

    # -- Step 5: assert on disk --------------------------------------------
    print("Step 5: assert on disk")
    errors = []
    # NFO files for all movies and shows
    for folder in sorted((LIB / "Movies").iterdir()):
        if folder.is_dir() and (folder / "movie.nfo").exists():
            pass
        elif folder.is_dir():
            errors.append(f"missing movie.nfo in {folder.name}")
    for folder in sorted((LIB / "Shows").iterdir()):
        if folder.is_dir() and (folder / "tvshow.nfo").exists():
            pass
        elif folder.is_dir():
            errors.append(f"missing tvshow.nfo in {folder.name}")
    # Theme songs for asset items
    for tmdb_id in (603, 27205, 238):  # movies
        matches = list((LIB / "Movies").glob(f"*[[]tmdbid-{tmdb_id}[]]"))
        if matches:
            if not (matches[0] / "theme.mp3").exists():
                errors.append(f"missing theme.mp3 for movie tmdb-{tmdb_id}")
    for tmdb_id in (1396,):  # shows
        matches = list((LIB / "Shows").glob(f"*[[]tmdbid-{tmdb_id}[]]"))
        if matches:
            if not (matches[0] / "theme.mp3").exists():
                errors.append(f"missing theme.mp3 for show tmdb-{tmdb_id}")
    # Poster for asset item
    for tmdb_id in (155,):
        matches = list((LIB / "Movies").glob(f"*[[]tmdbid-{tmdb_id}[]]"))
        if matches:
            if not (matches[0] / "poster.jpg").exists():
                errors.append(f"missing poster.jpg for movie tmdb-{tmdb_id}")

    if original_nfo.read_bytes() == original_bytes:
        errors.append("apply left the original movie.nfo of tmdb-603 untouched")
    if errors:
        for e in errors:
            print(f"  FAIL: {e}")
        steps.append(f"5. assert disk  FAIL ({len(errors)} errors)")
        return 1
    steps.append("5. assert disk  OK  (NFO + theme.mp3 + poster present)")
    print("  OK")

    # -- Step 6: assert in Jellyfin ----------------------------------------
    print("Step 6: assert in Jellyfin")
    jf = _make_jf(creds)
    jf_errors = []
    try:
        # Get all movie items
        movies_lib = jf.get_library("Movies")
        movies = jf.get_items(parent_id=movies_lib.item_id)
        movies_by_tmdb = {m.provider_ids.get("Tmdb"): m for m in movies if m.provider_ids.get("Tmdb")}

        # ImageTags: check at least one movie has a poster image tag
        tagged = [m for m in movies if m.image_tags is not None]
        if not tagged:
            jf_errors.append("no movies have ImageTags set")
        else:
            print(f"  ImageTags: {len(tagged)}/{len(movies)} movies tagged")

        # Theme songs for asset items
        for tmdb_id in (603, 27205, 238):
            m = movies_by_tmdb.get(str(tmdb_id))
            if m:
                songs = jf.get_theme_songs(m.id)
                if not songs:
                    jf_errors.append(f"no theme songs for movie tmdb-{tmdb_id}")
                else:
                    print(f"  ThemeSongs: tmdb-{tmdb_id} → {len(songs)} song(s)")

        # Collection/playlist only where the server has them (the plan drops them on Silo).
        from finmeta.engine.plan_builder import _ACTION_CAPABILITY
        has = {k: c in jf.capabilities for k, c in _ACTION_CAPABILITY.items()}
        coll = jf.get_collection_by_name("Christopher Nolan") if has["collection"] else False
        if coll is False:
            print("  Collection: not supported by this server, skipped")
        elif coll is None:
            jf_errors.append("collection 'Christopher Nolan' not found")
        else:
            members = jf.get_items(parent_id=coll.id)
            if len(members) < 1:
                jf_errors.append(f"collection 'Christopher Nolan' has {len(members)} members (expected ≥1)")
            else:
                print(f"  Collection 'Christopher Nolan': {len(members)} member(s)")

        # Playlist: "Movie Night" exists
        pl = jf.get_playlist_by_name("Movie Night") if has["playlist"] else False
        if pl is False:
            print("  Playlist: not supported by this server, skipped")
        elif pl is None:
            jf_errors.append("playlist 'Movie Night' not found")
        else:
            print(f"  Playlist 'Movie Night': present")

        # NFO title/overview: check a movie's Overview is non-empty
        m_matrix = movies_by_tmdb.get("603")
        if m_matrix:
            raw = jf._get_item_dto(m_matrix.id)
            overview = raw.get("Overview", "")
            if not overview:
                jf_errors.append("The Matrix Overview is empty (NFO not picked up)")
            else:
                print(f"  NFO Overview: The Matrix → {overview[:50]}…")
    finally:
        jf.close()

    if jf_errors:
        for e in jf_errors:
            print(f"  FAIL: {e}")
        steps.append(f"6. assert Jellyfin  FAIL ({len(jf_errors)} errors)")
        return 1
    steps.append(f"6. assert {SERVER}  OK  (tags, songs, collection, playlist, NFO)")
    print("  OK")

    # -- Step 7: plan + apply again → zero changes -------------------------
    # "apply" consumes the most recent plan JSON, and the executor only
    # skips files whose plan status is "unchanged" (it does not re-diff).
    # So refresh the plan first: it diffs against the now fully populated
    # library, marks everything unchanged, and the second apply writes
    # nothing -- the idempotency check.
    print("Step 7: plan + apply again (expect zero changes)")
    _run([PYTHON, "-m", "finmeta.cli.main", "plan", "--config", cfg],
         env=env, label="plan-2")
    r = _run(
        [PYTHON, "-m", "finmeta.cli.main", "apply", "--config", cfg],
        env=env, label="apply-2",
    )
    unchanged = 0
    written2 = 0
    for line in r.stdout.strip().split("\n"):
        if line.startswith("files unchanged:"):
            unchanged = int(line.split(":")[1].strip())
        if line.startswith("files written:"):
            written2 = int(line.split(":")[1].strip())
    if written2 != 0:
        steps.append(f"7. plan+apply again  FAIL  written={written2} (expected 0)")
        return 1
    steps.append(f"7. plan+apply again  OK  written=0  unchanged={unchanged}")
    print(f"  OK  written=0  unchanged={unchanged}")

    # -- Step 8: undo → tree hash == snapshot --------------------------------
    print(f"Step 8: undo {run_id}")
    r = _run(
        [PYTHON, "-m", "finmeta.cli.main", "undo", run_id, "--config", cfg],
        env=env, label="undo",
    )
    # Undo deleted the files the server had already picked up: rescan, or it keeps serving
    # image records that point at missing files (404 posters in the UI).
    (_silo_scan if SERVER == "silo" else _rescan)(_make_jf(creds))
    restored = deleted = 0
    for line in r.stdout.strip().split("\n"):
        if line.startswith("restored:"):
            restored = int(line.split(":")[1].strip())
        if line.startswith("deleted:"):
            deleted = int(line.split(":")[1].strip())
    after_hash = _tree_hash(LIB)
    if original_nfo.read_bytes() != original_bytes or str(original_nfo) not in r.stdout:
        steps.append("8. undo  FAIL  the original movie.nfo of tmdb-603 was not restored")
        print("  FAIL: original movie.nfo not restored")
        return 1
    if after_hash != snapshot_hash:
        steps.append(
            f"8. undo  FAIL  tree_hash={after_hash[:16]}… != snapshot={snapshot_hash[:16]}…"
        )
        print(f"  FAIL: tree_hash={after_hash[:16]}… != snapshot={snapshot_hash[:16]}…")
        return 1
    steps.append(
        f"8. undo  OK  restored={restored}  deleted={deleted}  tree_hash={after_hash[:16]}… == snapshot"
    )
    print(f"  OK  restored={restored}  deleted={deleted}  tree_hash matches snapshot")

    # -- Summary -------------------------------------------------------------
    print("\n=== E2E SUMMARY ===")
    for s in steps:
        print(s)
    print("ALL STEPS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
