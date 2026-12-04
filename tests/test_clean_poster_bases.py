"""Clean poster bases kept locally (2026-12-04, operator request).

The source image an overlay is drawn on is stored under config/cache/bases/<sha>
on its first download. Later renders of a locked poster read it from there:
no new download, and the base can never be Finmeta's own overlaid output.
"""
from __future__ import annotations

import hashlib
import io
import os
import time
from types import SimpleNamespace

from PIL import Image

from finmeta.engine.overlay import (
    TextBadge, overlay_file_write, prune_clean_bases, read_clean_base, render_poster,
)
from finmeta.config.models import OverlayStyle
from finmeta.sources.candidate import Candidate

STYLE = OverlayStyle(position="bottom_left", margin=10, font_size=20,
                     bg="#000000", fg="#FFFFFF", radius=4)


def _poster(color=(10, 20, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (200, 300), color).save(buf, "JPEG")
    return buf.getvalue()


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def test_remote_base_is_stored_and_read_back(tmp_path):
    cfg = tmp_path / "config"
    clean = _poster()
    fw = overlay_file_write(target_path=tmp_path / "m" / "poster.jpg", candidate_bytes=clean,
                            candidate_ref="https://tmdb/x.jpg", badges=[TextBadge(text="4K")],
                            style=STYLE, config_dir=cfg)
    assert fw.meta["lock_sha256"] == _sha(clean)
    assert read_clean_base(_sha(clean), config_dir=cfg) == clean
    assert read_clean_base(None, config_dir=cfg) is None


def test_local_file_base_is_not_stored(tmp_path):
    """A backup or local file might be our own legacy output: only a source
    download is known clean."""
    cfg = tmp_path / "config"
    clean = _poster()
    overlay_file_write(target_path=tmp_path / "m" / "poster.jpg", candidate_bytes=clean,
                       candidate_ref=str(tmp_path / "folder.jpg"), badges=[TextBadge(text="4K")],
                       style=STYLE, config_dir=cfg)
    assert read_clean_base(_sha(clean), config_dir=cfg) is None


def test_changed_or_marked_stored_file_is_ignored(tmp_path):
    cfg = tmp_path / "config"
    root = cfg / "cache" / "bases"
    root.mkdir(parents=True)
    clean = _poster()
    (root / _sha(clean)).write_bytes(_poster((1, 2, 3)))          # content != name
    assert read_clean_base(_sha(clean), config_dir=cfg) is None
    marked = render_poster(clean, [TextBadge(text="x")], STYLE)
    (root / _sha(marked)).write_bytes(marked)
    assert read_clean_base(_sha(marked), config_dir=cfg) is None


def test_prune_keeps_locked_and_recent_bases(tmp_path):
    root = tmp_path / "cache" / "bases"
    root.mkdir(parents=True)
    old = time.time() - 40 * 86400
    for name in ("locked", "orphan-old", "orphan-new"):
        (root / name).write_bytes(b"x")
    for name in ("locked", "orphan-old"):
        os.utime(root / name, (old, old))
    assert prune_clean_bases(tmp_path, {"locked"}) == 1
    assert sorted(p.name for p in root.iterdir()) == ["locked", "orphan-new"]


class _FakeJF:
    def get_item_media_streams_raw(self, item_id):
        return []


def test_locked_poster_renders_from_the_stored_base_without_downloading(tmp_path, monkeypatch):
    import finmeta.engine.plan_builder as pb
    cfg = tmp_path / "config"
    clean = _poster()
    root = cfg / "cache" / "bases"
    root.mkdir(parents=True)
    (root / _sha(clean)).write_bytes(clean)
    monkeypatch.setattr(pb, "_lock_sha256", lambda item_id, kind, config_dir=None: _sha(clean))

    def _no_download(*a, **kw):
        raise AssertionError("the stored base must be used, not a download")
    monkeypatch.setattr(pb, "_candidate_bytes", _no_download)

    item = SimpleNamespace(id="item-1", name="X", type="Movie", path=None)
    cand = Candidate(kind="poster", source="tmdb", ref="https://tmdb/x.jpg", lang=None, score=1.0)
    fw = pb._overlay_poster(item, cand, ["resolution"], tmp_path / "m" / "poster.jpg", _FakeJF(),
                            None, "movie", cfg, {}, None, streams=[])
    assert fw is not None
    assert fw.meta["lock_sha256"] == _sha(clean)
    assert fw.source_ref == "https://tmdb/x.jpg"


def test_render_mark_follows_every_input():
    import finmeta.engine.plan_builder as pb
    a = pb._render_mark("sha1", {"style_doc": {"x": 1}, "values": {"audio": "AAC"}})
    assert a == pb._render_mark("sha1", {"values": {"audio": "AAC"}, "style_doc": {"x": 1}})
    assert a != pb._render_mark("sha2", {"style_doc": {"x": 1}, "values": {"audio": "AAC"}})
    assert a != pb._render_mark("sha1", {"style_doc": {"x": 2}, "values": {"audio": "AAC"}})
    assert a != pb._render_mark("sha1", {"style_doc": {"x": 1}, "values": {"audio": "DTS"}})


def test_poster_already_on_disk_with_the_same_render_is_neither_fetched_nor_drawn(tmp_path, monkeypatch):
    """Operator 2026-12-04: drawing the same overlay again is wasted work."""
    import finmeta.engine.overlay_render as ovr
    import finmeta.engine.plan_builder as pb
    cfg = tmp_path / "config"
    target = tmp_path / "m" / "poster.jpg"
    target.parent.mkdir(parents=True)
    clean = _poster()
    (cfg / "cache" / "bases").mkdir(parents=True)
    (cfg / "cache" / "bases" / _sha(clean)).write_bytes(clean)
    monkeypatch.setattr(pb, "_lock_sha256", lambda item_id, kind, config_dir=None: _sha(clean))
    downloads = []
    monkeypatch.setattr(pb, "_candidate_bytes", lambda *a, **kw: downloads.append(1) or clean)
    real_render = ovr.render_overlay_jpeg
    renders = []
    monkeypatch.setattr(ovr, "render_overlay_jpeg", lambda *a, **kw: renders.append(1) or real_render(*a, **kw))
    item = SimpleNamespace(id="item-1", name="X", type="Movie", path=None)
    cand = Candidate(kind="poster", source="tmdb", ref="https://tmdb/x.jpg", lang=None, score=1.0)

    def plan(style):
        return pb._overlay_poster(item, cand, ["resolution"], target, _FakeJF(), None, "movie",
                                  cfg, style, None, streams=[])

    fw1 = plan({})
    assert (len(downloads), len(renders)) == (0, 1)   # base came from the local store
    from finmeta.engine.overlay import read_overlay_cache
    target.write_bytes(read_overlay_cache(fw1.content_sha256, config_dir=cfg))  # as apply would
    fw2 = plan({})
    assert (len(downloads), len(renders)) == (0, 1)   # same render on disk: nothing done
    assert fw2.content_sha256 == fw1.content_sha256
    assert fw2.meta["lock_sha256"] == _sha(clean)
    assert "overlay" in fw2.meta
    plan({"margin": 40})
    assert len(renders) == 2                          # changed style: drawn again
