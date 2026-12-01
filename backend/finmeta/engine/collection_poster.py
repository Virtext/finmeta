"""Posters for the Jellyfin collections Finmeta keeps (operator 2026-11-30).

A franchise collection gets TMDb's own collection poster; every other
collection gets a generated title card (or a Kometa poster, collection_posters). Set
when the collection has no Primary image, or redrawn when Finmeta set it itself
(executor._ensure_collection_posters); an image set by anyone else is never replaced.
"""
from __future__ import annotations

import colorsys
import io
import re
import zlib
from typing import List, Optional, Tuple

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

W, H = 1000, 1500
#: Bump when generated_poster/logo_poster change look: Finmeta redraws its own posters.
DESIGN_VERSION = 4
_MARGIN = 90
# TMDb poster paths look like "/kqjL17yufvn9OVLyXYpvtyrFfak.jpg"; anything
# else is refused so the URL can only ever point at TMDb's image host.
_TMDB_PATH = re.compile(r"^/?[A-Za-z0-9_-]+\.(jpg|jpeg|png)$")


def tmdb_poster_url(image_base: str, poster_path: Optional[str],
                    size: str = "w780") -> Optional[str]:
    if not poster_path or not _TMDB_PATH.match(poster_path):
        return None
    return f"{image_base.rstrip('/')}/{size}/{poster_path.lstrip('/')}"


def is_image(data: bytes) -> Optional[str]:
    """Content type for JPEG/PNG bytes, else None."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    return None


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, width: int) -> List[str]:
    lines: List[str] = []
    for word in text.split():
        if lines and draw.textlength(f"{lines[-1]} {word}", font=font) <= width:
            lines[-1] = f"{lines[-1]} {word}"
        else:
            lines.append(word)
    return lines


def _rgb(hex_color: Optional[str], title: str) -> tuple:
    """The accent colour: a "#RRGGBB" hint, else a hue derived from the title (stable)."""
    if hex_color and re.fullmatch(r"#[0-9A-Fa-f]{6}", hex_color):
        return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    hue = (zlib.crc32(title.encode("utf-8")) % 360) / 360
    return tuple(int(c * 255) for c in colorsys.hsv_to_rgb(hue, 0.65, 0.85))


def _fit(draw: ImageDraw.ImageDraw, text: str, width: int, start: int, max_lines: int):
    size = start
    while True:
        font = ImageFont.load_default(size=size)
        lines = _wrap(draw, text, font, width)
        if size <= 40 or (len(lines) <= max_lines and all(
                draw.textlength(line, font=font) <= width for line in lines)):
            return font, size, lines
        size -= 8


def generated_poster(title: str, kicker: Optional[str] = None,
                     accent: Optional[str] = None) -> bytes:
    """A 2:3 title card: dark base with a soft glow in the accent colour, an inset
    frame, an optional small heading ("ACADEMY AWARDS") and the title in heavy type."""
    acc = _rgb(accent, title)
    base = (12, 13, 18)
    img = Image.new("RGB", (W, H), base)
    draw = ImageDraw.Draw(img)
    for y in range(H):  # accent wash fading out towards the bottom
        t = max(0.0, 1 - y / (H * 0.85)) * 0.30
        draw.line([(0, y), (W, y)], fill=tuple(int(b + (a - b) * t) for a, b in zip(acc, base, strict=True)))
    glow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(glow).ellipse([(W * 0.05, H * 0.18), (W * 0.95, H * 0.72)], fill=110)
    glow = glow.filter(ImageFilter.GaussianBlur(160))
    img = Image.composite(Image.new("RGB", (W, H), acc), img, glow)
    draw = ImageDraw.Draw(img)

    inset = 44
    draw.rectangle([(inset, inset), (W - inset, H - inset)], outline=acc, width=5)

    if kicker:
        k = " ".join(kicker.upper())  # letter-spaced
        kfont = ImageFont.load_default(size=54)
        while draw.textlength(k, font=kfont) > W - 2 * _MARGIN and kfont.size > 20:
            kfont = ImageFont.load_default(size=kfont.size - 4)
        draw.text(((W - draw.textlength(k, font=kfont)) // 2, 140), k, font=kfont,
                  fill=tuple(min(255, c + 60) for c in acc))

    font, size, lines = _fit(draw, title.upper(), W - 2 * _MARGIN, 150, 5)
    line_h = int(size * 1.12)
    y = (H - line_h * len(lines)) // 2
    stroke = max(1, size // 28)  # faux-bold: the bundled font has one weight
    for line in lines:
        x = (W - draw.textlength(line, font=font)) // 2
        draw.text((x, y), line, font=font, fill=(255, 255, 255),
                  stroke_width=stroke, stroke_fill=(255, 255, 255))
        y += line_h
    rule_y = y + size // 3
    draw.rectangle([(W // 2 - 80, rule_y), (W // 2 + 80, rule_y + 10)], fill=acc)

    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


def _mask(band: Image.Image, threshold: int) -> Image.Image:
    return band.point(lambda v: 255 if v >= threshold else 0)


def _logo_hue(mark: Image.Image) -> Tuple[Optional[float], float]:
    """(dominant hue 0..1 of the logo's coloured pixels or None when it is black/
    white/grey, mean brightness 0..1 of its opaque pixels)."""
    small = mark.copy()
    small.thumbnail((200, 200))
    solid = _mask(small.getchannel("A"), 128)
    if not solid.getbbox():
        return None, 0.0
    bright = ImageStat.Stat(small.convert("L"), mask=solid).mean[0] / 255
    h, s, v = small.convert("RGB").convert("HSV").split()
    colourful = ImageChops.multiply(solid, ImageChops.multiply(_mask(s, 70), _mask(v, 50)))
    hist = h.histogram(mask=colourful)
    n_colour, n_solid = sum(hist), solid.histogram()[255]
    if n_colour < 0.15 * n_solid:
        return None, bright
    window = 12  # circular smoothing so a hue split across bins still wins
    best = max(range(256), key=lambda i: sum(hist[(i + d) % 256] for d in range(-window, window + 1)))
    return best / 255, bright


def logo_poster(logo: bytes, title: str = "") -> bytes:
    """A 2:3 poster with a studio/network logo centred on a radial gradient in a
    colour taken from the logo itself, Kometa-style (operator 2026-12-01). Black/grey
    logos are turned white (their own detail kept) on a deep tone derived from the
    title; a dark coloured logo is brightened so it stays readable on the dark fade."""
    mark = Image.open(io.BytesIO(logo)).convert("RGBA")
    box = _mask(mark.getchannel("A"), 128).getbbox()
    if box:
        mark = mark.crop(box)  # logos often come with empty margins
    scale = min(W * 0.72 / mark.width, H * 0.22 / mark.height)  # fill a fixed box, up or down
    mark = mark.resize((max(1, round(mark.width * scale)), max(1, round(mark.height * scale))),
                       Image.LANCZOS)
    hue, bright = _logo_hue(mark)
    alpha = mark.getchannel("A")
    if hue is None:
        hue, sat = (zlib.crc32(title.encode("utf-8")) % 360) / 360, 0.45
        if bright < 0.5:  # dark mono logo -> white, inner detail inverted with it
            mark = ImageOps.invert(mark.convert("RGB")).convert("RGBA")
    else:
        sat = 0.6
        hue = (hue + 0.06) % 1.0  # a neighbouring tone, so the logo doesn't melt into it
        solid = _mask(alpha, 128)
        hh, ss, vv = mark.convert("RGB").convert("HSV").split()
        mean_v = ImageStat.Stat(vv, mask=solid).mean[0] / 255
        if mean_v < 0.7:  # dark coloured logo: lift its brightness, keep its colours
            gain = min(2.6, 0.85 / max(mean_v, 0.05))
            vv = vv.point(lambda v: min(255, int(v * gain)))
            mark = Image.merge("HSV", (hh, ss, vv)).convert("RGB").convert("RGBA")
        hist = mark.convert("L").histogram(mask=solid)
        light = sum(hist[170:]) / max(1, sum(hist))  # share of light detail (e.g. white text)
        mean_l = sum(i * n for i, n in enumerate(hist)) / max(1, sum(hist))
        if mean_l < 110 and light < 0.03:  # still dark, no light detail: make it white
            mark = Image.new("RGBA", mark.size, (255, 255, 255, 255))
    mark.putalpha(alpha)
    centre = tuple(int(c * 255) for c in colorsys.hsv_to_rgb(hue, sat, 0.34))
    edge = tuple(int(c * 255) for c in colorsys.hsv_to_rgb(hue, min(1.0, sat + 0.15), 0.05))
    fade = Image.radial_gradient("L").resize((W, H))  # 0 in the middle -> 255 at the rim
    img = Image.composite(Image.new("RGB", (W, H), edge), Image.new("RGB", (W, H), centre), fade)
    img.paste(mark, ((W - mark.width) // 2, (H - mark.height) // 2), mark)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


__all__ = ["DESIGN_VERSION", "generated_poster", "logo_poster", "tmdb_poster_url", "is_image"]
