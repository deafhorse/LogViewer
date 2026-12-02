#!/usr/bin/env python3
# Copyright 2026 Adrian Erik Karadzehenemovic
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

import bz2
import csv
import gzip
import importlib.util
import inspect
import io
import json
import lzma
import os
import re
import sqlite3
import sys
import threading
import time
import tkinter as tk
import zipfile

from pathlib import Path
from tkinter import (
    Tk, Menu, ttk, filedialog, messagebox,
    StringVar, END, colorchooser, simpledialog
)


# =====================================================================
# Configuration
# =====================================================================

APP_DIR = Path.home() / ".local" / "share" / "logp"
APP_DIR.mkdir(parents=True, exist_ok=True)

DB_FILE = APP_DIR / "logp.db"
CLEAN_FILE = APP_DIR / "clean.shutdown"

PARSER_DIR = APP_DIR / "parsers"
PARSER_DIR.mkdir(parents=True, exist_ok=True)

COMPRESSED = (".gz", ".bz2", ".xz", ".zip")

LOG_RE = re.compile(
    r"(?P<timestamp>\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d"
    r"(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?)?"
    r".*?\b(?P<level>TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|"
    r"ERROR|CRITICAL|FATAL)\b",
    re.I,
)


# =====================================================================
# Parsers
# =====================================================================

class TextLogParser:
    name = "Text"

    def parse(self, line, source):
        line = line.rstrip("\r\n")

        if not line:
            return None

        match = LOG_RE.search(line)

        timestamp = match.group("timestamp") if match else None
        level = match.group("level").upper() if match else "INFO"

        return timestamp, level, source, line


class JSONLogParser:
    name = "JSON"

    def parse(self, line, source):
        line = line.rstrip("\r\n")

        if not line:
            return None

        try:
            obj = json.loads(line)
        except Exception:
            return None

        if not isinstance(obj, dict):
            return None

        timestamp = (
            obj.get("timestamp")
            or obj.get("@timestamp")
            or obj.get("time")
        )

        level = str(
            obj.get("level")
            or obj.get("severity")
            or "INFO"
        ).upper()

        message = str(
            obj.get("message")
            or obj.get("msg")
            or line
        )

        return timestamp, level, source, message


class AutoParser:
    name = "Auto Detect"

    def __init__(self):
        self.json = JSONLogParser()
        self.text = TextLogParser()

    def parse(self, line, source):
        if line.lstrip().startswith("{"):
            result = self.json.parse(line, source)

            if result:
                return result

        return self.text.parse(line, source)


class ParserRegistry:
    BUILTINS = (
        AutoParser,
        TextLogParser,
        JSONLogParser,
    )

    def __init__(self):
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
        for path in sorted(PARSER_DIR.glob("*.py")):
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


# =====================================================================
# Database
# =====================================================================

class Database:
    def __init__(self, path=DB_FILE):
        self.lock = threading.RLock()

        self.db = sqlite3.connect(
            path,
            check_same_thread=False,
        )

        self.db.row_factory = sqlite3.Row
        self.create_schema()

    def create_schema(self):
        with self.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT,
                    level TEXT,
                    source TEXT,
                    message TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_logs_timestamp
                    ON logs(timestamp);

                CREATE INDEX IF NOT EXISTS idx_logs_level
                    ON logs(level);

                CREATE INDEX IF NOT EXISTS idx_logs_source
                    ON logs(source);
            """)

            self.db.commit()

    def insert(self, rows):
        if not rows:
            return

        with self.lock:
            self.db.executemany(
                """
                INSERT INTO logs
                    (timestamp, level, source, message)
                VALUES (?, ?, ?, ?)
                """,
                rows,
            )

            self.db.commit()

    def query(self, sql, params=()):
        with self.lock:
            cur = self.db.execute(sql, params)
            return cur.description, cur.fetchall()

    def clear(self):
        with self.lock:
            self.db.execute("DELETE FROM logs")
            self.db.commit()

    def close(self):
        with self.lock:
            self.db.close()


# =====================================================================
# Source Reader
# =====================================================================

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


# =====================================================================
# Filter Parser
# =====================================================================

class FilterParser:
    TOKEN_RE = re.compile(
        r"""
        \s*
        (
            \(
            |
            \)
            |
            !=
            |
            =
            |
            :
            |
            "(?:\\.|[^"])*"
            |
            '(?:\\.|[^'])*'
            |
            [^\s():=!]+
        )
        """,
        re.VERBOSE,
    )

    def __init__(self, expression):
        self.tokens = self.tokenize(expression.strip())
        self.position = 0

    @classmethod
    def tokenize(cls, expression):
        if not expression:
            return []

        tokens = []
        position = 0

        while position < len(expression):
            match = cls.TOKEN_RE.match(
                expression,
                position,
            )

            if not match:
                raise ValueError(
                    f"Invalid filter near: {expression[position:]}"
                )

            tokens.append(match.group(1))
            position = match.end()

        return tokens

    def peek(self):
        return (
            self.tokens[self.position]
            if self.position < len(self.tokens)
            else None
        )

    def consume(self):
        token = self.peek()

        if token is not None:
            self.position += 1

        return token

    def parse(self):
        if not self.tokens:
            return None

        node = self.parse_or()

        if self.peek() is not None:
            raise ValueError(
                f"Unexpected token: {self.peek()}"
            )

        return node

    def parse_or(self):
        node = self.parse_and()

        while self.peek() and self.peek().upper() == "OR":
            self.consume()

            node = (
                "OR",
                node,
                self.parse_and(),
            )

        return node

    def parse_and(self):
        node = self.parse_factor()

        while self.peek() and self.peek().upper() == "AND":
            self.consume()

            node = (
                "AND",
                node,
                self.parse_factor(),
            )

        return node

    def parse_factor(self):
        if self.peek() == "(":
            self.consume()

            node = self.parse_or()

            if self.consume() != ")":
                raise ValueError(
                    "Missing closing ')'"
                )

            return node

        return self.parse_condition()

    def parse_condition(self):
        field = self.consume()
        operator = self.peek()

        if operator in ("=", "!=", ":"):
            self.consume()

            value = self.consume()

            if value is None:
                raise ValueError(
                    f"Missing value after {field}{operator}"
                )

            return (
                "COND",
                field.lower(),
                operator,
                self.clean(value),
            )

        return (
            "COND",
            None,
            "contains",
            self.clean(field),
        )

    @staticmethod
    def clean(value):
        if len(value) >= 2 and value[0] == value[-1]:
            if value[0] in "\"'":
                return value[1:-1]

        return value


# =====================================================================
# Filter Engine
# =====================================================================

class FilterEngine:
    FIELDS = {
        "time": "timestamp",
        "timestamp": "timestamp",
        "date": "timestamp",
        "level": "level",
        "severity": "level",
        "source": "source",
        "file": "source",
        "host": "source",
        "message": "message",
        "msg": "message",
        "text": "message",
        "id": "id",
    }

    def parse(self, expression):
        return FilterParser(expression).parse()

    @staticmethod
    def wildcard(value):
        return (
            str(value)
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
            .replace("*", "%")
            .replace("?", "_")
        )

    def compile(self, expression):
        ast = self.parse(expression)

        if ast is None:
            return "", []

        return self.compile_node(ast)

    def compile_node(self, node):
        if node[0] == "COND":
            return self.compile_condition(node)

        left_sql, left_params = self.compile_node(node[1])
        right_sql, right_params = self.compile_node(node[2])

        return (
            f"({left_sql} {node[0]} {right_sql})",
            left_params + right_params,
        )

    def compile_condition(self, node):
        _, field, operator, pattern = node

        pattern = str(pattern)
        value = self.wildcard(pattern)

        if "*" not in pattern and "?" not in pattern:
            value = f"%{value}%"

        if field is None:
            sql = """
                CAST(timestamp AS TEXT) LIKE ? ESCAPE '\\'
                OR CAST(level AS TEXT) LIKE ? ESCAPE '\\'
                OR CAST(source AS TEXT) LIKE ? ESCAPE '\\'
                OR CAST(message AS TEXT) LIKE ? ESCAPE '\\'
            """

            return f"({sql})", [value] * 4

        column = self.FIELDS.get(field)

        if not column:
            raise ValueError(
                f"Unknown filter field: {field}"
            )

        if operator == "!=":
            return (
                f"CAST({column} AS TEXT) "
                "NOT LIKE ? ESCAPE '\\'",
                [value],
            )

        return (
            f"CAST({column} AS TEXT) "
            "LIKE ? ESCAPE '\\'",
            [value],
        )

    def matches(self, ast, row):
        if ast is None:
            return True

        if ast[0] == "AND":
            return (
                self.matches(ast[1], row)
                and self.matches(ast[2], row)
            )

        if ast[0] == "OR":
            return (
                self.matches(ast[1], row)
                or self.matches(ast[2], row)
            )

        _, field, operator, pattern = ast

        pattern = str(pattern)

        def match_value(value):
            value = str(value or "")

            if "*" in pattern or "?" in pattern:
                parts = []

                for char in pattern:
                    if char == "*":
                        parts.append(".*")
                    elif char == "?":
                        parts.append(".")
                    else:
                        parts.append(re.escape(char))

                try:
                    return bool(
                        re.search(
                            "".join(parts),
                            value,
                            re.I,
                        )
                    )
                except re.error:
                    return False

            return bool(
                re.search(
                    re.escape(pattern),
                    value,
                    re.I,
                )
            )

        if field is None:
            return any(
                match_value(row[column])
                for column in (
                    "timestamp",
                    "level",
                    "source",
                    "message",
                )
            )

        column = self.FIELDS.get(field)

        if not column:
            return False

        result = match_value(row[column])

        if operator == "!=":
            return not result

        return result


# =====================================================================
# Chart Data
# =====================================================================

class ChartData:
    TIME_RE = re.compile(
        r"(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d)"
    )

    def __init__(self, rows, highlights=None, filters=None):
        self.rows = rows
        self.highlights = highlights or []
        self.filters = filters

    def build(self):
        result = {}

        active = [
            rule
            for rule in self.highlights
            if rule.get("enabled")
        ]

        parsed = {}

        for rule in active:
            try:
                parsed[id(rule)] = self.filters.parse(
                    rule["expression"]
                )
            except Exception:
                continue

        for row in self.rows:
            match = self.TIME_RE.match(
                str(row["timestamp"] or "")
            )

            if not match:
                continue

            bucket = (
                f"{match.group(1)} "
                f"{match.group(2)}"
            )

            result.setdefault(bucket, {})

            # Always draw the normal level series.
            level = (row["level"] or "INFO").upper()

            key = (
                "level",
                level,
                level,
                LineGraph.COLORS.get(
                    level,
                    "#607d8b",
                ),
            )

            result[bucket][key] = (
                result[bucket].get(key, 0) + 1
            )

            # Overlay matching highlights.
            if self.filters:
                for index, rule in enumerate(active):
                    ast = parsed.get(id(rule))

                    if ast is None:
                        continue

                    if self.filters.matches(ast, row):
                        key = (
                            "highlight",
                            index,
                            rule["expression"],
                            rule["color"],
                        )

                        result[bucket][key] = (
                            result[bucket].get(key, 0) + 1
                        )

        return result


# =====================================================================
# Line Graph
# =====================================================================

# =====================================================================
# Line Graph
# =====================================================================

class LineGraph(ttk.Frame):
    COLORS = {
        "TRACE": "#9b59b6",
        "DEBUG": "#3498db",
        "INFO": "#2ecc71",
        "NOTICE": "#1abc9c",
        "WARN": "#f39c12",
        "WARNING": "#f39c12",
        "ERROR": "#e74c3c",
        "CRITICAL": "#c0392b",
        "FATAL": "#8e0000",
    }

    def __init__(self, parent, app=None):
        super().__init__(parent)

        self.app = app
        self.rows = []

        # Zoom
        self.zoom = 1.0
        self.min_zoom = 0.25
        self.max_zoom = 10.0
        self.zoom_step = 1.15

        # Virtual graph size
        self.graph_width = 1200
        self.graph_height = 700

        # Hover state
        self.hover_items = []
        self.tooltip = None
        self.hover_text = None

        # -------------------------------------------------------------
        # Canvas + horizontal scrollbar
        # -------------------------------------------------------------

        frame = ttk.Frame(self)

        frame.pack(
            fill="both",
            expand=True,
        )

        self.canvas = tk.Canvas(
            frame,
            background="white",
            highlightthickness=0,
            xscrollincrement=20,
            yscrollincrement=20,
        )

        horizontal = ttk.Scrollbar(
            frame,
            orient="horizontal",
            command=self.canvas.xview,
        )

        self.canvas.configure(
            xscrollcommand=horizontal.set,
        )

        self.canvas.grid(
            row=0,
            column=0,
            sticky="nsew",
        )

        horizontal.grid(
            row=1,
            column=0,
            sticky="ew",
        )

        frame.rowconfigure(
            0,
            weight=1,
        )

        frame.columnconfigure(
            0,
            weight=1,
        )

        # -------------------------------------------------------------
        # Mouse controls
        # -------------------------------------------------------------

        # Mouse wheel = vertical scrolling.
        self.canvas.bind(
            "<MouseWheel>",
            self.mouse_wheel,
        )

        # Linux mouse wheel.
        self.canvas.bind(
            "<Button-4>",
            lambda event: self.canvas.yview_scroll(
                -3,
                "units",
            ),
        )

        self.canvas.bind(
            "<Button-5>",
            lambda event: self.canvas.yview_scroll(
                3,
                "units",
            ),
        )

        # Ctrl + mouse wheel = zoom.
        self.canvas.bind(
            "<Control-MouseWheel>",
            self.mouse_zoom,
        )

        self.canvas.bind(
            "<Control-Button-4>",
            lambda event: self.zoom_at(
                event.x,
                event.y,
                1,
            ),
        )

        self.canvas.bind(
            "<Control-Button-5>",
            lambda event: self.zoom_at(
                event.x,
                event.y,
                -1,
            ),
        )

        # Double-click = reset zoom.
        self.canvas.bind(
            "<Double-Button-1>",
            lambda _: self.reset_zoom(),
        )

        # Hover.
        self.canvas.bind(
            "<Motion>",
            self.on_hover,
        )

        self.canvas.bind(
            "<Leave>",
            self.hide_tooltip,
        )

        self.bind(
            "<Configure>",
            lambda _: self.draw(),
        )

    # =================================================================
    # Public API
    # =================================================================

    def update(self, rows):
        self.rows = rows
        self.draw()

    # =================================================================
    # Scrolling
    # =================================================================

    def mouse_wheel(self, event):
        if event.delta:
            amount = -3 if event.delta > 0 else 3

            self.canvas.yview_scroll(
                amount,
                "units",
            )

    # =================================================================
    # Zoom
    # =================================================================

    def mouse_zoom(self, event):
        direction = (
            1
            if event.delta > 0
            else -1
        )

        self.zoom_at(
            event.x,
            event.y,
            direction,
        )

    def zoom_at(self, x, y, direction):
        old_zoom = self.zoom

        if direction > 0:
            self.zoom *= self.zoom_step
        else:
            self.zoom /= self.zoom_step

        self.zoom = max(
            self.min_zoom,
            min(
                self.max_zoom,
                self.zoom,
            ),
        )

        if abs(self.zoom - old_zoom) < 0.0001:
            return

        # Graph coordinate currently underneath mouse.
        canvas_x = self.canvas.canvasx(x)
        canvas_y = self.canvas.canvasy(y)

        ratio_x = (
            canvas_x
            / max(self.graph_width, 1)
        )

        ratio_y = (
            canvas_y
            / max(self.graph_height, 1)
        )

        self.draw()

        # Keep the same graph location underneath
        # the mouse after zooming.
        new_x = ratio_x * self.graph_width
        new_y = ratio_y * self.graph_height

        self.canvas.xview_moveto(
            max(
                0,
                (
                    new_x - x
                )
                / max(self.graph_width, 1),
            )
        )

        self.canvas.yview_moveto(
            max(
                0,
                (
                    new_y - y
                )
                / max(self.graph_height, 1),
            )
        )

    def reset_zoom(self):
        self.zoom = 1.0

        self.draw()

        self.canvas.xview_moveto(0)
        self.canvas.yview_moveto(0)

    # =================================================================
    # Hover
    # =================================================================

    def on_hover(self, event):
        if not self.hover_items:
            self.hide_tooltip()
            return

        mouse_x = self.canvas.canvasx(event.x)
        mouse_y = self.canvas.canvasy(event.y)

        nearest = None
        nearest_distance = None

        max_distance = max(
            12,
            10 * self.zoom,
        )

        for point in self.hover_items:
            dx = point["x"] - mouse_x
            dy = point["y"] - mouse_y

            distance = (
                dx * dx + dy * dy
            ) ** 0.5

            if distance > max_distance:
                continue

            if (
                nearest_distance is None
                or distance < nearest_distance
            ):
                nearest = point
                nearest_distance = distance

        if nearest is None:
            self.hide_tooltip()
            return

        self.show_tooltip(
            event.x,
            event.y,
            nearest,
        )

    def show_tooltip(self, x, y, point):
        if self.tooltip is None:
            self.tooltip = tk.Toplevel(
                self.winfo_toplevel()
            )

            self.tooltip.wm_overrideredirect(
                True
            )

            self.hover_text = tk.Label(
                self.tooltip,
                background="#ffffe0",
                foreground="#222",
                relief="solid",
                borderwidth=1,
                justify="left",
                padx=8,
                pady=6,
                font=(
                    "TkDefaultFont",
                    9,
                ),
            )

            self.hover_text.pack()

        if point["kind"] == "highlight":
            title = "Highlight"
        else:
            title = "Level"

        text = (
            f"{title}: {point['series']}\n"
            f"Time: {point['bucket']}\n"
            f"Count: {point['count']:,}"
        )

        self.hover_text.configure(
            text=text
        )

        root_x = (
            self.winfo_rootx()
            + x
            + 15
        )

        root_y = (
            self.winfo_rooty()
            + y
            + 15
        )

        self.tooltip.geometry(
            f"+{root_x}+{root_y}"
        )

        self.tooltip.deiconify()

    def hide_tooltip(self, event=None):
        if self.tooltip is not None:
            self.tooltip.withdraw()

    # =================================================================
    # Drawing
    # =================================================================

    def draw(self):
        self.canvas.delete("all")

        self.hover_items.clear()
        self.hide_tooltip()

        highlights = []

        if self.app:
            highlights = [
                rule
                for rule in self.app.highlights.rules
                if rule.get("enabled")
            ]

        data = ChartData(
            self.rows,
            highlights=highlights,
            filters=(
                self.app.filters
                if self.app
                else None
            ),
        ).build()

        if not data:
            self.graph_width = max(
                self.winfo_width(),
                1200,
            )

            self.graph_height = max(
                self.winfo_height(),
                700,
            )

            self.canvas.configure(
                scrollregion=(
                    0,
                    0,
                    self.graph_width,
                    self.graph_height,
                )
            )

            self.message(
                "No timestamp data"
            )

            return

        buckets = list(data)

        series = {}

        for values in data.values():
            for key in values:
                series[key] = True

        series = list(series)

        maximum = max(
            (
                count
                for values in data.values()
                for count in values.values()
            ),
            default=1,
        )

        visible_width = max(
            self.winfo_width(),
            800,
        )

        visible_height = max(
            self.winfo_height(),
            500,
        )

        base_width = max(
            visible_width,
            100 + len(buckets) * 12,
        )

        base_height = max(
            visible_height,
            600,
        )

        self.graph_width = int(
            base_width * self.zoom
        )

        self.graph_height = int(
            base_height * self.zoom
        )

        self.canvas.configure(
            scrollregion=(
                0,
                0,
                self.graph_width,
                self.graph_height,
            )
        )

        left = 100 * self.zoom

        right = max(
            left + 50,
            self.graph_width
            - 60 * self.zoom,
        )

        top = 80 * self.zoom

        bottom = max(
            top + 50,
            self.graph_height
            - 100 * self.zoom,
        )

        self.draw_grid(
            left,
            right,
            top,
            bottom,
            maximum,
        )

        for key in series:
            self.draw_series(
                data,
                buckets,
                key,
                left,
                right,
                top,
                bottom,
                maximum,
            )

        self.draw_labels(
            buckets,
            left,
            right,
            bottom,
        )

        self.draw_legend(
            series,
            left,
            top,
        )

        self.draw_title(
            bool(highlights)
        )

        self.canvas.create_text(
            self.graph_width - 15,
            15,
            anchor="ne",
            text=f"Zoom: {self.zoom:.2f}x",
            fill="#777",
        )

        self.canvas.create_text(
            15,
            self.graph_height - 15,
            anchor="sw",
            text=(
                "Ctrl + mouse wheel: zoom   |   "
                "Mouse wheel: scroll   |   "
                "Double-click: reset zoom"
            ),
            fill="#888",
        )

    # =================================================================
    # Geometry
    # =================================================================

    @staticmethod
    def point(
        index,
        count,
        value,
        left,
        right,
        top,
        bottom,
        maximum,
    ):
        x = (
            left
            if count <= 1
            else (
                left
                + index * (right - left)
                / (count - 1)
            )
        )

        y = bottom - (
            value
            / maximum
            * (bottom - top)
        )

        return x, y

    # =================================================================
    # Series
    # =================================================================

    def draw_series(
        self,
        data,
        buckets,
        key,
        left,
        right,
        top,
        bottom,
        maximum,
    ):
        points = [
            self.point(
                i,
                len(buckets),
                data[bucket].get(key, 0),
                left,
                right,
                top,
                bottom,
                maximum,
            )
            for i, bucket in enumerate(buckets)
        ]

        color = key[3]

        line_width = max(
            1,
            int(3 * self.zoom),
        )

        radius = max(
            3,
            int(5 * self.zoom),
        )

        if len(points) > 1:
            coords = [
                value
                for point in points
                for value in point
            ]

            self.canvas.create_line(
                *coords,
                fill=color,
                width=line_width,
            )

        for i, (x, y) in enumerate(points):
            count = data[buckets[i]].get(
                key,
                0,
            )

            item = self.canvas.create_oval(
                x - radius,
                y - radius,
                x + radius,
                y + radius,
                fill=color,
                outline=color,
                tags=("graph_point",),
            )

            self.hover_items.append({
                "item": item,
                "x": x,
                "y": y,
                "bucket": buckets[i],
                "series": key[2],
                "kind": key[0],
                "count": count,
                "color": color,
            })

    # =================================================================
    # Grid
    # =================================================================

    def draw_grid(
        self,
        left,
        right,
        top,
        bottom,
        maximum,
    ):
        for i in range(6):
            y = bottom - (
                i * (bottom - top) / 5
            )

            self.canvas.create_line(
                left,
                y,
                right,
                y,
                fill="#e5e5e5",
            )

            self.canvas.create_text(
                left - 10 * self.zoom,
                y,
                text=str(
                    int(maximum * i / 5)
                ),
                anchor="e",
                fill="#666",
            )

        self.canvas.create_line(
            left,
            top,
            left,
            bottom,
            fill="#999",
        )

        self.canvas.create_line(
            left,
            bottom,
            right,
            bottom,
            fill="#999",
        )

    # =================================================================
    # Labels
    # =================================================================

    def draw_labels(
        self,
        buckets,
        left,
        right,
        bottom,
    ):
        count = len(buckets)

        if not count:
            return

        step = max(
            1,
            int(
                count
                / max(
                    5,
                    10 * self.zoom,
                )
            ),
        )

        for i in range(
            0,
            count,
            step,
        ):
            x, _ = self.point(
                i,
                count,
                0,
                left,
                right,
                0,
                bottom,
                1,
            )

            self.canvas.create_text(
                x,
                bottom + 15 * self.zoom,
                text=buckets[i],
                anchor="n",
                angle=45,
                fill="#666",
            )

    # =================================================================
    # Legend
    # =================================================================

    def draw_legend(
        self,
        series,
        left,
        top,
    ):
        x = left
        y = top - 40 * self.zoom

        for key in series:
            color = key[3]
            label = key[2]

            if len(label) > 35:
                label = (
                    label[:32]
                    + "..."
                )

            self.canvas.create_line(
                x,
                y,
                x + 18 * self.zoom,
                y,
                fill=color,
                width=max(
                    1,
                    int(4 * self.zoom),
                ),
            )

            self.canvas.create_text(
                x + 24 * self.zoom,
                y,
                text=label,
                anchor="w",
                fill="#444",
                font=(
                    "TkDefaultFont",
                    max(
                        8,
                        int(9 * self.zoom),
                    ),
                ),
            )

            x += max(
                100 * self.zoom,
                len(label)
                * 7
                * self.zoom
                + 45 * self.zoom,
            )

            if x > (
                self.graph_width
                - 200 * self.zoom
            ):
                x = left
                y += 20 * self.zoom

    # =================================================================
    # Title
    # =================================================================

    def draw_title(
        self,
        highlighted=False,
    ):
        title = (
            "Log activity with highlights"
            if highlighted
            else "Log activity over time"
        )

        self.canvas.create_text(
            20 * self.zoom,
            20 * self.zoom,
            anchor="w",
            text=title,
            fill="#222",
            font=(
                "TkDefaultFont",
                max(
                    10,
                    int(13 * self.zoom),
                ),
                "bold",
            ),
        )

    # =================================================================
    # Empty Graph
    # =================================================================

    def message(self, text):
        self.canvas.create_text(
            self.graph_width / 2,
            self.graph_height / 2,
            text=text,
            fill="#777",
            font=(
                "TkDefaultFont",
                14,
            ),
        )


# =====================================================================
# Highlights
# =====================================================================

class HighlightManager:
    def __init__(self, app):
        self.app = app
        self.rules = []
        self.counter = 0

    def add(self, expression):
        selected = colorchooser.askcolor(
            title="Highlight color",
            initialcolor="#fff59d",
            parent=self.app.root,
        )

        if not selected or not selected[1]:
            return

        self.counter += 1

        rule = {
            "expression": expression,
            "color": selected[1],
            "enabled": True,
            "tag": f"highlight_{self.counter}",
        }

        self.app.log_text.tag_configure(
            rule["tag"],
            background=rule["color"],
            foreground=self.contrast(
                rule["color"]
            ),
        )

        self.rules.append(rule)

        self.app.add_highlight_item(rule)
        self.app.refresh()

    def remove(self, rule):
        if rule in self.rules:
            self.rules.remove(rule)

    def clear(self):
        self.rules.clear()

    def apply(self, line, text):
        for rule in self.rules:
            if not rule["enabled"]:
                continue

            try:
                ast = self.app.filters.parse(
                    rule["expression"]
                )
            except Exception:
                continue

            for condition in self.conditions(ast):
                pattern = condition[3]

                if not pattern:
                    continue

                regex = self.regex(pattern)

                if not regex:
                    continue

                for match in regex.finditer(text):
                    if match.start() == match.end():
                        continue

                    self.app.log_text.tag_add(
                        rule["tag"],
                        f"{line}.0 + {match.start()} chars",
                        f"{line}.0 + {match.end()} chars",
                    )

    def conditions(self, node):
        if node is None:
            return []

        if node[0] == "COND":
            return [node]

        return (
            self.conditions(node[1])
            + self.conditions(node[2])
        )

    @staticmethod
    def regex(pattern):
        parts = []

        for char in str(pattern):
            if char == "*":
                parts.append(".*")
            elif char == "?":
                parts.append(".")
            else:
                parts.append(re.escape(char))

        try:
            return re.compile(
                "".join(parts),
                re.I,
            )
        except re.error:
            return None

    @staticmethod
    def contrast(color):
        try:
            color = color.lstrip("#")

            r = int(color[0:2], 16)
            g = int(color[2:4], 16)
            b = int(color[4:6], 16)

            brightness = (
                0.299 * r
                + 0.587 * g
                + 0.114 * b
            )

            return (
                "#000000"
                if brightness > 150
                else "#ffffff"
            )

        except Exception:
            return "#ffffff"


# =====================================================================
# Source Manager
# =====================================================================

class SourceManager:
    def __init__(self, app):
        self.app = app
        self.reader = SourceReader()
        self.sources = []
        self.parsers = {}
        self.positions = {}

    def add(self, sources, parser_name):
        for source in sources:
            if source in self.sources:
                continue

            self.sources.append(source)
            self.parsers[source] = parser_name

            self.app.source_tree.insert(
                "",
                END,
                values=(source, parser_name),
            )

        if sources:
            self.load(sources)

    def remove_all(self):
        self.sources.clear()
        self.parsers.clear()
        self.positions.clear()

        for item in self.app.source_tree.get_children():
            self.app.source_tree.delete(item)


    def load(self, sources):
        def worker():
            total = 0

            for source in sources:
                try:
                    parser = self.app.parser_registry.get(
                        self.parsers.get(
                            source,
                            "Auto Detect",
                        )
                    )

                    batch = []
                    lines = self.reader.lines(source)

                    if callable(
                        getattr(parser, "parse_lines", None)
                    ):
                        rows = parser.parse_lines(
                            lines,
                            source,
                        )
                    else:
                        rows = (
                            parser.parse(line, source)
                            for line in lines
                        )

                    for row in rows:
                        if not row:
                            continue

                        batch.append(row)

                        if len(batch) >= 5000:
                            self.app.db.insert(batch)
                            total += len(batch)
                            batch.clear()

                    self.app.db.insert(batch)
                    total += len(batch)

                    self.save_position(source)

                except Exception as exc:
                    self.app.error(
                        "Load Error",
                        f"{source}\n\n"
                        f"Parser: "
                        f"{self.parsers.get(source)}\n\n"
                        f"{exc}",
                    )

            self.app.root.after(
                0,
                lambda: self.app.loaded(total),
            )

        self.app.status.set(
            f"Loading {len(sources)} source(s)..."
        )

        threading.Thread(
            target=worker,
            daemon=True,
        ).start()

    def save_position(self, source):
        if source.endswith(COMPRESSED):
            return

        try:
            self.positions[source] = os.path.getsize(source)
        except OSError:
            pass

    def tail(self):
        while self.app.live_tail:
            added = 0

            for source in self.sources:
                if source.endswith(COMPRESSED):
                    continue

                try:
                    size = os.path.getsize(source)

                    position = self.positions.get(
                        source,
                        0,
                    )

                    if size < position:
                        position = 0

                    if size == position:
                        continue

                    parser = self.app.parser_registry.get(
                        self.parsers.get(
                            source,
                            "Auto Detect",
                        )
                    )

                    rows = []

                    with open(
                        source,
                        encoding="utf-8",
                        errors="replace",
                    ) as file:
                        file.seek(position)

                        for line in file:
                            row = parser.parse(
                                line,
                                source,
                            )

                            if row:
                                rows.append(row)

                        self.positions[source] = file.tell()

                    self.app.db.insert(rows)
                    added += len(rows)

                except Exception:
                    continue

            if added:
                self.app.root.after(
                    0,
                    self.app.refresh,
                )

            time.sleep(1)


# =====================================================================
# Parser Dialog
# =====================================================================

class ParserDialog:
    def __init__(self, app):
        self.app = app

    def show(self):
        dialog = tk.Toplevel(self.app.root)

        dialog.title("Select Parser")
        dialog.transient(self.app.root)
        dialog.grab_set()
        dialog.resizable(False, False)

        ttk.Label(
            dialog,
            text="Select parser for this import:",
            font=(
                "TkDefaultFont",
                11,
                "bold",
            ),
        ).pack(
            anchor="w",
            padx=18,
            pady=(18, 8),
        )

        ttk.Label(
            dialog,
            text=(
                "The selected parser will be used "
                "for every source in this import."
            ),
            foreground="#666",
        ).pack(
            anchor="w",
            padx=18,
            pady=(0, 12),
        )

        value = StringVar(value="Auto Detect")

        combo = ttk.Combobox(
            dialog,
            textvariable=value,
            values=self.app.parser_registry.names(),
            state="readonly",
            width=42,
        )

        combo.pack(fill="x", padx=18)

        result = []

        def accept():
            result.append(value.get())
            dialog.destroy()

        buttons = ttk.Frame(dialog)

        buttons.pack(
            fill="x",
            padx=18,
            pady=20,
        )

        ttk.Button(
            buttons,
            text="Cancel",
            command=dialog.destroy,
        ).pack(side="right")

        ttk.Button(
            buttons,
            text="Import",
            command=accept,
        ).pack(
            side="right",
            padx=6,
        )

        combo.focus_set()

        dialog.bind(
            "<Return>",
            lambda _: accept(),
        )

        dialog.bind(
            "<Escape>",
            lambda _: dialog.destroy(),
        )

        self.app.root.wait_window(dialog)

        return result[0] if result else None


# =====================================================================
# Main Application
# =====================================================================

class LogP:
    def __init__(self, root, sources=None):
        self.root = root

        self.root.title("LogP - Log Analyzer")
        self.root.geometry("1600x900")
        self.root.minsize(1000, 600)

        self.db = Database()
        self.parser_registry = ParserRegistry()
        self.filters = FilterEngine()
        self.highlights = HighlightManager(self)
        self.sources = SourceManager(self)

        self.live_tail = True
        self.tail_thread = None

        self.filter_text = StringVar()
        self.sql_text = StringVar()
        self.sql_params = []

        self.status = StringVar(value="Ready")
        self.highlight_status = StringVar(
            value="No highlights"
        )

        self.was_clean = CLEAN_FILE.exists()

        if self.was_clean:
            try:
                CLEAN_FILE.unlink()
            except OSError:
                pass
        else:
            self.root.after(
                200,
                lambda: messagebox.showwarning(
                    "Unclean Shutdown",
                    "The program wasn't shut down cleanly "
                    "the last time it was running.",
                    parent=self.root,
                ),
            )

        self.build_ui()

        if sources:
            self.sources.add(
                sources,
                "Auto Detect",
            )

        self.root.protocol(
            "WM_DELETE_WINDOW",
            self.close,
        )

        self.start_tail()

    def remove_all_sources(self):
        if not self.sources.sources:
            return

        if not messagebox.askyesno(
            "Remove All Sources",
            "Remove all sources from the current session?",
            parent=self.root,
        ):
            return

        self.sources.remove_all()

        self.status.set(
            "All sources removed"
        )

        self.refresh()

    # =================================================================
    # UI
    # =================================================================

    def build_ui(self):
        self.build_menu()

        main = ttk.PanedWindow(
            self.root,
            orient="horizontal",
        )

        main.pack(
            fill="both",
            expand=True,
            padx=5,
            pady=5,
        )

        self.sidebar = ttk.Frame(
            main,
            width=300,
        )

        main.add(
            self.sidebar,
            weight=0,
        )

        right = ttk.Frame(main)

        main.add(
            right,
            weight=1,
        )

        self.build_sidebar()
        self.build_toolbar(right)

        self.tabs = ttk.Notebook(right)
        self.tabs.pack(
            fill="both",
            expand=True,
        )

        self.logs_tab = ttk.Frame(self.tabs)
        self.graph_tab = ttk.Frame(self.tabs)
        self.sql_tab = ttk.Frame(self.tabs)
        self.sources_tab = ttk.Frame(self.tabs)

        self.tabs.add(
            self.logs_tab,
            text="Logs",
        )

        self.tabs.add(
            self.graph_tab,
            text="Graph",
        )

        self.tabs.add(
            self.sql_tab,
            text="SQL",
        )

        self.tabs.add(
            self.sources_tab,
            text="Sources",
        )

        self.build_logs()

        self.graph = LineGraph(
            self.graph_tab,
            app=self,
        )

        self.graph.pack(
            fill="both",
            expand=True,
        )

        self.build_sql()
        self.build_sources()

        ttk.Label(
            self.root,
            textvariable=self.status,
            relief="sunken",
            anchor="w",
        ).pack(fill="x")

    # =================================================================
    # Menu
    # =================================================================

    def build_menu(self):
        menu = Menu(self.root)

        file_menu = Menu(
            menu,
            tearoff=False,
        )

        file_menu.add_command(
            label="Open Files",
            command=self.open_files,
        )

        file_menu.add_command(
            label="Open Directory",
            command=self.open_directory,
        )

        file_menu.add_separator()

        file_menu.add_command(
            label="Import CSV",
            command=self.import_csv,
        )

        file_menu.add_command(
            label="Export CSV",
            command=self.export_csv,
        )

        file_menu.add_separator()

        file_menu.add_command(
            label="Clear Database",
            command=self.clear_database,
        )

        file_menu.add_separator()

        file_menu.add_command(
            label="Exit",
            command=self.close,
        )

        menu.add_cascade(
            label="File",
            menu=file_menu,
        )

        view_menu = Menu(
            menu,
            tearoff=False,
        )

        view_menu.add_command(
            label="Refresh",
            command=self.refresh,
        )

        view_menu.add_command(
            label="Clear Filter",
            command=self.clear_filter,
        )

        menu.add_cascade(
            label="View",
            menu=view_menu,
        )

        tools_menu = Menu(
            menu,
            tearoff=False,
        )

        tools_menu.add_command(
            label="Reload Sources",
            command=self.reload,
        )

        tools_menu.add_command(
            label="Remove All Sources",
            command=self.remove_all_sources,
        )

        tools_menu.add_separator()

        tools_menu.add_command(
            label="Start / Stop Live Tail",
            command=self.toggle_tail,
        )


        tools_menu.add_command(
            label="Add Highlight From Filter",
            command=self.add_highlight,
        )

        tools_menu.add_command(
            label="Execute Generated SQL",
            command=self.execute_sql,
        )

        menu.add_cascade(
            label="Tools",
            menu=tools_menu,
        )

        self.root.config(menu=menu)

    # =================================================================
    # Sidebar
    # =================================================================

    def build_sidebar(self):
        header = ttk.Frame(self.sidebar)

        header.pack(
            fill="x",
            padx=6,
            pady=6,
        )

        ttk.Label(
            header,
            text="Highlights",
            font=(
                "TkDefaultFont",
                11,
                "bold",
            ),
        ).pack(side="left")

        ttk.Button(
            header,
            text="+",
            width=3,
            command=self.add_highlight,
        ).pack(side="right")

        ttk.Button(
            header,
            text="Clear",
            command=self.clear_highlights,
        ).pack(
            side="right",
            padx=3,
        )

        ttk.Label(
            self.sidebar,
            text=(
                "Click On to enable/disable.\n"
                "Double-click to edit.\n"
                "Delete removes a rule."
            ),
            foreground="#666",
        ).pack(
            anchor="w",
            padx=8,
            pady=(0, 8),
        )

        frame = ttk.Frame(self.sidebar)

        frame.pack(
            fill="both",
            expand=True,
            padx=6,
        )

        self.highlight_tree = ttk.Treeview(
            frame,
            columns=("enabled", "filter"),
            show="tree headings",
            selectmode="browse",
        )

        self.highlight_tree.heading(
            "#0",
            text="Color",
        )

        self.highlight_tree.heading(
            "enabled",
            text="On",
        )

        self.highlight_tree.heading(
            "filter",
            text="Filter",
        )

        self.highlight_tree.column(
            "#0",
            width=50,
            stretch=False,
        )

        self.highlight_tree.column(
            "enabled",
            width=40,
            stretch=False,
        )

        self.highlight_tree.column(
            "filter",
            width=190,
        )

        scroll = ttk.Scrollbar(
            frame,
            orient="vertical",
            command=self.highlight_tree.yview,
        )

        self.highlight_tree.configure(
            yscrollcommand=scroll.set
        )

        self.highlight_tree.pack(
            side="left",
            fill="both",
            expand=True,
        )

        scroll.pack(
            side="right",
            fill="y",
        )

        self.highlight_tree.bind(
            "<Button-1>",
            self.highlight_click,
        )

        self.highlight_tree.bind(
            "<Double-1>",
            self.edit_highlight,
        )

        self.highlight_tree.bind(
            "<Delete>",
            self.delete_highlight,
        )

        help_frame = ttk.LabelFrame(
            self.sidebar,
            text="Filter syntax",
        )

        help_frame.pack(
            fill="x",
            padx=6,
            pady=6,
        )

        ttk.Label(
            help_frame,
            text=(
                "error\n"
                "error AND timeout\n"
                "error OR warning\n"
                "(error OR warning) AND db\n"
                "level=ERROR\n"
                "message=*timeout*\n"
                "source=*server*\n"
                "level!=INFO"
            ),
            justify="left",
        ).pack(
            anchor="w",
            padx=8,
            pady=8,
        )

    # =================================================================
    # Toolbar
    # =================================================================

    def build_toolbar(self, parent):
        toolbar = ttk.Frame(parent)

        toolbar.pack(
            fill="x",
            padx=4,
            pady=5,
        )

        ttk.Label(
            toolbar,
            text="Filter:",
        ).pack(side="left")

        self.filter_entry = ttk.Entry(
            toolbar,
            textvariable=self.filter_text,
            width=65,
        )

        self.filter_entry.pack(
            side="left",
            padx=6,
            fill="x",
            expand=True,
        )

        self.filter_entry.bind(
            "<Return>",
            lambda _: self.refresh(),
        )

        ttk.Button(
            toolbar,
            text="Filter",
            command=self.refresh,
        ).pack(
            side="left",
            padx=3,
        )

        ttk.Button(
            toolbar,
            text="Clear",
            command=self.clear_filter,
        ).pack(
            side="left",
            padx=3,
        )

        ttk.Button(
            toolbar,
            text="Mark Highlight",
            command=self.add_highlight,
        ).pack(
            side="left",
            padx=(10, 3),
        )

        ttk.Label(
            toolbar,
            textvariable=self.highlight_status,
        ).pack(
            side="left",
            padx=8,
        )

    # =================================================================
    # Logs
    # =================================================================

    def build_logs(self):
        body = ttk.Frame(self.logs_tab)

        body.pack(
            fill="both",
            expand=True,
        )

        self.log_text = tk.Text(
            body,
            wrap="none",
            undo=False,
            background="white",
            foreground="black",
            insertbackground="white",
            selectbackground="#444",
            font="TkFixedFont",
        )

        vertical = ttk.Scrollbar(
            body,
            orient="vertical",
            command=self.log_text.yview,
        )

        horizontal = ttk.Scrollbar(
            body,
            orient="horizontal",
            command=self.log_text.xview,
        )

        self.log_text.configure(
            yscrollcommand=vertical.set,
            xscrollcommand=horizontal.set,
        )

        self.log_text.grid(
            row=0,
            column=0,
            sticky="nsew",
        )

        vertical.grid(
            row=0,
            column=1,
            sticky="ns",
        )

        horizontal.grid(
            row=1,
            column=0,
            sticky="ew",
        )

        body.rowconfigure(
            0,
            weight=1,
        )

        body.columnconfigure(
            0,
            weight=1,
        )

        self.log_text.configure(
            state="disabled"
        )

    # =================================================================
    # SQL
    # =================================================================
    def build_sql(self):
        frame = ttk.Frame(self.sql_tab)

        frame.pack(
            fill="both",
            expand=True,
        )

        top = ttk.Frame(frame)

        top.pack(
            fill="x",
            padx=6,
            pady=6,
        )

        ttk.Label(
            top,
            text="SQL:",
        ).pack(side="left")

        ttk.Button(
            top,
            text="Execute",
            command=self.execute_sql,
        ).pack(side="right")

        self.sql_entry = ttk.Entry(
            top,
            textvariable=self.sql_text,
        )

        self.sql_entry.pack(
            side="left",
            fill="x",
            expand=True,
            padx=8,
        )

        self.sql_entry.bind(
            "<Return>",
            lambda _: self.execute_sql(),
        )

        self.sql_tree = ttk.Treeview(
            frame,
            columns=(
                "id",
                "timestamp",
                "level",
                "source",
                "message",
            ),
            show="headings",
        )

        for column in (
            "id",
            "timestamp",
            "level",
            "source",
            "message",
        ):
            self.sql_tree.heading(
                column,
                text=column,
            )

        self.sql_tree.column(
            "id",
            width=80,
            stretch=False,
        )

        self.sql_tree.column(
            "timestamp",
            width=180,
            stretch=False,
        )

        self.sql_tree.column(
            "level",
            width=100,
            stretch=False,
        )

        self.sql_tree.column(
            "source",
            width=350,
        )

        self.sql_tree.column(
            "message",
            width=600,
        )

        self.sql_tree.pack(
            fill="both",
            expand=True,
            padx=6,
            pady=6,
        )


    def execute_sql(self):
        sql = self.sql_text.get().strip()

        if not sql:
            return

        # Parameters belong to the SQL generated by the filter.
        # Once the user edits the SQL manually, placeholders may
        # no longer match those parameters.
        params = self.sql_params

        try:
            description, rows = self.db.query(
                sql,
                params,
            )

            if not description:
                self.status.set("SQL executed successfully")
                return

            columns = [
                column[0]
                for column in description
            ]

            self.sql_tree.configure(
                columns=columns,
                show="headings",
            )

            self.sql_tree.delete(
                *self.sql_tree.get_children()
            )

            for column in columns:
                self.sql_tree.heading(
                    column,
                    text=column,
                )

                self.sql_tree.column(
                    column,
                    width=160,
                    stretch=True,
                )

            for row in rows:
                self.sql_tree.insert(
                    "",
                    END,
                    values=[
                        row[column]
                        for column in columns
                    ],
                )

            self.status.set(
                f"SQL returned {len(rows)} rows"
            )

        except Exception as exc:
            messagebox.showerror(
                "SQL Error",
                str(exc),
                parent=self.root,
            )

    # =================================================================
    # Sources
    # =================================================================

    def build_sources(self):
        frame = ttk.Frame(self.sources_tab)

        frame.pack(
            fill="both",
            expand=True,
        )

        toolbar = ttk.Frame(frame)

        toolbar.pack(
            fill="x",
            padx=6,
            pady=6,
        )

        self.source_tree = ttk.Treeview(
            frame,
            columns=("source", "parser"),
            show="headings",
        )

        self.source_tree.heading(
            "source",
            text="Source",
        )

        self.source_tree.heading(
            "parser",
            text="Parser",
        )

        self.source_tree.column(
            "source",
            width=1000,
        )

        self.source_tree.column(
            "parser",
            width=220,
            stretch=False,
        )

        self.source_tree.pack(
            fill="both",
            expand=True,
            padx=6,
            pady=(0, 6),
        )

    # =================================================================
    # Filtering
    # =================================================================

    def build_sql_query(self, expression):
        where, params = self.filters.compile(
            expression
        )

        sql = """
            SELECT id, timestamp, level, source, message
            FROM logs
        """

        if where:
            sql += f" WHERE {where}"

        sql += """
            ORDER BY timestamp DESC, id DESC
            LIMIT 10000
        """

        return " ".join(sql.split()), params

    def refresh(self):
        expression = self.filter_text.get().strip()

        try:
            sql, params = self.build_sql_query(
                expression
            )

        except Exception as exc:
            self.status.set(
                f"Filter error: {exc}"
            )
            return

        self.sql_text.set(sql)
        self.sql_params = params

        try:
            _, rows = self.db.query(
                sql,
                params,
            )

            # Graph uses all logs rather than only
            # the currently filtered log rows.
            _, graph_rows = self.db.query("""
                SELECT id, timestamp, level, source, message
                FROM logs
                ORDER BY timestamp ASC, id ASC
                LIMIT 10000
            """)

        except Exception as exc:
            messagebox.showerror(
                "Query Error",
                str(exc),
            )
            return

        self.render_logs(rows)
        self.graph.update(graph_rows)
        self.update_highlight_status()

        self.status.set(
            f"{len(rows)} rows | filter: "
            f"{expression or '(all)'}"
        )

    # =================================================================
    # Log Rendering
    # =================================================================

    def render_logs(self, rows):
        self.log_text.configure(
            state="normal"
        )

        self.log_text.delete(
            "1.0",
            "end",
        )

        for row in rows:
            line = (
                f"{row['id']:>7}  "
                f"{str(row['timestamp'] or ''):<24}  "
                f"{str(row['level'] or ''):<9}  "
                f"{str(row['source'] or ''):<45}  "
                f"{row['message'] or ''}"
            )

            self.log_text.insert(
                "end",
                line + "\n",
            )

            line_no = int(
                self.log_text.index(
                    "end-1c"
                ).split(".")[0]
            ) - 1

            self.highlights.apply(
                line_no,
                line,
            )

        self.log_text.configure(
            state="disabled"
        )

    # =================================================================
    # Highlights
    # =================================================================

    def add_highlight(self):
        expression = self.filter_text.get().strip()

        if not expression:
            messagebox.showinfo(
                "Highlight",
                "Enter a filter first.",
            )

            self.filter_entry.focus_set()
            return

        try:
            self.filters.parse(expression)

        except Exception as exc:
            messagebox.showerror(
                "Invalid filter",
                str(exc),
            )
            return

        self.highlights.add(expression)

    def add_highlight_item(self, rule):
        item = self.highlight_tree.insert(
            "",
            END,
            text="●",
            values=(
                "☑",
                rule["expression"],
            ),
        )

        rule["tree_id"] = item

        self.highlight_tree.tag_configure(
            rule["tag"],
            foreground=rule["color"],
        )

        self.highlight_tree.item(
            item,
            tags=(rule["tag"],),
        )

    def find_highlight(self, tree_id):
        return next(
            (
                rule
                for rule in self.highlights.rules
                if rule.get("tree_id") == tree_id
            ),
            None,
        )

    def highlight_click(self, event):
        item = self.highlight_tree.identify_row(event.y)
        column = self.highlight_tree.identify_column(event.x)

        if not item or column != "#2":
            return

        rule = self.find_highlight(item)

        if not rule:
            return

        rule["enabled"] = not rule["enabled"]

        self.update_highlight_item(rule)
        self.refresh()

    def update_highlight_item(self, rule):
        self.highlight_tree.item(
            rule["tree_id"],
            values=(
                "☑" if rule["enabled"] else "☐",
                rule["expression"],
            ),
        )

    def edit_highlight(self, event=None):
        selected = self.highlight_tree.selection()

        if not selected:
            return

        rule = self.find_highlight(selected[0])

        if not rule:
            return

        expression = simpledialog.askstring(
            "Edit Highlight",
            "Highlight filter:",
            initialvalue=rule["expression"],
            parent=self.root,
        )

        if expression is None:
            return

        expression = expression.strip()

        try:
            self.filters.parse(expression)

        except Exception as exc:
            messagebox.showerror(
                "Invalid filter",
                str(exc),
            )
            return

        rule["expression"] = expression

        self.update_highlight_item(rule)
        self.refresh()

    def delete_highlight(self, event=None):
        selected = self.highlight_tree.selection()

        if not selected:
            return

        rule = self.find_highlight(selected[0])

        if not rule:
            return

        self.highlights.remove(rule)
        self.highlight_tree.delete(selected[0])
        self.refresh()

    def clear_highlights(self):
        if not self.highlights.rules:
            return

        if not messagebox.askyesno(
            "Clear Highlights",
            "Remove all highlight rules?",
            parent=self.root,
        ):
            return

        self.highlights.clear()

        for item in self.highlight_tree.get_children():
            self.highlight_tree.delete(item)

        self.refresh()

    def update_highlight_status(self):
        total = len(self.highlights.rules)

        if not total:
            self.highlight_status.set(
                "No highlights"
            )
            return

        enabled = sum(
            rule["enabled"]
            for rule in self.highlights.rules
        )

        self.highlight_status.set(
            f"{enabled}/{total} highlights active"
        )

    # =================================================================
    # File Opening
    # =================================================================

    def choose_parser(self):
        return ParserDialog(self).show()

    def open_files(self):
        files = filedialog.askopenfilenames(
            title="Open Log Files",
            filetypes=[
                (
                    "Log files",
                    "*.log *.txt *.out *.json "
                    "*.gz *.bz2 *.xz *.zip",
                ),
                (
                    "All files",
                    "*.*",
                ),
            ],
        )

        if not files:
            return

        parser = self.choose_parser()

        if parser:
            self.sources.add(files, parser)

    def open_directory(self):
        directory = filedialog.askdirectory(
            title="Open Log Directory"
        )

        if not directory:
            return

        files = [
            str(path)
            for path in Path(directory).rglob("*")
            if path.is_file()
        ]

        if not files:
            messagebox.showinfo(
                "Open Directory",
                "No files found.",
            )
            return

        parser = self.choose_parser()

        if parser:
            self.sources.add(files, parser)

    # =================================================================
    # CSV
    # =================================================================

    def export_csv(self):
        filename = filedialog.asksaveasfilename(
            title="Export CSV",
            defaultextension=".csv",
            filetypes=[
                ("CSV files", "*.csv")
            ],
        )

        if not filename:
            return

        try:
            _, rows = self.db.query("""
                SELECT id, timestamp, level, source, message
                FROM logs
                ORDER BY id
            """)

            columns = (
                "id",
                "timestamp",
                "level",
                "source",
                "message",
            )

            with open(
                filename,
                "w",
                newline="",
                encoding="utf-8",
            ) as file:
                writer = csv.writer(file)
                writer.writerow(columns)

                for row in rows:
                    writer.writerow(
                        [
                            row[column]
                            for column in columns
                        ]
                    )

            self.status.set(
                f"Exported {len(rows)} rows"
            )

        except Exception as exc:
            messagebox.showerror(
                "Export Error",
                str(exc),
            )

    def import_csv(self):
        filename = filedialog.askopenfilename(
            title="Import CSV",
            filetypes=[
                ("CSV files", "*.csv")
            ],
        )

        if not filename:
            return

        try:
            rows = []

            with open(
                filename,
                newline="",
                encoding="utf-8-sig",
            ) as file:
                reader = csv.DictReader(file)

                required = {
                    "id",
                    "timestamp",
                    "level",
                    "source",
                    "message",
                }

                if not required.issubset(
                    reader.fieldnames or []
                ):
                    raise ValueError(
                        "Invalid LogP CSV file.\n\n"
                        "Expected:\n"
                        "id,timestamp,level,source,message"
                    )

                for row in reader:
                    rows.append(
                        (
                            row["timestamp"] or None,
                            row["level"] or "INFO",
                            row["source"] or "",
                            row["message"] or "",
                        )
                    )

            self.db.insert(rows)
            self.refresh()

            self.status.set(
                f"Imported {len(rows)} rows"
            )

        except Exception as exc:
            messagebox.showerror(
                "Import Error",
                str(exc),
            )

    # =================================================================
    # Live Tail
    # =================================================================

    def start_tail(self):
        self.tail_thread = threading.Thread(
            target=self.sources.tail,
            daemon=True,
        )

        self.tail_thread.start()

        self.status.set(
            "Live tail enabled"
        )

    def toggle_tail(self):
        self.live_tail = not self.live_tail

        if self.live_tail:
            self.start_tail()
        else:
            self.status.set(
                "Live tail disabled"
            )

    # =================================================================
    # Database
    # =================================================================

    def clear_database(self):
        if not messagebox.askyesno(
            "Clear Database",
            "Delete all log records?",
            parent=self.root,
        ):
            return
        self.sources.remove_all()
        self.db.clear()
        self.refresh()

        self.status.set(
            "Database cleared"
        )

    # =================================================================
    # Reload
    # =================================================================

    def reload(self):
        self.parser_registry.reload()

        if self.sources.sources:
            self.sources.load(
                self.sources.sources
            )

        self.refresh()

    def loaded(self, count):
        self.status.set(
            f"Loaded {count} rows"
        )

        self.refresh()

    # =================================================================
    # Helpers
    # =================================================================

    def clear_filter(self):
        self.filter_text.set("")
        self.refresh()
        self.filter_entry.focus_set()

    def error(self, title, message):
        self.root.after(
            0,
            lambda: messagebox.showerror(
                title,
                message,
                parent=self.root,
            ),
        )

    # =================================================================
    # Close
    # =================================================================

    def close(self):
        self.live_tail = False

        # Mark clean shutdown only after the database
        # has successfully been closed.
        try:
            self.db.clear()
            self.db.close()

            CLEAN_FILE.touch()

        except Exception as exc:
            print(
                f"LogP: shutdown error: {exc}",
                file=sys.stderr,
            )

        finally:
            self.root.destroy()


# =====================================================================
# Main
# =====================================================================

def main():
    sources = []

    for arg in sys.argv[1:]:
        path = Path(arg)

        if path.is_dir():
            sources.extend(
                str(p)
                for p in path.rglob("*")
                if p.is_file()
            )

        elif path.is_file():
            sources.append(str(path))

    root = Tk()

    LogP(
        root,
        sources,
    )

    root.mainloop()


if __name__ == "__main__":
    main()
