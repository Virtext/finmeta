#!/usr/bin/env python3
"""E2E: Emby webhook -> Finmeta -> apply -> undo, against the test Emby (2.3.0 task 2).

Runs a throwaway Finmeta API (own config dir under .emby-test/webhook-e2e, auth off,
never the dev config or its secrets), registers a webhook in Emby's built-in Webhooks
notifier, sends Emby's test notification, adds a new movie folder to the fixture,
rescans Emby and waits until the webhook's delayed apply has written that movie's
NFO. Cleanup always runs: the Emby webhook entry is deleted, the apply undone, the
movie folder removed and Emby rescanned, so the fixture tree hash is unchanged.

Run inside Jupiter-finmeta:
  E2E_HOST=<test host> TMDB_KEY=... .venv/bin/python scripts/e2e_webhook.py
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

os.environ["E2E_SERVER"] = "emby"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import e2e  # noqa: E402 -- needs E2E_SERVER set first

import httpx  # noqa: E402

PORT = int(os.environ.get("WEBHOOK_E2E_PORT", "8765"))
WORK = e2e.ROOT / ".emby-test" / "webhook-e2e"
LOG = WORK / "finmeta.log"
NEW_MOVIE = e2e.LIB / "Movies" / "Sintel (2010) [tmdbid-45745]"
SOURCE = e2e.LIB / "Movies" / "Pulp Fiction (1994) [tmdbid-680]"


def _wait_log(pattern: str, timeout: float) -> re.Match:
    deadline = time.time() + timeout
    while time.time() < deadline:
        m = re.search(pattern, LOG.read_text() if LOG.exists() else "")
        if m:
            return m
        time.sleep(2)
    raise SystemExit(f"timeout waiting for log line /{pattern}/")


def main() -> int:
    creds = e2e._creds()
    emby = httpx.Client(base_url=creds["url"] + "/emby", timeout=30,
                        headers={"X-Emby-Token": creds["api_key"]})
    uid = next(u["Id"] for u in emby.get("/Users").json() if u["Name"] == creds["user"])
    WORK.mkdir(parents=True, exist_ok=True)
    e2e.CFG_PATH = WORK / "config.yml"
    e2e._write_config()
    snapshot = e2e._tree_hash(e2e.LIB)
    env = dict(os.environ, FINMETA_PORT=str(PORT), FINMETA_CONFIG=str(e2e.CFG_PATH),
               FINMETA_AUTH="off", EMBY_API_KEY=creds["api_key"])
    server = subprocess.Popen([e2e.PYTHON, "-m", "finmeta.api.server"], env=env, cwd=str(e2e.ROOT),
                              stdout=LOG.open("w"), stderr=subprocess.STDOUT)
    api = httpx.Client(base_url=f"http://127.0.0.1:{PORT}", timeout=30)
    entry_id = run_id = None
    steps = []
    try:
        for _ in range(30):
            try:
                if api.get("/api/health").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        token = api.post("/api/webhooks/jellyfin/regenerate").json()["url"].rsplit("/", 1)[1]
        url = f"http://{e2e.HOST}:{PORT}/api/webhooks/jellyfin/{token}"
        steps.append("1. Finmeta up, webhook URL generated  OK")

        entry = emby.get("/Notifications/Services/Defaults", params={
            "UserId": uid, "NotifierKey": "webhooknotifications"}).json()
        entry.update(FriendlyName="finmeta-e2e", UserId=uid, EventIds=["library.new"],
                     Options={"Url": url, "EnableMultipartFormData": "false"})
        emby.post("/Notifications/Services/Configured", json=entry).raise_for_status()
        entry_id = next(e["Id"] for e in emby.get("/Notifications/Services/Configured",
                                                  params={"UserId": uid}).json()
                        if e.get("FriendlyName") == "finmeta-e2e")
        steps.append("2. Emby webhook registered  OK")

        emby.post("/Notifications/Services/Test", json=entry).raise_for_status()
        _wait_log(r"webhook: test notification received", 30)
        steps.append("3. Emby test notification reached Finmeta  OK")

        NEW_MOVIE.mkdir()
        video = next(SOURCE.glob("*.mkv"))
        shutil.copy(video, NEW_MOVIE / "Sintel (2010).mkv")
        e2e._rescan(e2e._make_jf(creds))
        m = _wait_log(r"webhook: apply for item (\S+) scheduled", 120)
        steps.append(f"4. library.new -> apply scheduled for item {m.group(1)}  OK")

        m = _wait_log(r"webhook: delayed apply started for item \S+ \(run (\S+)\)", 180)
        run_id = m.group(1)
        deadline = time.time() + 300
        while time.time() < deadline and api.get("/api/health").json().get("active_run"):
            time.sleep(3)
        if not (NEW_MOVIE / "movie.nfo").exists():
            raise SystemExit(f"run {run_id} finished without writing movie.nfo")
        steps.append(f"5. delayed apply {run_id} wrote movie.nfo  OK")
    finally:
        if entry_id:
            emby.delete("/Notifications/Services/Configured", params={"Id": entry_id, "UserId": uid})
        server.terminate()
        server.wait(30)
        if run_id:
            e2e._run([e2e.PYTHON, "-m", "finmeta.cli.main", "undo", run_id,
                      "--config", str(e2e.CFG_PATH)], env=env, label="undo")
        if NEW_MOVIE.exists():
            shutil.rmtree(NEW_MOVIE)
            e2e._rescan(e2e._make_jf(creds))
        emby.close()
    same = e2e._tree_hash(e2e.LIB) == snapshot
    steps.append(f"6. cleanup: webhook deleted, run undone, tree hash {'unchanged  OK' if same else 'CHANGED  FAIL'}")
    print("\n".join(steps))
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
