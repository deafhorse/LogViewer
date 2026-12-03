# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Reading log sources: plain, .gz, .bz2, .xz and .zip (by file extension only)."""

import bz2
import gzip
import io
import lzma
import sys
import zipfile
from pathlib import Path


UTF8_BOM = b"\xef\xbb\xbf"
UTF16_LE_BOM = b"\xff\xfe"
UTF16_BE_BOM = b"\xfe\xff"


def detect_encoding(head):
    """``(codec, bom_length)`` for the first bytes of a file.

    UTF-8 BOM -> ``utf-8-sig``; UTF-16 BOM (either byte order) -> ``utf-16``
    (the codec reads the BOM and picks the byte order); anything else ->
    ``utf-8``.  Bytes that are no valid text are never an error: the readers
    decode with ``errors="replace"``.  (A file that starts with the UTF-32 LE
    BOM looks like UTF-16 LE here; UTF-32 is not supported.)"""
    if head.startswith(UTF8_BOM):
        return "utf-8-sig", 3

    if head.startswith(UTF16_LE_BOM) or head.startswith(UTF16_BE_BOM):
        return "utf-16", 2

    return "utf-8", 0


def plain_file_encoding(path):
    """``(codec, offset)`` for tailing a plain file: ``codec`` is one of
    ``utf-8``, ``utf-16-le``, ``utf-16-be`` (no BOM handling needed), and
    ``offset`` is the number of BOM bytes at the start of the file."""
    with open(path, "rb") as handle:
        head = handle.read(4)

    if head.startswith(UTF16_LE_BOM):
        return "utf-16-le", 2

    if head.startswith(UTF16_BE_BOM):
        return "utf-16-be", 2

    if head.startswith(UTF8_BOM):
        return "utf-8", 3

    return "utf-8", 0


def text_stream(binary):
    """A text handle for an open binary stream (it must support ``peek``):
    the encoding follows the BOM, bad bytes become replacement characters,
    line endings are translated like in any text file.  Closing the text
    handle closes the stream."""
    head = binary.peek(4)[:4]
    codec, _ = detect_encoding(head)

    return io.TextIOWrapper(binary, encoding=codec, errors="replace")


class SourceReader:
    def __init__(self):
        self.read_end = {}
        """Plain files: source -> bytes read when ``lines`` reached the end."""

    def open_file(self, path):
        path = Path(path)
        suffix = path.suffix.lower()

        if suffix == ".zip":
            raise ValueError(
                "ZIP archives contain multiple files. "
                "Use zip_lines() instead."
            )

        if suffix == ".gz":
            binary = gzip.open(path, "rb")
        elif suffix == ".bz2":
            binary = bz2.open(path, "rb")
        elif suffix == ".xz":
            binary = lzma.open(path, "rb")
        else:
            binary = open(path, "rb")

        try:
            return text_stream(binary)
        except BaseException:
            binary.close()
            raise

    def lines(self, source):
        source = str(source)

        if source.lower().endswith(".zip"):
            yield from self.zip_lines(source)
            return

        with self.open_file(source) as file:
            yield from file

            if not source.lower().endswith((".gz", ".bz2", ".xz")):
                # the file was read to its end: this many bytes were read
                # (what a tail may continue from, nothing skipped)
                try:
                    self.read_end[source] = file.buffer.tell()
                except (AttributeError, OSError, ValueError):
                    pass

    def zip_lines(self, source):
        with zipfile.ZipFile(source, "r") as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue

                name = info.filename.lower()

                if not name.endswith(
                    (".log", ".txt", ".out", ".json")
                ):
                    continue

                try:
                    with archive.open(info, "r") as binary:
                        text = text_stream(binary)

                        yield from text

                except Exception as exc:
                    print(
                        f"LogP: failed to read "
                        f"{source}!{info.filename}: {exc}",
                        file=sys.stderr,
                    )
