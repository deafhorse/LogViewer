# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Parser registry: built-in parsers plus plugins from the user's plugin folder.

Plugins run as Python code. Only load them from the user's own plugin folder,
never from a path that comes from log content.
"""

import importlib.util
import inspect
import sys
from pathlib import Path

from .asterisk import AsteriskParser
from .auto import AutoParser
from .jsonlog import JSONLogParser
from .syslog import SyslogParser
from .text import TextLogParser


class ParserRegistry:
    BUILTINS = (
        AutoParser,
        TextLogParser,
        JSONLogParser,
        AsteriskParser,
        SyslogParser,
    )

    def __init__(self, plugin_dir):
        self.plugin_dir = Path(plugin_dir)
        self.parsers = {}
        self.reload()

    def reload(self):
        self.parsers.clear()

        for parser_class in self.BUILTINS:
            self.register(parser_class())

        self.load_custom()

    def register(self, parser):
        name = getattr(
            parser,
            "name",
            parser.__class__.__name__,
        )

        if not callable(getattr(parser, "parse", None)):
            raise ValueError(
                f"Parser '{name}' does not implement parse()"
            )

        self.parsers[name] = parser

    def load_custom(self):
        for path in sorted(self.plugin_dir.glob("*.py")):
            if path.name.startswith("_"):
                continue

            try:
                name = f"logp_custom_{path.stem}"

                spec = importlib.util.spec_from_file_location(
                    name,
                    path,
                )

                if not spec or not spec.loader:
                    raise ImportError("Could not load module")

                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)

                found = 0

                for _, cls in inspect.getmembers(
                    module,
                    inspect.isclass,
                ):
                    if cls.__module__ != module.__name__:
                        continue

                    if not callable(getattr(cls, "parse", None)):
                        continue

                    self.register(cls())
                    found += 1

                if not found:
                    print(
                        f"LogP: no parser classes found in {path}",
                        file=sys.stderr,
                    )

            except Exception as exc:
                print(
                    f"LogP: failed to load parser {path}: {exc}",
                    file=sys.stderr,
                )

    def names(self):
        return list(self.parsers)

    def get(self, name):
        try:
            return self.parsers[name]
        except KeyError:
            raise ValueError(f"Unknown parser: {name}")
