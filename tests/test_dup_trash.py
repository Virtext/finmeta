"""S15 D2/D3: duplicate trash -- every refusal, the moves, restore, Radarr
handover, purge. Made-up titles only. Nothing here talks to a real service."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from finmeta.engine import dup_trash
from finmeta.engine.dup_trash import DupRefused, execute, preview, purge, purge_expired, restore

MIN = 60 * 10**7  # ticks per minute


def _setup(tmp_path: Path, *, keep_runtime=110 * MIN, tmdb_keep="42", tracked=()):
    root = tmp_path / "media" / "movies"
    folder = root / "Example Film (2001)"
    folder.mkdir(parents=True)
    rm = folder / "Example Film 720p.mkv"
    keep = folder / "Example Film 2160p.mkv"
    rm.write_bytes(b"r" * 100)
    keep.write_bytes(b"k" * 300)
    (folder / "Example Film 720p.en.srt").write_text("sub")
    (folder / "Example Film 2160p.en.srt").write_text("keep sub")
    (folder / "poster.jpg").write_bytes(b"p")
    cmp = {
        "files": [
            {"item_id": "1", "item_name": "Example Film", "tmdb": "42", "path": str(rm),
             "exists": True, "size": 100, "runtime_ticks": 110 * MIN,
             "radarr_tracked": list(tracked)},
            {"item_id": "1", "item_name": "Example Film", "tmdb": tmdb_keep, "path": str(keep),
             "exists": True, "size": 300, "runtime_ticks": keep_runtime, "radarr_tracked": []},
        ],
        "radarr": {"42": [{"instance": "Radarr", "movie_id": 7, "path": "/movies/Example Film (2001)"}]},
    }
    return cmp, str(root), rm, keep


def _go(cmp, rm, root, cfg_dir, radarr=None, **kw):
    pv = preview(cmp, str(rm), [root], False)
    args = dict(token=pv["token"], confirm_name="yes")
    args.update(kw)
    return execute(cmp, str(rm), [root], False, config_dir=cfg_dir,
                   radarr_clients=radarr or {}, **args)


def test_preview_lists_exact_moves_and_passes(tmp_path):
    cmp, root, rm, _ = _setup(tmp_path)
    pv = preview(cmp, str(rm), [root], False)
    assert pv["can_execute"], [c for c in pv["checks"] if not c["ok"]]
    assert [Path(m["src"]).name for m in pv["moves"]] == ["Example Film 720p.mkv",
                                                          "Example Film 720p.en.srt"]
    assert all("/.finmeta-trash/<id>/movies/Example Film (2001)/" in m["dst"] for m in pv["moves"])
    assert rm.exists()  # preview writes nothing


def test_execute_moves_only_the_listed_files_and_restore_puts_them_back(tmp_path):
    cmp, root, rm, keep = _setup(tmp_path)
    cfg = tmp_path / "cfg"
    m = _go(cmp, rm, root, cfg)
    folder = rm.parent
    assert sorted(p.name for p in folder.iterdir()) == [
        "Example Film 2160p.en.srt", "Example Film 2160p.mkv", "poster.jpg"]
    assert all(Path(mv["dst"]).is_file() for mv in m["moves"])
    assert m["status"] == "trashed" and keep.read_bytes() == b"k" * 300
    saved = json.loads((cfg / "dup-trash" / f"{m['id']}.json").read_text())
    assert saved["status"] == "trashed"
    restore(cfg, m["id"], {})
    assert rm.read_bytes() == b"r" * 100 and (folder / "Example Film 720p.en.srt").is_file()
    assert not Path(m["trash_dir"]).exists()


def test_purge_unlinks_only_its_files(tmp_path):
    cmp, root, rm, keep = _setup(tmp_path)
    cfg = tmp_path / "cfg"
    m = _go(cmp, rm, root, cfg)
    stray = Path(m["trash_dir"]) / "not-ours.txt"
    stray.write_text("x")
    purge(cfg, m["id"])
    assert stray.is_file()  # never rmtree
    assert not any(Path(mv["dst"]).exists() for mv in m["moves"])
    assert keep.is_file()


def test_purge_refuses_a_tampered_manifest(tmp_path):
    cmp, root, rm, keep = _setup(tmp_path)
    cfg = tmp_path / "cfg"
    m = _go(cmp, rm, root, cfg)
    p = cfg / "dup-trash" / f"{m['id']}.json"
    data = json.loads(p.read_text())
    data["moves"][0]["dst"] = str(keep)
    p.write_text(json.dumps(data))
    with pytest.raises(DupRefused):
        purge(cfg, m["id"])
    assert keep.is_file()


def test_purge_expired_only_old_entries(tmp_path, monkeypatch):
    cmp, root, rm, _ = _setup(tmp_path)
    cfg = tmp_path / "cfg"
    m = _go(cmp, rm, root, cfg)
    assert purge_expired(cfg) == 0
    monkeypatch.setattr(time, "time", lambda: m["created"] + 8 * 86400)
    assert purge_expired(cfg) == 1
    assert not any(Path(mv["dst"]).exists() for mv in m["moves"])


@pytest.mark.parametrize("change, failed", [
    ("touch", "changed since the preview"), ("name", "confirm"), ("dry_run", "dry_run is off"),
    ("runtime", "Runtimes match"), ("tmdb", "same movie"), ("extra_video", "No other video"),
    ("outside", "inside a library"), ("symlink", "plain file"),
])
def test_refusals_move_nothing(tmp_path, change, failed):
    kw = {"keep_runtime": 90 * MIN} if change == "runtime" else {}
    if change == "tmdb":
        kw = {"tmdb_keep": "43"}
    cmp, root, rm, keep = _setup(tmp_path, **kw)
    pv = preview(cmp, str(rm), [root], False)
    token, roots, dry, name = pv["token"], [root], False, "yes"
    target = rm
    if change == "touch":
        os.utime(rm, ns=(1, 1))
    elif change == "name":
        name = rm.name  # the old confirmation (the file name) is no longer enough
    elif change == "dry_run":
        dry = True
    elif change == "extra_video":
        (rm.parent / "Example Film Part 2.mkv").write_bytes(b"s")
    elif change == "outside":
        roots = [str(tmp_path / "elsewhere")]
    elif change == "symlink":
        target = rm.parent / "link.mkv"
        target.symlink_to(rm)
        cmp["files"][0]["path"] = str(target)
    before = sorted(p.name for p in rm.parent.iterdir())
    with pytest.raises(DupRefused) as exc:
        execute(cmp, str(target), roots, dry, token, name, tmp_path / "cfg", {})
    assert failed.lower() in str(exc.value).lower()
    assert sorted(p.name for p in rm.parent.iterdir()) == before


def test_two_folders_refused_when_radarr_uses_neither(tmp_path):
    # Was "another folder is not supported" (step 2); step 3 supports two
    # folders, but only when Radarr's own folder is one of them.
    cmp, root, rm, keep = _setup(tmp_path)
    other = keep.parent.parent / "Example Film copy"
    other.mkdir()
    cmp["files"][1]["path"] = str(keep.rename(other / keep.name))
    cmp["radarr"]["42"][0]["path"] = "/movies/Some Other Folder"
    pv = preview(cmp, str(rm), [root], False)
    assert not pv["can_execute"]
    assert [c["name"] for c in pv["checks"] if not c["ok"]] == [
        "Radarr uses exactly one of the two folders"]


def _two_folders(tmp_path, *, radarr_folder="Example Film (2001)", same_name=True):
    """Radarr's folder holds the 720p copy; a second folder holds the 2160p one."""
    cmp, root, rm, keep = _setup(tmp_path)
    other = Path(root) / "Example Film (2001) 4K"
    other.mkdir()
    new_keep = other / (rm.name if same_name else keep.name)
    keep.rename(new_keep)
    (keep.parent / "Example Film 2160p.en.srt").rename(other / (new_keep.stem + ".en.srt"))
    (other / "poster.jpg").write_bytes(b"other poster")
    (other / "movie.nfo").write_text("<movie/>")
    cmp["files"][1]["path"] = str(new_keep)
    cmp["radarr"]["42"][0]["path"] = f"/movies/{radarr_folder}"
    return cmp, root, rm, new_keep, other


def test_keep_from_other_folder_moves_into_radarrs_folder(tmp_path):
    cmp, root, rm, keep, other = _two_folders(tmp_path)  # same file name in both folders
    cfg = tmp_path / "cfg"
    r = _Radarr(300)
    pv = preview(cmp, str(rm), [root], False)
    assert pv["mode"] == "move_into_radarr_folder" and pv["can_execute"]
    assert sorted(Path(x).name for x in pv["leftovers"]) == ["movie.nfo", "poster.jpg"]
    m = _go(cmp, rm, root, cfg, radarr={"Radarr": r})
    radarr_dir = rm.parent
    assert (radarr_dir / rm.name).read_bytes() == b"k" * 300  # the kept copy, now in Radarr's folder
    assert (radarr_dir / (rm.stem + ".en.srt")).read_text() == "keep sub"
    assert (radarr_dir / "poster.jpg").read_bytes() == b"p"  # Radarr folder's art untouched
    assert sorted(p.name for p in other.iterdir()) == ["movie.nfo", "poster.jpg"]  # not ticked
    assert m["radarr"][0]["handover"] == "rescan"
    restore(cfg, m["id"], {"Radarr": r})
    assert (radarr_dir / rm.name).read_bytes() == b"r" * 100
    assert (other / rm.name).read_bytes() == b"k" * 300


def test_leftovers_go_only_when_ticked_and_come_back(tmp_path):
    cmp, root, rm, keep, other = _two_folders(tmp_path)
    cfg = tmp_path / "cfg"
    r = _Radarr(300)
    pv = preview(cmp, str(rm), [root], False, include_leftovers=True)
    m = execute(cmp, str(rm), [root], False, pv["token"], "yes", cfg, {"Radarr": r},
                include_leftovers=True)
    assert not other.exists()  # emptied folder removed, files are in the trash
    assert sum(mv["leftover"] for mv in m["moves"]) == 2
    restore(cfg, m["id"], {"Radarr": r})
    assert sorted(p.name for p in other.iterdir()) == [
        "Example Film 720p.en.srt", "Example Film 720p.mkv", "movie.nfo", "poster.jpg"]


def test_ticking_leftovers_changes_the_token(tmp_path):
    cmp, root, rm, keep, other = _two_folders(tmp_path)
    pv = preview(cmp, str(rm), [root], False)
    with pytest.raises(DupRefused, match="changed since the preview"):
        execute(cmp, str(rm), [root], False, pv["token"], "yes", tmp_path / "cfg",
                {"Radarr": _Radarr(300)}, include_leftovers=True)
    assert rm.is_file() and keep.is_file()


def test_keep_in_radarrs_folder_leaves_radarr_alone(tmp_path):
    cmp, root, rm, keep, other = _two_folders(tmp_path)
    r = _Radarr(100)
    m = _go(cmp, keep, root, tmp_path / "cfg", radarr={"Radarr": r})  # remove the non-Radarr copy
    assert m["mode"] == "keep_in_radarr_folder" and m["relocations"] == []
    assert r.calls == [] and rm.is_file() and not keep.exists()


def test_name_clash_in_radarrs_folder_is_refused(tmp_path):
    cmp, root, rm, keep, other = _two_folders(tmp_path, same_name=False)
    (rm.parent / keep.name).write_bytes(b"something else")
    cmp_files = sorted(p.name for p in rm.parent.iterdir())
    pv = preview(cmp, str(rm), [root], False)
    assert not pv["can_execute"]
    failed = [c["name"] for c in pv["checks"] if not c["ok"]]
    assert "The kept copy's file names are free in Radarr's folder" in failed
    assert sorted(p.name for p in rm.parent.iterdir()) == cmp_files


def test_failed_handover_after_moving_in_puts_everything_back(tmp_path):
    cmp, root, rm, keep, other = _two_folders(tmp_path)
    r = _Radarr(300, rescan_ok=False, import_ok=False)
    with pytest.raises(DupRefused, match="put back"):
        _go(cmp, rm, root, tmp_path / "cfg", radarr={"Radarr": r})
    assert rm.read_bytes() == b"r" * 100 and keep.read_bytes() == b"k" * 300
    assert (other / (keep.stem + ".en.srt")).read_text() == "keep sub"


def test_leftover_video_is_refused(tmp_path):
    cmp, root, rm, keep, other = _two_folders(tmp_path)
    (other / "extras").mkdir()
    (other / "extras" / "Behind the scenes.mkv").write_bytes(b"x")
    pv = preview(cmp, str(rm), [root], False, include_leftovers=True)
    assert not pv["can_execute"]
    assert any(c["name"].startswith("Leftovers hold no video") and not c["ok"] for c in pv["checks"])


def test_restore_never_overwrites(tmp_path):
    cmp, root, rm, _ = _setup(tmp_path)
    cfg = tmp_path / "cfg"
    m = _go(cmp, rm, root, cfg)
    rm.write_bytes(b"new")
    with pytest.raises(DupRefused):
        restore(cfg, m["id"], {})
    assert rm.read_bytes() == b"new" and Path(m["moves"][0]["dst"]).is_file()


def test_invalid_ids_are_refused(tmp_path):
    with pytest.raises(DupRefused):
        dup_trash.load(tmp_path, "../../etc/passwd")


class _Radarr:
    """Fake Radarr: ``rescan_ok``/``import_ok`` decide what movieFile ends up as."""

    def __init__(self, keep_size, rescan_ok=True, import_ok=True):
        self.keep_size, self.rescan_ok, self.import_ok = keep_size, rescan_ok, import_ok
        self.file_size = 100  # tracks the removed file to start with
        self.calls = []

    def rescan_movie(self, movie_id):
        self.calls.append("rescan")
        if self.rescan_ok:
            self.file_size = self.keep_size
        return {"id": 1}

    def wait_command(self, cmd, **kw):
        return "completed"

    def movie(self, movie_id):
        return {"movieFile": {"size": self.file_size}}

    def manual_import_candidates(self, folder, movie_id):
        return [{"path": f"{folder}/Example Film 2160p.mkv", "quality": {}}]

    def manual_import(self, cand, movie_id):
        self.calls.append("import")
        if self.import_ok:
            self.file_size = self.keep_size
        return {"id": 2}


def test_radarr_takes_over_on_rescan(tmp_path):
    cmp, root, rm, _ = _setup(tmp_path, tracked=("Radarr",))
    r = _Radarr(300)
    m = _go(cmp, rm, root, tmp_path / "cfg", radarr={"Radarr": r})
    assert m["radarr"][0]["handover"] == "rescan" and r.calls == ["rescan"]
    assert not rm.exists()


def test_radarr_told_explicitly_when_rescan_is_not_enough(tmp_path):
    cmp, root, rm, _ = _setup(tmp_path, tracked=("Radarr",))
    r = _Radarr(300, rescan_ok=False)
    m = _go(cmp, rm, root, tmp_path / "cfg", radarr={"Radarr": r})
    assert m["radarr"][0]["handover"] == "manual import" and r.calls == ["rescan", "import"]


def test_failed_handover_puts_the_file_back(tmp_path):
    cmp, root, rm, _ = _setup(tmp_path, tracked=("Radarr",))
    cfg = tmp_path / "cfg"
    r = _Radarr(300, rescan_ok=False, import_ok=False)
    with pytest.raises(DupRefused, match="put back"):
        _go(cmp, rm, root, cfg, radarr={"Radarr": r})
    assert rm.read_bytes() == b"r" * 100
    [entry] = dup_trash.list_entries(cfg)
    assert entry["status"] == "restored"


def test_a_release_sample_is_not_a_second_video(tmp_path):
    # Live 2026-11-28: a release folder's small Sample.mkv made both directions
    # refuse ("2 in <folder>"). Radarr and Jellyfin ignore samples, so do we:
    # it is not counted, and it may go with the ticked leftovers.
    cmp, root, rm, keep, other = _two_folders(tmp_path)
    (other / "Sample.mkv").write_bytes(b"s" * 10)
    cfg = tmp_path / "cfg"
    r = _Radarr(300)
    pv = preview(cmp, str(rm), [root], False, include_leftovers=True)
    assert pv["can_execute"], [c for c in pv["checks"] if not c["ok"]]
    assert "Sample.mkv" in [Path(x).name for x in pv["leftovers"]]
    m = _go(cmp, rm, root, cfg, radarr={"Radarr": r}, token=pv["token"], include_leftovers=True)
    assert not other.exists()
    restore(cfg, m["id"], {"Radarr": r})
    assert (other / "Sample.mkv").read_bytes() == b"s" * 10


def test_a_big_file_named_sample_still_counts_as_a_video(tmp_path):
    cmp, root, rm, keep, other = _two_folders(tmp_path)
    with open(other / "Sample.mkv", "wb") as fh:  # sparse: no real 500 MB written
        fh.truncate(500 * 1024 * 1024)
    pv = preview(cmp, str(rm), [root], False)
    assert not pv["can_execute"]
    assert [c["name"] for c in pv["checks"] if not c["ok"]] == ["No other video files in either folder"]


def test_confirmation_is_yes_in_any_case_and_nothing_else():
    assert dup_trash.confirmed("yes") and dup_trash.confirmed(" YES ")
    assert not dup_trash.confirmed("") and not dup_trash.confirmed("y")
    assert not dup_trash.confirmed("Example Film 720p.mkv")


@pytest.mark.parametrize("status", ["moving", "failed"])
def test_interrupted_move_can_be_restored(tmp_path, status):
    # Audit 2026-12-05 #9: a crash between renames left the entry "moving"
    # (or "failed" after a broken rollback) and restore refused it forever.
    cmp, root, rm, _ = _setup(tmp_path)
    cfg = tmp_path / "cfg"
    m = _go(cmp, rm, root, cfg)
    m["status"] = status
    dup_trash._save(cfg, m)
    restore(cfg, m["id"], {})
    assert rm.is_file() and dup_trash.load(cfg, m["id"])["status"] == "restored"
