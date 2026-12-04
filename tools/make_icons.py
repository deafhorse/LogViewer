# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Generate LogView's icon: a vector SVG and a multi-size Windows .ico.

Pure standard library (``struct`` + ``zlib``), no Pillow: the .ico holds
PNG-compressed images at 16, 32, 48 and 256 pixels.  Run from the repo root::

    python tools/make_icons.py

The committed files are ``packaging/assets/logview.svg`` and
``packaging/assets/logview.ico``; the build passes the .ico to PyInstaller.
"""

import math
import struct
import zlib
from pathlib import Path

ASSET_DIR = Path("packaging") / "assets"
ICO_NAME = "logview.ico"
SVG_NAME = "logview.svg"
SIZES = (16, 32, 48, 256)
SUPERSAMPLE = 4

SLATE = (15, 23, 42, 255)  # card background (#0f172a)
EDGE = (30, 41, 59, 255)  # subtle rim (#1e293b)
BLUE = (59, 130, 246, 255)  # log line (#3b82f6)
AMBER = (245, 158, 11, 255)  # highlighted log line (#f59e0b)
LIGHT = (148, 163, 184, 255)  # plain log line (#94a3b8)

# Rounded rectangles in normalized coordinates: (left, top, right, bottom,
# radius, colour).  The first one is the card; the rest are log lines.
CARD = (0.04, 0.04, 0.96, 0.96, 0.20, SLATE)
BARS = (
    (0.20, 0.22, 0.66, 0.335, 0.0575, BLUE),
    (0.20, 0.39, 0.49, 0.505, 0.0575, LIGHT),
    (0.33, 0.56, 0.80, 0.675, 0.0575, AMBER),
    (0.20, 0.73, 0.57, 0.845, 0.0575, LIGHT),
)


def _rounded_span(y, top, bottom, left, right, radius):
    """Horizontal (left, right) of a rounded rectangle at row ``y``, or None."""
    if y < top or y >= bottom:
        return None

    height = bottom - top
    corner = min(radius, height / 2.0, (right - left) / 2.0)

    if y < top + corner:
        dy = top + corner - y
        inset = corner - math.sqrt(max(0.0, corner * corner - dy * dy))
    elif y > bottom - corner:
        dy = y - (bottom - corner)
        inset = corner - math.sqrt(max(0.0, corner * corner - dy * dy))
    else:
        inset = 0.0

    return left + inset, right - inset


def _fill_span(rows, n, y0, y1, span, colour):
    """Fill whole supersampled rows between two normalized y values."""
    start = max(0, int(round(y0 * n)))
    stop = min(n, int(round(y1 * n)))
    x0 = max(0, int(round(span[0] * n)))
    x1 = min(n, int(round(span[1] * n)))

    if x1 <= x0:
        return

    pixel = bytes(colour)
    chunk = pixel * (x1 - x0)

    for y in range(start, stop):
        rows[y][x0 * 4:x1 * 4] = chunk


def _render(size):
    """RGBA rows of the icon at ``size`` pixels (supersampled then averaged)."""
    n = size * SUPERSAMPLE
    rows = [bytearray(n * 4) for _ in range(n)]

    shapes = (CARD,) + BARS

    for left, top, right, bottom, radius, colour in shapes:
        for y in range(n):
            span = _rounded_span(
                (y + 0.5) / n, top, bottom, left, right, radius
            )

            if span is not None:
                _fill_span(rows, n, y / n, (y + 1) / n, span, colour)

    result = []

    for y in range(size):
        out = bytearray(size * 4)

        for x in range(size):
            alpha_sum = 0
            red_sum = green_sum = blue_sum = 0

            for sy in range(SUPERSAMPLE):
                strip = rows[y * SUPERSAMPLE + sy]
                base = x * SUPERSAMPLE * 4

                for sx in range(SUPERSAMPLE):
                    index = base + sx * 4
                    alpha = strip[index + 3]

                    if alpha:
                        red_sum += strip[index] * alpha
                        green_sum += strip[index + 1] * alpha
                        blue_sum += strip[index + 2] * alpha
                        alpha_sum += alpha

            out_index = x * 4

            if alpha_sum:
                out[out_index] = red_sum // alpha_sum
                out[out_index + 1] = green_sum // alpha_sum
                out[out_index + 2] = blue_sum // alpha_sum
                out[out_index + 3] = alpha_sum // (SUPERSAMPLE * SUPERSAMPLE)

        result.append(out)

    return result


def _png_chunk(tag, data):
    checksum = zlib.crc32(tag + data) & 0xFFFFFFFF
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", checksum)
    )


def png_bytes(size):
    """A PNG image of the icon at ``size`` pixels."""
    rows = _render(size)
    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)

    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", zlib.compress(raw, 9))
        + _png_chunk(b"IEND", b"")
    )


def ico_bytes(sizes=SIZES):
    """A multi-size Windows .ico with PNG-compressed images."""
    images = [(size, png_bytes(size)) for size in sizes]
    count = len(images)
    entries = b""
    payload = b""
    offset = 6 + 16 * count

    for size, image in images:
        dimension = 0 if size >= 256 else size
        entries += struct.pack(
            "<BBBBHHII",
            dimension,
            dimension,
            0,
            0,
            1,
            32,
            len(image),
            offset + len(payload),
        )
        payload += image

    return struct.pack("<HHH", 0, 1, count) + entries + payload


def svg_text():
    """The vector icon: dark slate card with blue, grey and amber log lines."""
    return """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256" role="img" aria-label="LogView">
  <title>LogView</title>
  <rect x="10" y="10" width="236" height="236" rx="50" fill="#0f172a" stroke="#1e293b" stroke-width="4"/>
  <rect x="51" y="56" width="118" height="30" rx="15" fill="#3b82f6"/>
  <rect x="51" y="100" width="75" height="30" rx="15" fill="#94a3b8"/>
  <rect x="85" y="143" width="120" height="30" rx="15" fill="#f59e0b"/>
  <rect x="51" y="187" width="95" height="30" rx="15" fill="#94a3b8"/>
</svg>
"""


def main():
    """Write both icon files next to this repository."""
    repo_root = Path(__file__).resolve().parent.parent
    asset_dir = repo_root / ASSET_DIR
    asset_dir.mkdir(parents=True, exist_ok=True)

    svg_path = asset_dir / SVG_NAME
    svg_path.write_text(svg_text(), encoding="utf-8")

    ico_path = asset_dir / ICO_NAME
    ico_path.write_bytes(ico_bytes())

    print(f"Wrote {svg_path}")
    print(f"Wrote {ico_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
