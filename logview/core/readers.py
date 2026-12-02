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


class SourceReader:
    def open_file(self, path):
        path = Path(path)
        suffix = path.suffix.lower()

        if suffix == ".gz":
            return gzip.open(
                path,
                "rt",
                encoding="utf-8",
                errors="replace",
            )

        if suffix == ".bz2":
            return bz2.open(
                path,
                "rt",
                encoding="utf-8",
                errors="replace",
            )

        if suffix == ".xz":
            return lzma.open(
                path,
                "rt",
                encoding="utf-8",
                errors="replace",
            )

        if suffix == ".zip":
            raise ValueError(
                "ZIP archives contain multiple files. "
                "Use zip_lines() instead."
            )

        return open(
            path,
            encoding="utf-8",
            errors="replace",
        )

    def lines(self, source):
        source = str(source)

        if source.lower().endswith(".zip"):
            yield from self.zip_lines(source)
            return

        with self.open_file(source) as file:
            yield from file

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
                        text = io.TextIOWrapper(
                            binary,
                            encoding="utf-8",
                            errors="replace",
                        )

                        yield from text

                except Exception as exc:
                    print(
                        f"LogP: failed to read "
                        f"{source}!{info.filename}: {exc}",
                        file=sys.stderr,
                    )
