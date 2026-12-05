"""Tests for run backup / manifest / undo (SPEC \u00a710, override O5).

Verifies the backup\u2192write\u2192undo roundtrip restores identical bytes on a temp
dir, that creates are deleted on undo, and that undo is idempotent.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from finmeta.engine.runs import (
    Manifest, RunFile, backup, find_original_backup, load_manifest, record, undo,
)


@pytest.fixture
def cfg_dir(tmp_path: Path) -> Path:
    """A throwaway config dir; media lives alongside it under tmp_path."""
    return tmp_path / "config"


@pytest.fixture
def media(tmp_path: Path) -> Path:
    d = tmp_path / "library" / "Movies" / "The Matrix"
    d.mkdir(parents=True)
    return d


class TestBackup:
    def test_backup_existing(self, cfg_dir: Path, media: Path):
        p = media / "poster.jpg"
        original = b"ORIGINAL BYTES"
        p.write_bytes(original)
        rel = backup("run1", p, config_dir=cfg_dir)
        assert rel == "library/Movies/The Matrix/poster.jpg"
        bk = cfg_dir / "backups" / "run1" / rel
        assert bk.is_file()
        assert bk.read_bytes() == original

    def test_backup_missing_returns_none(self, cfg_dir: Path, media: Path):
        p = media / "does_not_exist.jpg"
        assert backup("run1", p, config_dir=cfg_dir) is None

    def test_find_original_backup_returns_the_oldest_not_the_newest(self, cfg_dir: Path, media: Path):
        """S9d4c: the OLDEST backup is the true pre-Finmeta original -- run2's
        backup is of run1's own (already-overlaid, for a poster) OUTPUT, not
        the original, so it must never win. Regression test for a real O7
        violation (new badges stacking on old ones every second-or-later
        apply) caused by this function previously returning the newest."""
        p = media / "poster.jpg"
        p.write_bytes(b"v1")  # the true original
        backup("run1", p, config_dir=cfg_dir)
        p.write_bytes(b"v2")  # Finmeta's own output from run1
        backup("run2", p, config_dir=cfg_dir)
        found = find_original_backup(p, config_dir=cfg_dir)
        assert found is not None
        assert found.read_bytes() == b"v1"

    def test_find_original_backup_none(self, cfg_dir: Path, media: Path):
        assert find_original_backup(media / "x.jpg", config_dir=cfg_dir) is None


class TestRecord:
    def test_record_and_load_roundtrip(self, cfg_dir: Path):
        m = Manifest(
            run_id="r1",
            files=[RunFile(path="/a/b.jpg", status="overwrite", backup_relpath="a/b.jpg")],
            api_actions=[{"action": "sync", "kind": "collection", "name": "X"}],
        )
        record(m, config_dir=cfg_dir)
        loaded = load_manifest("r1", config_dir=cfg_dir)
        assert loaded == m

    def test_load_missing_raises(self, cfg_dir: Path):
        with pytest.raises(FileNotFoundError):
            load_manifest("nope", config_dir=cfg_dir)


class TestUndoRoundtrip:
    def test_overwrite_restored_identical(self, cfg_dir: Path, media: Path):
        poster = media / "poster.jpg"
        original = b"\\x00\\x01 original poster bytes"
        poster.write_bytes(original)

        rel = backup("r1", poster, config_dir=cfg_dir)
        m = Manifest(run_id="r1", files=[
            RunFile(path=str(poster), status="overwrite", backup_relpath=rel),
        ])
        record(m, config_dir=cfg_dir)

        # Simulate apply: overwrite the poster.
        poster.write_bytes(b"OVERLAID poster bytes")

        res = undo("r1", config_dir=cfg_dir)
        assert res.restored == [str(poster)]
        assert res.deleted == []
        assert poster.read_bytes() == original

    def test_create_deleted(self, cfg_dir: Path, media: Path):
        nfo = media / "movie.nfo"
        m = Manifest(run_id="r1", files=[
            RunFile(path=str(nfo), status="create"),
        ])
        record(m, config_dir=cfg_dir)
        nfo.write_bytes(b"<movie/>")

        res = undo("r1", config_dir=cfg_dir)
        assert res.deleted == [str(nfo)]
        assert not nfo.exists()

    def test_full_roundtrip_mixed(self, cfg_dir: Path, media: Path):
        """backup \u2192 write (overwrite + create) \u2192 undo restores exactly."""
        poster = media / "poster.jpg"
        nfo = media / "movie.nfo"
        original = b"original poster"
        poster.write_bytes(original)

        rel = backup("r2", poster, config_dir=cfg_dir)
        m = Manifest(run_id="r2", files=[
            RunFile(path=str(poster), status="overwrite", backup_relpath=rel),
            RunFile(path=str(nfo), status="create"),
        ])
        record(m, config_dir=cfg_dir)

        # Apply writes.
        poster.write_bytes(b"overlaid")
        nfo.write_bytes(b"<movie/>")

        res = undo("r2", config_dir=cfg_dir)
        assert poster.read_bytes() == original
        assert not nfo.exists()
        assert sorted(res.restored) == [str(poster)]
        assert res.deleted == [str(nfo)]

    def test_undo_idempotent(self, cfg_dir: Path, media: Path):
        poster = media / "poster.jpg"
        original = b"orig"
        poster.write_bytes(original)
        rel = backup("r3", poster, config_dir=cfg_dir)
        record(Manifest(run_id="r3", files=[
            RunFile(path=str(poster), status="overwrite", backup_relpath=rel),
        ]), config_dir=cfg_dir)
        poster.write_bytes(b"changed")

        undo("r3", config_dir=cfg_dir)
        res2 = undo("r3", config_dir=cfg_dir)
        assert poster.read_bytes() == original
        # Second undo restores the same (persistent) backup but deletes nothing.
        assert res2.restored == [str(poster)]
        assert res2.deleted == []


class TestUndoContentCheck:
    """Audit 2026-11-11 'B3': undo must not clobber a path whose current
    content matches neither what this run wrote nor the backed-up
    original -- something else changed it since."""

    def test_overwrite_skipped_when_something_else_changed_it_since(
        self, cfg_dir: Path, media: Path,
    ):
        poster = media / "poster.jpg"
        original = b"ORIGINAL"
        poster.write_bytes(original)
        rel = backup("r1", poster, config_dir=cfg_dir)
        this_run_wrote = b"THIS-RUN-OUTPUT"
        record(Manifest(run_id="r1", files=[
            RunFile(path=str(poster), status="overwrite", backup_relpath=rel,
                   content_sha256=hashlib.sha256(this_run_wrote).hexdigest()),
        ]), config_dir=cfg_dir)
        poster.write_bytes(this_run_wrote)  # simulate the apply itself

        # Something ELSE (a later run, Jellyfin, Radarr, the operator)
        # replaces the file -- neither this run's own output nor the
        # backed-up original.
        poster.write_bytes(b"SOMETHING-ELSE-WROTE-THIS")

        res = undo("r1", config_dir=cfg_dir)
        assert res.restored == []
        assert res.skipped == [str(poster)]
        assert poster.read_bytes() == b"SOMETHING-ELSE-WROTE-THIS"  # untouched

    def test_create_skipped_when_something_else_changed_it_since(
        self, cfg_dir: Path, media: Path,
    ):
        nfo = media / "movie.nfo"
        this_run_wrote = b"<movie/>"
        record(Manifest(run_id="r1", files=[
            RunFile(path=str(nfo), status="create",
                   content_sha256=hashlib.sha256(this_run_wrote).hexdigest()),
        ]), config_dir=cfg_dir)
        nfo.write_bytes(this_run_wrote)  # simulate the apply itself

        nfo.write_bytes(b"<movie>SOMETHING ELSE WROTE THIS</movie>")

        res = undo("r1", config_dir=cfg_dir)
        assert res.deleted == []
        assert res.skipped == [str(nfo)]
        assert nfo.is_file()  # untouched, not deleted

    def test_idempotent_second_undo_still_restores_with_content_check_on(
        self, cfg_dir: Path, media: Path,
    ):
        """The content check must not mistake a SUCCESSFUL prior undo (the
        file now holds the backed-up ORIGINAL, not this run's own output)
        for "something else changed it" -- that would break the documented
        idempotency guarantee."""
        poster = media / "poster.jpg"
        original = b"ORIGINAL"
        poster.write_bytes(original)
        rel = backup("r1", poster, config_dir=cfg_dir)
        this_run_wrote = b"THIS-RUN-OUTPUT"
        record(Manifest(run_id="r1", files=[
            RunFile(path=str(poster), status="overwrite", backup_relpath=rel,
                   content_sha256=hashlib.sha256(this_run_wrote).hexdigest()),
        ]), config_dir=cfg_dir)
        poster.write_bytes(this_run_wrote)

        res1 = undo("r1", config_dir=cfg_dir)
        res2 = undo("r1", config_dir=cfg_dir)
        assert res1.restored == [str(poster)]
        assert res2.restored == [str(poster)]  # still proceeds, not skipped
        assert res2.skipped == []
        assert poster.read_bytes() == original

    def test_force_overrides_the_content_check(self, cfg_dir: Path, media: Path):
        poster = media / "poster.jpg"
        original = b"ORIGINAL"
        poster.write_bytes(original)
        rel = backup("r1", poster, config_dir=cfg_dir)
        this_run_wrote = b"THIS-RUN-OUTPUT"
        record(Manifest(run_id="r1", files=[
            RunFile(path=str(poster), status="overwrite", backup_relpath=rel,
                   content_sha256=hashlib.sha256(this_run_wrote).hexdigest()),
        ]), config_dir=cfg_dir)
        poster.write_bytes(this_run_wrote)
        poster.write_bytes(b"SOMETHING-ELSE-WROTE-THIS")

        res = undo("r1", config_dir=cfg_dir, force=True)
        assert res.restored == [str(poster)]
        assert res.skipped == []
        assert poster.read_bytes() == original

    def test_no_recorded_hash_falls_back_to_old_unconditional_behaviour(
        self, cfg_dir: Path, media: Path,
    ):
        """A manifest written before this field existed (content_sha256 is
        None) must undo exactly as it always did -- no new refusal for old
        data with nothing to check against."""
        poster = media / "poster.jpg"
        original = b"ORIGINAL"
        poster.write_bytes(original)
        rel = backup("r1", poster, config_dir=cfg_dir)
        record(Manifest(run_id="r1", files=[
            RunFile(path=str(poster), status="overwrite", backup_relpath=rel),
        ]), config_dir=cfg_dir)
        poster.write_bytes(b"ANYTHING AT ALL")

        res = undo("r1", config_dir=cfg_dir)
        assert res.restored == [str(poster)]
        assert res.skipped == []
        assert poster.read_bytes() == original


def test_backup_and_atomic_write_are_fsynced(cfg_dir, media, monkeypatch):
    """Audit 2026-12-04: the backup is the only copy of the original once the
    target is replaced, so both must be on disk, not just in the page cache."""
    from finmeta.api import atomic
    from finmeta.engine.executor import _atomic_write
    synced = []
    real = atomic.os.fsync
    monkeypatch.setattr(atomic.os, "fsync", lambda fd: (synced.append(fd), real(fd)))
    target = media / "poster.jpg"
    target.write_bytes(b"original")
    rel = backup("run-1-aaaaaa", target, config_dir=cfg_dir)
    assert rel and len(synced) == 2               # the copy and its directory
    _atomic_write(target, b"new")
    assert len(synced) == 3
    assert target.read_bytes() == b"new"


def test_record_leaves_no_temp_file(cfg_dir):
    mp = record(Manifest(run_id="run-1-aaaaaa"), config_dir=cfg_dir)
    assert load_manifest("run-1-aaaaaa", config_dir=cfg_dir).run_id == "run-1-aaaaaa"
    assert [p.name for p in mp.parent.iterdir()] == ["manifest.json"]


def test_backup_stays_inside_run_dir_when_media_is_outside_config_parent(tmp_path):
    # Audit 2026-12-05 #2: config nested one level down (/x/app/config) with
    # media at /x/media used to give "../media/..." and escape backups/<run_id>/.
    cfg = tmp_path / "app" / "config"
    p = tmp_path / "media" / "M" / "poster.jpg"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"ORIGINAL")
    rel = backup("run1", p, config_dir=cfg)
    assert not rel.startswith("..")
    run_dir = (cfg / "backups" / "run1").resolve()
    assert (run_dir / rel).resolve().is_relative_to(run_dir)
    assert (run_dir / rel).read_bytes() == b"ORIGINAL"
    p.write_bytes(b"FINMETA OUTPUT")
    backup("run2", p, config_dir=cfg)
    assert (run_dir / rel).read_bytes() == b"ORIGINAL"  # run2 did not overwrite run1's copy
