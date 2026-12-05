"""Shared overlay test helpers (not part of the shipped package)."""
from __future__ import annotations

import io
from typing import Callable

from PIL import Image, ImageDraw

from finmeta.engine.overlay import OVERLAY_MARK
from finmeta.engine.overlay_render import _render_overlay_image


def render_overlay_png(poster_bytes: bytes, style_doc_json, *args, **kwargs) -> bytes:
    """Lossless PNG twin of ``render_overlay_jpeg``, for checks that compare
    exact pixels (same ``_render_overlay_image`` core and arguments)."""
    work = _render_overlay_image(poster_bytes, style_doc_json, *args, **kwargs)
    buf = io.BytesIO()
    work.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def text_render(text: str) -> Callable[[bytes], bytes]:
    """A ``render_fn`` for ``overlay_file_write``: draws ``text`` on the poster
    and returns a deterministic JPEG carrying ``OVERLAY_MARK``, like the real one."""
    def _render(poster: bytes) -> bytes:
        img = Image.open(io.BytesIO(poster)).convert("RGB")
        ImageDraw.Draw(img).text((10, 10), text, fill=(255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, comment=OVERLAY_MARK)
        return buf.getvalue()
    return _render
