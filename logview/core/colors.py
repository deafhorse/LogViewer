# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Deterministic colours for log files (plain Python, no screen).

Every source gets one colour from a fixed, accessible palette.  The choice is
a hash of the source path, so the same file shows the same colour after a
restart and across tabs; an explicit per-file override (the Workspace's
``file_colors``) wins.  Nothing here reads a file or touches the disk.
"""

import hashlib
import os
import re

FILE_COLOR_PALETTE = (
    "#2563eb",  # blue
    "#059669",  # green
    "#d97706",  # amber
    "#7c3aed",  # violet
    "#db2777",  # pink
    "#0891b2",  # cyan
    "#ea580c",  # orange
    "#4f46e5",  # indigo
    "#16a34a",  # emerald
    "#dc2626",  # red
)
"""Ten mid-tone colours that read on both light and dark backgrounds."""

_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def is_valid_hex_color(value):
    """True only for a strict ``#rrggbb`` colour (three or eight digits fail)."""
    return isinstance(value, str) and bool(_HEX_COLOR.fullmatch(value))


def _normalized(source_path):
    """The spelling two paths that mean the same file share (case, slashes)."""
    return os.path.normcase(str(source_path))


def _override(overrides, source_path):
    """A valid override for ``source_path`` (any path spelling), else None."""
    if not isinstance(overrides, dict):
        return None

    direct = overrides.get(source_path)

    if direct is None:
        direct = overrides.get(str(source_path))

    if direct is None:
        normalized = _normalized(source_path)
        direct = overrides.get(normalized)

        if direct is None:
            for key, value in overrides.items():
                if _normalized(key) == normalized:
                    direct = value
                    break

    return direct if is_valid_hex_color(direct) else None


def file_color(source_path, overrides=None):
    """The colour of ``source_path``: its valid override or a palette colour.

    The fallback uses ``blake2b`` over the normalized path, so it is stable
    across processes and restarts.  ``overrides`` maps stored source paths to
    ``#rrggbb`` values; an invalid value is ignored.
    """
    override = _override(overrides, source_path)

    if override is not None:
        return override

    digest = hashlib.blake2b(
        _normalized(source_path).encode("utf-8"), digest_size=4
    ).digest()

    return FILE_COLOR_PALETTE[int.from_bytes(digest, "big") % len(FILE_COLOR_PALETTE)]


def next_file_color(current):
    """The next palette colour after ``current`` (wraps; unknown -> first)."""
    value = current.lower() if isinstance(current, str) else ""

    try:
        index = FILE_COLOR_PALETTE.index(value)
    except ValueError:
        return FILE_COLOR_PALETTE[0]

    return FILE_COLOR_PALETTE[(index + 1) % len(FILE_COLOR_PALETTE)]
