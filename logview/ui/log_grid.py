# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The log grid with virtual scrolling (AG Grid "infinite row model").

How it works, in plain words
----------------------------
* The scrollbar spans all N matching rows, but the browser only holds about
  ten blocks of ``logic.BLOCK_SIZE`` rows (the grid forgets the rest).
* When the grid needs rows ``start..end`` its datasource (JavaScript below)
  sends the browser event ``logview_rows`` to the server with a request number.
  ``LogGrid.on_rows`` reads that slice from the database (off the event loop)
  and calls ``window.logview.resolve(...)`` in the browser, which hands the rows
  to the grid.  The request number lets the browser match answer and question.
* ``key`` identifies the current view (filter + order).  When either changes
  the key goes up and the grid gets a new datasource; an answer that belongs to
  an older key is dropped (the grid is told the request failed, and it is
  being thrown away anyway).
* The row count comes separately (``set_total``); until it is known the grid
  grows as you scroll.

Nothing here is tested with a real browser by the unit tests (they do not run
JavaScript); the Python side (``fetch_block`` and the state) is.
"""

import inspect
import json
import re

from nicegui import run, ui

from logview.core.bookmarks import attach_deltas, bookmark_key
from logview.core.highlight import resolve_row_highlights
from logview.services.session import MAX_OFFSET, MAX_PAGE_SIZE
from logview.ui import logic

EVENT_NAME = "logview_rows"
LOCATE_EVENT = "logview_locate"
CONTEXT_EVENT = "logview_ctx"
STAR_EVENT = "logview_star"
CONTEXT_COLUMNS = ("time", "level", "file", "message", "line")
FLASH_MS = 2000  # how long "Show in context" highlights the row
MAX_SELECTION = 1000  # characters of selected text taken from the browser
ROW_BUFFER = 10  # rows the grid draws above/below the visible ones (its default)
MAX_IN_FLIGHT = 2  # block reads at once per grid (the grid asks for 2 at most)

DENSITY_PRESETS = {"compact": 24, "normal": 30, "preview": 62}
"""The three fixed row heights (pixels).  Never a variable ``autoHeight``."""

DEFAULT_DENSITY = "normal"
MAX_JSON_COLUMNS = 8
"""At most this many promoted ``logs.extra`` fields become grid columns."""

_JSON_KEY = re.compile(r"^[A-Za-z0-9_@-]{1,64}$")
"""A safe JSON field name for an AG Grid ``field`` (no dots: they mean nesting)."""

BOOKMARK_COLUMN_WIDTH = 34
DELTA_COLUMN_WIDTH = 90
JSON_COLUMN_WIDTH = 160


# Browser side.  ``emitEvent`` and ``getElement`` come from NiceGUI.
_SCRIPT = """
window.logview = (() => {
  const lv = { key: 0, seq: 0, locateSeq: 0, pin: null, guard: 0, pending: new Map(), gridId: null, total: null };
  const api = () => { const el = getElement(lv.gridId); return el && el.api; };

  // The grid calls getRows(params) whenever it needs rows startRow..endRow.
  lv.makeDatasource = (gridId) => {
    lv.gridId = gridId;
    return {
      getRows(params) {
        const id = ++lv.seq;
        lv.pending.set(id, params);
        // a lost answer must not leave the grid waiting for ever
        setTimeout(() => lv.fail(id), 20000);
        const send = () => {
          try {
            emitEvent("%(event)s", { id, key: lv.key, start: params.startRow, end: params.endRow });
          } catch (e) {
            setTimeout(send, 20);  // page not fully mounted yet
          }
        };
        send();
      },
    };
  };

  // The server's answer to request id (rows, and the exact last row if known, else -1).
  lv.resolve = (id, key, rows, last) => {
    const p = lv.pending.get(id);
    if (!p) return;
    lv.pending.delete(id);
    if (key !== lv.key) { p.failCallback(); return; }
    p.successCallback(rows, last >= 0 ? last : undefined);
  };
  lv.fail = (id) => {
    const p = lv.pending.get(id);
    if (!p) return;
    lv.pending.delete(id);
    p.failCallback();
  };

  // Message cells are built from DOM nodes only: text from createTextNode,
  // highlights from <mark>.textContent.  No HTML string is ever parsed, so a
  // log line can never inject markup, whatever it contains.
  const HEX = /^#[0-9a-fA-F]{6}$/;
  lv.contrast = (bg) => {
    if (typeof bg !== "string" || !HEX.test(bg)) return "#ffffff";
    const r = parseInt(bg.slice(1, 3), 16);
    const g = parseInt(bg.slice(3, 5), 16);
    const b = parseInt(bg.slice(5, 7), 16);
    return (0.299 * r + 0.587 * g + 0.114 * b) > 150 ? "#000000" : "#ffffff";
  };
  lv.renderMessage = (params) => {
    const value = params && params.value != null ? params.value : "";
    const text = String(value);
    const data = params && params.data;
    const spans = data && Array.isArray(data.hl_spans) ? data.hl_spans : [];

    if (!spans.length) return document.createTextNode(text);

    // Server indices are character (code point) offsets; JS slicing uses
    // UTF-16 units, so the text is split by code point to keep emoji and
    // other astral characters aligned.
    const chars = Array.from(text);
    const total = chars.length;
    const box = document.createElement("span");
    let at = 0;

    for (let i = 0; i < spans.length; i++) {
      const span = spans[i];
      if (!Array.isArray(span) || span.length < 3) continue;
      const start = Number(span[0]);
      const end = Number(span[1]);
      const bg = span[2];

      if (!Number.isFinite(start) || !Number.isFinite(end)) continue;
      if (end <= start || start < at || end > total) continue;
      if (typeof bg !== "string" || !HEX.test(bg)) continue;

      if (start > at) {
        box.appendChild(document.createTextNode(chars.slice(at, start).join("")));
      }

      const mark = document.createElement("mark");
      mark.textContent = chars.slice(start, end).join("");
      mark.style.backgroundColor = bg;
      mark.style.color = (typeof span[3] === "string" && HEX.test(span[3]))
        ? span[3]
        : lv.contrast(bg);
      if (span[4]) mark.className = "lv-find-mark";
      box.appendChild(mark);
      at = end;
    }

    if (at < total) {
      box.appendChild(document.createTextNode(chars.slice(at).join("")));
    }
    return box;
  };

  // The bookmark star cell: a DOM node only, so log text never becomes HTML.
  lv.renderStar = (params) => {
    const on = !!(params && params.data && params.data.bookmarked);
    const star = document.createElement("span");
    star.textContent = on ? "★" : "☆";
    star.className = "lv-star " + (on ? "lv-star-on" : "lv-star-off");
    star.title = on ? "Remove bookmark" : "Bookmark this row";
    return star;
  };

  // Δt cells: gaps of five seconds or more get an amber accent.
  lv.deltaStyle = (p) => {
    const value = p && p.data ? Number(p.data.delta_ms) : NaN;
    if (!Number.isFinite(value) || value < %(delta_accent)d) return undefined;
    return { color: "#d97706", fontWeight: "600" };
  };

  // Every scroll made by this script goes through go(), so a scroll that
  // is not ours (the user's wheel, bar or keys) can be told apart.
  lv.go = (a, index, position) => {
    lv.guard = Date.now() + 500;
    a.ensureIndexVisible(Math.max(0, index), position || "top");
  };
  lv.listen = (a) => {
    if (a.__lvListening) return;
    a.__lvListening = true;
    a.addEventListener("bodyScroll", (e) => {
      if (e.direction === "vertical" && Date.now() > lv.guard) lv.pin = null;
    });
  };

  // New filter or order: throw the cache away and start at the top.
  lv.reset = (gridId, key) => {
    lv.key = key; lv.gridId = gridId; lv.total = null; lv.pending.clear(); lv.pin = null;
    const a = api(); if (!a) return;
    a.setGridOption("datasource", lv.makeDatasource(gridId));
    lv.go(a, 0);
  };

  // The row count is known or changed.  Rows are re-read and the view stays
  // where it is.  Rows may have arrived before or after the visible ones, in
  // any order (e.g. when several files load), so the server is asked where
  // the visible row is now - or, after a jump to a time, where that time is
  // now (the "pin", kept until the user scrolls).  Until the answer comes the
  // same row *number* is kept, so the view does not jump.
  lv.setTotal = (gridId, total, desc) => {
    lv.gridId = gridId;
    const a = api(); if (!a) return;
    const old = lv.total; lv.total = total;
    if (old === total) return;
    // getFirstDisplayedRowIndex() includes the grid's row buffer (rows drawn
    // above the visible ones), so the first row you can see is `buffer` later
    let first = a.getFirstDisplayedRowIndex();
    if (first > 0) first = Math.min(first + %(buffer)d, total - 1);
    const node = first > 0 ? a.getDisplayedRowAtIndex(first) : null;
    const anchor = node && node.data ? { id: node.data.id, time: node.data.time } : null;
    a.setRowCount(total, true);
    if (old !== null) a.refreshInfiniteCache();
    if (first > 0) {
      lv.go(a, Math.min(first, total - 1));
      const ask = lv.pin ? { pin: lv.pin } : (anchor && anchor.time ? { id: anchor.id, time: anchor.time } : null);
      if (ask) {
        const seq = ++lv.locateSeq;
        try { emitEvent("%(locate)s", Object.assign({ key: lv.key, seq }, ask)); } catch (e) {}
      }
    }
  };

  // The server's answer: the remembered row (or the pinned time) is now at `index`.
  lv.relocate = (key, seq, index) => {
    if (key !== lv.key || seq !== lv.locateSeq) return;  // a newer view or request
    const a = api(); if (!a) return;
    const seen = a.getFirstDisplayedRowIndex();
    if ((seen > 0 ? seen + %(buffer)d : 0) !== index) lv.go(a, Math.min(index, a.getDisplayedRowCount() - 1));
  };

  // Right click on a cell: tell the server which row, which column and what
  // text the user had selected.  Only data, no HTML.
  lv.context = (p) => {
    try {
      if (!p || !p.data || !p.colDef) return;
      const sel = window.getSelection ? String(window.getSelection()) : "";
      emitEvent("%(ctx)s", { id: p.data.id, col: p.colDef.field, sel: sel.slice(0, %(maxsel)d) });
    } catch (e) {}
  };

  // Brief highlight of one row (Show in context): ~2 s.  Rows that are drawn
  // later (the block is still loading) pick it up from the row class rule.
  lv.flashId = null;
  lv.flash = (gridId, id) => {
    lv.gridId = gridId; lv.flashId = id;
    const a = api(); if (a) a.redrawRows();
    setTimeout(() => {
      if (lv.flashId !== id) return;
      lv.flashId = null;
      const b = api(); if (b) b.redrawRows();
    }, %(flash)d);
  };

  // The selected row lives here, not in the row data: a block that was
  // evicted comes back with the same row id, so its styling returns too.
  lv.selectedId = null;
  lv.select = (gridId, id) => {
    lv.gridId = gridId; lv.selectedId = id;
    const a = api(); if (a) a.redrawRows();
  };
  lv.pick = (p) => {
    if (!p || !p.data) return;
    // Clicking the star toggles the bookmark; the server does the work and
    // re-reads the blocks so the star flips everywhere.
    if (p.colDef && (p.colDef.field === "bookmarked" || p.colDef.colId === "bookmarked")) {
      try { emitEvent("%(star)s", { id: p.data.id }); } catch (e) {}
      return;
    }
    lv.selectedId = p.data.id;
    const a = api(); if (a) a.redrawRows();
  };

  // Column changes (Δt / promoted JSON fields) are applied in place: the AG
  // Grid element and its row cache are never re-created.
  lv.fixColumns = (defs) => defs.map((definition) => {
    const out = Object.assign({}, definition);
    const renderer = out.__renderer;
    const style = out.__style;
    const tooltip = out.__tooltip;
    delete out.__renderer; delete out.__style; delete out.__tooltip;
    if (renderer === "message") out.cellRenderer = lv.renderMessage;
    if (renderer === "star") out.cellRenderer = lv.renderStar;
    if (style === "level") out.cellStyle = (%(level_style)s);
    if (style === "file") out.cellStyle = (%(file_style)s);
    if (style === "delta") out.cellStyle = lv.deltaStyle;
    if (tooltip === "message") out.tooltipValueGetter = (p) => (p.data ? (p.data.tip || p.data.message) : undefined);
    if (tooltip === "delta") out.tooltipValueGetter = (p) => (p.data && p.data.delta_ms != null ? p.data.delta_ms + " ms" : undefined);
    return out;
  });
  lv.setColumns = (gridId, defs) => {
    lv.gridId = gridId;
    const a = api(); if (!a) return;
    a.setGridOption("columnDefs", lv.fixColumns(defs));
  };

  // Fixed density presets: one row height and a CSS class for the wrap
  // preview.  Never autoHeight: infinite scrolling must keep its row model.
  lv.setDensity = (gridId, px, preview) => {
    lv.gridId = gridId;
    const el = getElement(gridId);
    if (el && el.$el && el.$el.classList) {
      el.$el.classList.toggle("lv-grid-preview", !!preview);
    }
    const a = api(); if (!a) return;
    a.setGridOption("rowHeight", px);
    if (a.resetRowHeights) a.resetRowHeights();
  };

  lv.refresh = (gridId) => { lv.gridId = gridId; const a = api(); if (a) a.refreshInfiniteCache(); };
  // Highlights changed: re-read the cached blocks in place.  The key and the
  // scroll position stay as they are.
  lv.refreshHighlights = (gridId) => {
    lv.gridId = gridId;
    const a = api(); if (a) a.refreshInfiniteCache();
  };
  // Jump to row `index` (the row at the time `pin`).  The server found that
  // row in the database, so it exists even if the grid's row count is behind
  // (a load is running, or the count is unknown): the grid is told about it
  // first.  The real total replaces this when the count arrives.
  lv.jump = (gridId, index, pin) => {
    lv.gridId = gridId;
    const a = api(); if (!a) return;
    lv.listen(a);
    if (index >= a.getDisplayedRowCount()) {
      a.setRowCount(index + 1, false);
      if (lv.total !== null) lv.total = Math.max(lv.total, index + 1);
    }
    const n = a.getDisplayedRowCount();
    if (n > 0) lv.go(a, Math.min(index, n - 1));
    lv.pin = pin || null;
  };
  lv.top = (gridId) => { lv.gridId = gridId; lv.pin = null; const a = api(); if (a) lv.go(a, 0); };
  lv.bottom = (gridId) => {
    lv.gridId = gridId; lv.pin = null;
    const a = api(); if (!a) return;
    const n = a.getDisplayedRowCount();
    if (n > 0) lv.go(a, n - 1, "bottom");
  };
  return lv;
})();
""" % {
    "event": EVENT_NAME,
    "locate": LOCATE_EVENT,
    "buffer": ROW_BUFFER,
    "ctx": CONTEXT_EVENT,
    "star": STAR_EVENT,
    "delta_accent": 5000,
    "level_style": logic.level_style_js(),
    "file_style": logic.file_style_js(),
    "maxsel": MAX_SELECTION,
    "flash": FLASH_MS,
}

# Context rows (not matches themselves) are grey; the flashed row is yellow;
# the found / clicked row keeps a quiet blue tint while it is selected.
_STYLE = """
<style>
.lv-context .ag-cell { color: #8a8f98 !important; font-weight: normal !important; }
.lv-flash { background-color: #fff3a8 !important; }
.lv-selected:not(.lv-flash) { background-color: #2563eb22 !important; box-shadow: inset 3px 0 0 #2563eb; }
.lv-find-mark { border-radius: 2px; padding: 0 1px; }
.lv-star { cursor: pointer; font-size: 15px; line-height: 20px; }
.lv-star-on { color: #f59e0b; }
.lv-star-off { color: #9ca3af; }
.lv-grid-preview .ag-cell[col-id="message"] {
  white-space: pre-wrap;
  line-height: 18px;
  overflow: hidden;
}
.lv-grid-preview .ag-cell[col-id="message"] .ag-cell-value {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
  white-space: pre-wrap;
  line-height: 18px;
  overflow: hidden;
}
</style>
"""


ROW_CLASS_RULES = (
    "{ 'lv-context': (p) => !!(p.data && p.data.dim),"
    " 'lv-flash': (p) => !!(p.data && window.logview.flashId === p.data.id),"
    " 'lv-selected': (p) => !!(p.data && window.logview.selectedId === p.data.id) }"
)

ROW_STYLE_JS = (
    "(p) => {"
    " const c = p.data && p.data.hl_row_bg;"
    " if (!c || !/^#[0-9a-fA-F]{6}$/.test(c)) return undefined;"
    " return { backgroundColor: c + '26', borderLeft: '3px solid ' + c };"
    " }"
)

DELTA_STYLE_JS = (
    "(p) => {"
    " const value = p && p.data ? Number(p.data.delta_ms) : NaN;"
    " if (!Number.isFinite(value) || value < 5000) return undefined;"
    " return { color: '#d97706', fontWeight: '600' };"
    " }"
)

MAX_JSON_TEXT = 120
"""One promoted JSON value is shown as a single line of at most this length."""


def sanitize_json_columns(columns, limit=MAX_JSON_COLUMNS):
    """Validated, de-duplicated promoted JSON field names (order kept).

    Dots are refused: AG Grid reads a dot in ``field`` as a nested path, and
    a literal JSON key with a dot would silently show nothing.
    """
    try:
        limit = max(0, int(limit))
    except (TypeError, ValueError, OverflowError):
        limit = MAX_JSON_COLUMNS

    result = []

    for column in columns if isinstance(columns, (list, tuple)) else []:
        if len(result) >= limit:
            break

        if not isinstance(column, str):
            continue

        key = column.strip()

        if not _JSON_KEY.match(key) or key in result:
            continue

        result.append(key)

    return result


def json_column_field(key):
    """The row field name of one promoted JSON column."""
    return f"json_{key}"


def _json_text(value):
    """A one-line display string for a JSON value, capped at 120 characters."""
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (int, float)):
        text = json.dumps(value)
    else:
        try:
            text = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(value)

    text = " ".join(str(text).split())

    if len(text) > MAX_JSON_TEXT:
        text = text[: MAX_JSON_TEXT - 1] + "…"

    return text


def annotate_rows(rows, bookmark_keys=None, json_columns=None):
    """Tag raw session rows before they become grid rows.

    ``bookmarked`` is a plain set lookup (no SQL); ``json_<key>`` values are
    parsed from the row's ``extra`` JSON (only the block's rows, never the
    whole result).  Returns the same list.
    """
    keys = bookmark_keys if isinstance(bookmark_keys, (set, frozenset)) else set()
    columns = list(json_columns or [])

    for row in rows:
        if not isinstance(row, dict):
            continue

        row["bookmarked"] = bookmark_key(row.get("source"), row.get("line")) in keys

        if not columns:
            continue

        extra = row.get("extra")
        data = extra

        if isinstance(extra, str):
            try:
                data = json.loads(extra)
            except (ValueError, TypeError, RecursionError):
                data = None

        if not isinstance(data, dict):
            for key in columns:
                row[json_column_field(key)] = ""
            continue

        for key in columns:
            row[json_column_field(key)] = _json_text(data.get(key))

    return rows



def _highlight_rows(rows, rules, find_spec):
    """Attach ``hl_spans`` / ``hl_row_bg`` to every row of one block.

    Called through ``run.io_bound`` (a few hundred capped messages are
    scanned here, never on the event loop).
    """
    for row in rows:
        message = row.get("message")
        row_bg, highlighted = resolve_row_highlights(
            row, message or "", rules, find_spec
        )
        row["hl_spans"] = highlighted
        row["hl_row_bg"] = row_bg

    return rows


class LogGrid:
    """The grid plus the state of its view: filter, order, row count."""

    def __init__(self, session, columns):
        self.session = session
        self.columns = columns
        self.filter = ""
        self.order = "desc"  # newest first
        self.context = 0  # entries of context around each match (0 = none)
        self.capped = False  # context asked for but not shown (too many rows)
        self.key = 0  # changes with every new view (filter / order)
        self.total = None  # None until the count arrives
        self.element = None
        self.last_error = None
        self._want_filter = ""  # latest requested view (may not be accepted yet)
        self._want_order = "desc"
        self._want_context = 0
        self._seq = 0  # numbers the calls of apply(); only the newest wins
        self._inflight = 0  # block requests being read right now (this view)
        self.context_handler = None  # async (row_id, column, selection) for a right click
        self.highlight_provider = None  # () -> (active_rules, find_spec)
        self.selected_id = None  # the row shown as selected (server side copy)
        # S5: bookmark stars, merged-view Δt and promoted JSON columns
        self.bookmark_keys_provider = None  # () -> set[(norm_source, line)]
        self.star_handler = None  # async (row_id) when the ★ cell is clicked
        self.show_delta = False
        self.json_columns = []
        self.density = DEFAULT_DENSITY


    # ---- building ---------------------------------------------------------

    def build(self):
        """Create the grid element (call inside the page)."""
        ui.add_head_html(f"<script>{_SCRIPT}</script>{_STYLE}")
        ui.on(EVENT_NAME, self.on_rows)
        ui.on(LOCATE_EVENT, self.on_locate)
        ui.on(CONTEXT_EVENT, self.on_context)
        ui.on(STAR_EVENT, self.on_star)

        columns = self.nicegui_column_defs()
        css = "w-full"

        if self.density == "preview":
            css += " lv-grid-preview"

        self.element = (
            ui.aggrid(
                {
                    "columnDefs": columns,
                    "rowModelType": "infinite",
                    "cacheBlockSize": logic.BLOCK_SIZE,
                    "maxBlocksInCache": logic.MAX_CACHED_BLOCKS,
                    "blockLoadDebounceMillis": 60,
                    "rowBuffer": ROW_BUFFER,
                    "rowHeight": DENSITY_PRESETS.get(
                        self.density, DENSITY_PRESETS[DEFAULT_DENSITY]
                    ),
                    "maxConcurrentDatasourceRequests": 2,
                    "animateRows": False,
                    "overlayNoRowsTemplate": "No rows to show.",
                    "tooltipShowDelay": 300,
                    # right click: our own menu (AG Grid Community has none);
                    # the cell text can be selected to pick it
                    "preventDefaultOnContextMenu": True,
                    "enableCellTextSelection": True,
                    ":onCellContextMenu": "(p) => window.logview.context(p)",
                    ":onCellClicked": "(p) => window.logview.pick(p)",
                    ":rowClassRules": ROW_CLASS_RULES,
                    ":getRowStyle": ROW_STYLE_JS,
                }
            )
            .classes(css)
            .style("height: calc(100vh - 360px); min-height: 300px")
            .mark("grid")
        )
        # evaluated in the browser when the grid is created
        self.element.options[":datasource"] = (
            f"window.logview.makeDatasource({self.element.id})"
        )
        self.element.log_grid = self
        return self.element

    # ---- column configuration (S5) ------------------------------------------

    def column_defs(self):
        """The clean column definitions of the current view.

        One pinned ``★`` column on the left, Time, an optional ``Δt``, the
        existing columns, promoted ``json_<key>`` fields, and Message last.
        ``__renderer`` / ``__style`` / ``__tooltip`` are browser-side markers;
        ``nicegui_column_defs`` and the runtime ``setColumns`` JS turn them
        into real AG Grid functions.
        """
        defs = [
            {
                "headerName": "★",
                "field": "bookmarked",
                "width": BOOKMARK_COLUMN_WIDTH,
                "minWidth": BOOKMARK_COLUMN_WIDTH,
                "maxWidth": BOOKMARK_COLUMN_WIDTH,
                "pinned": "left",
                "sortable": False,
                "resizable": False,
                "suppressMenu": True,
                "suppressMovable": True,
                "__renderer": "star",
            }
        ]

        for column in self.columns:
            base = {
                key: value
                for key, value in dict(column).items()
                if not str(key).startswith(":")
            }
            field = base.get("field")

            if field == "message":
                continue  # always the last column

            if field == "level":
                base["__style"] = "level"
            elif field == "file":
                base["__style"] = "file"

            defs.append(base)

            if field == "time" and self.show_delta:
                defs.append(
                    {
                        "headerName": "Δt",
                        "field": "delta_text",
                        "width": DELTA_COLUMN_WIDTH,
                        "type": "rightAligned",
                        "__style": "delta",
                        "__tooltip": "delta",
                    }
                )

        for key in sanitize_json_columns(self.json_columns):
            defs.append(
                {
                    "headerName": key,
                    "field": json_column_field(key),
                    "width": JSON_COLUMN_WIDTH,
                    "minWidth": 80,
                }
            )

        message = None

        for column in self.columns:
            if dict(column).get("field") == "message":
                message = {
                    key: value
                    for key, value in dict(column).items()
                    if not str(key).startswith(":")
                }
                break

        if message is None:
            message = {"headerName": "Message", "field": "message", "flex": 1}

        message["__renderer"] = "message"
        message["__tooltip"] = "message"
        defs.append(message)

        return defs

    def nicegui_column_defs(self):
        """``column_defs`` with NiceGUI's ``:function`` keys for the initial
        element (the browser evaluates them when the grid is created)."""
        columns = []

        for definition in self.column_defs():
            column = dict(definition)
            renderer = column.pop("__renderer", None)
            style = column.pop("__style", None)
            tooltip = column.pop("__tooltip", None)

            if renderer == "message":
                column[":cellRenderer"] = "window.logview.renderMessage"
            elif renderer == "star":
                column[":cellRenderer"] = "window.logview.renderStar"

            if style == "level":
                column[":cellStyle"] = logic.level_style_js()
            elif style == "file":
                column[":cellStyle"] = logic.file_style_js()
            elif style == "delta":
                column[":cellStyle"] = DELTA_STYLE_JS

            if tooltip == "message":
                column[":tooltipValueGetter"] = logic.TOOLTIP_JS
            elif tooltip == "delta":
                column[":tooltipValueGetter"] = (
                    "(p) => (p.data && p.data.delta_ms != null "
                    "? p.data.delta_ms + ' ms' : undefined)"
                )

            columns.append(column)

        return columns

    def set_columns_config(self, show_delta, json_columns):
        """Rebuild the columns in place (the grid element is never replaced)."""
        self.show_delta = bool(show_delta)
        self.json_columns = sanitize_json_columns(json_columns)

        if self.element is not None:
            try:
                self.element.options["columnDefs"] = self.nicegui_column_defs()
            except (AttributeError, TypeError):
                pass

            self._js(
                f"setColumns({self.element.id}, "
                f"{json.dumps(self.column_defs(), ensure_ascii=False)})"
            )

        return self.column_defs()

    def set_density(self, mode):
        """Switch between the three fixed row heights (never ``autoHeight``)."""
        if mode not in DENSITY_PRESETS:
            mode = DEFAULT_DENSITY

        self.density = mode
        pixel_height = DENSITY_PRESETS[mode]
        preview = mode == "preview"

        if self.element is not None:
            try:
                if preview:
                    self.element.classes(add="lv-grid-preview")
                else:
                    self.element.classes(remove="lv-grid-preview")
            except (AttributeError, TypeError):
                pass

            try:
                self.element.options["rowHeight"] = pixel_height
                self.element.options.pop("autoHeight", None)
            except (AttributeError, TypeError):
                pass

            self._js(
                f"setDensity({self.element.id}, {pixel_height}, "
                f"{'true' if preview else 'false'})"
            )

        return mode


    # ---- calls into the browser (fire and forget) -----------------------------

    def _js(self, call):
        """Every call into the browser goes through here (tests replace it)."""
        if self.element is not None:
            self.element.client.run_javascript(f"window.logview.{call}")

    # ---- the view -----------------------------------------------------------

    async def apply(self, filter_text=None, order=None, context=None):
        """Show another filter, order and/or context size.  Returns
        ``(result, filter_changed, committed)``.

        Each call changes only what it passes; the rest is whatever was
        requested last, so a filter that is still being checked is not undone
        by an order change (and the other way round).  A call that a newer
        call has overtaken returns ``committed=False`` and changes nothing;
        the newer call decides.  A bad filter or order leaves the shown view
        untouched (``result.error`` has the plain message)."""
        if filter_text is not None:
            self._want_filter = filter_text

        if order is not None:
            self._want_order = order

        if context is not None:
            self._want_context = context

        self._seq += 1
        seq = self._seq
        new_filter, new_order = self._want_filter, self._want_order
        new_context = self._want_context

        probe = await run.io_bound(
            self.session.search, new_filter, 0, 1, new_order, new_context
        )

        if seq != self._seq:
            return probe, False, False  # overtaken by a newer call

        if not probe.ok:
            self._want_filter, self._want_order = self.filter, self.order
            self._want_context = self.context
            return probe, False, True

        # a new context size changes which rows are counted, like a filter -
        # but only when context really applies (a filter, and not capped)
        shown_before = self.context if self.filter.strip() and not self.capped else 0
        shown_now = new_context if new_filter.strip() and not probe.context_capped else 0
        filter_changed = new_filter != self.filter or shown_now != shown_before
        self.capped = probe.context_capped
        self.context = new_context  # (also when the shown rows stay the same)

        if filter_changed or new_order != self.order:
            self.filter = new_filter
            self.order = new_order
            self.context = new_context
            self.reset(interrupt=filter_changed)
        else:
            self.refresh()

        return probe, filter_changed, True

    def reset(self, interrupt=True):
        """New view: new key, empty cache, top of the list.  A running count
        is stopped unless the rows to count stay the same (order change)."""
        self.key += 1
        self.total = None
        self._inflight = 0

        if interrupt:
            self.session.interrupt_count()

        if self.element is not None:
            self._js(f"reset({self.element.id}, {self.key})")

    def refresh(self):
        if self.element is not None:
            self._js(f"refresh({self.element.id})")

    def set_total(self, total):
        """The count arrived (or changed): size the scrollbar to it."""
        self.total = total

        if self.element is not None:
            desc = "true" if self.order == "desc" else "false"
            self._js(f"setTotal({self.element.id}, {int(total)}, {desc})")

    def jump_to(self, index, target=None):
        """Scroll to row ``index``; ``target`` (the time looked for) keeps the
        view on that time while rows are added, until the user scrolls."""
        if self.element is not None:
            pin = json.dumps(str(target)) if target else "null"
            self._js(f"jump({self.element.id}, {int(index)}, {pin})")

    def flash_row(self, row_id):
        """Highlight one row for about two seconds."""
        if self.element is not None:
            self._js(f"flash({self.element.id}, {int(row_id)})")

    def select_row(self, row_id):
        """Mark one row as selected; the class follows it across block reloads."""
        try:
            row_id = int(row_id)
        except (TypeError, ValueError, OverflowError):
            return

        self.selected_id = row_id

        if self.element is not None:
            self._js(f"select({self.element.id}, {row_id})")

    def refresh_highlights(self):
        """Re-read the cached blocks so new highlight rules show at once.

        The view key and the scroll position are not touched, so the rows on
        screen stay exactly where they are.
        """
        if self.element is not None:
            self._js(f"refreshHighlights({self.element.id})")

    def go_top(self):
        if self.element is not None:
            self._js(f"top({self.element.id})")

    def go_bottom(self):
        if self.element is not None:
            self._js(f"bottom({self.element.id})")

    # ---- rows on request ----------------------------------------------------------

    async def fetch_block(self, key, start, end):
        """Rows ``start..end`` of the current view as ``{"rows", "last"}``,
        or None when the request is out of date or failed.  ``last`` is the
        exact row count when this block reached the end, else -1 (unknown).

        One extra row is read around the block so the merged view can show a
        Δt for every visible row (the row just above / below the block).  The
        extra row is never part of the block and never changes ``last``.
        """
        if key != self.key:
            return None

        try:
            start = min(max(0, int(start)), MAX_OFFSET)
            limit = min(max(0, int(end) - start), MAX_PAGE_SIZE)
        except (TypeError, ValueError, OverflowError):
            return None

        text, order, context = self.filter, self.order, self.context
        descending = order != "asc"
        fetch_start = start - 1 if (not descending and start > 0) else start
        result = await run.io_bound(
            self.session.search, text, fetch_start, limit + 1, order, context
        )

        if key != self.key or (text, order, context) != (
            self.filter, self.order, self.context
        ):
            return None  # the view changed while reading: drop the answer

        if not result.ok:
            self.last_error = result.error
            return None

        fetched = list(result.rows or [])
        neighbor = None

        if not descending and start > 0:
            if fetched:
                neighbor = fetched[0]
            raw_rows = fetched[1 : 1 + limit]
        else:
            raw_rows = fetched[:limit]

            if descending and len(fetched) > limit:
                neighbor = fetched[limit]

        provider = self.bookmark_keys_provider
        bookmark_keys = set()

        if provider is not None:
            try:
                bookmark_keys = provider()
            except Exception:  # bookmarks are a convenience: never lose rows
                bookmark_keys = set()

        try:
            annotate_rows(
                raw_rows,
                bookmark_keys,
                sanitize_json_columns(self.json_columns),
            )
        except Exception:  # a bad extra JSON must never lose the block
            for row in raw_rows:
                row.setdefault("bookmarked", False)

        rows = logic.grid_rows(raw_rows)
        attach_deltas(rows, neighbor, order)

        provider = self.highlight_provider
        rules, find_spec = [], None

        if provider is not None:
            try:
                rules, find_spec = provider()
            except Exception:  # highlights are a convenience: never lose rows
                rules, find_spec = [], None

        active_rules = [
            rule for rule in (rules or []) if getattr(rule, "enabled", True)
        ]

        if active_rules or find_spec:
            try:
                rows = await run.io_bound(
                    _highlight_rows, rows, active_rules, find_spec
                )
            except Exception:  # highlights must never lose the rows
                pass

            if key != self.key:
                return None  # the view changed while highlighting: drop it

        last = start + len(rows) if len(rows) < limit else -1
        return {"rows": rows, "last": last}

    async def on_rows(self, event):
        """The browser asks for a block (event ``logview_rows``)."""
        args = event.args if isinstance(event.args, dict) else {}

        try:
            request_id = int(args["id"])
            key = int(args["key"])
            start, end = args["start"], args["end"]
        except (KeyError, TypeError, ValueError):
            return

        counted = False

        try:
            if key != self.key:
                raise LookupError("old view")

            if self._inflight >= MAX_IN_FLIGHT:
                raise LookupError("too many requests")

            self._inflight += 1
            counted = True
            block = await self.fetch_block(key, start, end)

            if block is None:
                raise LookupError("no rows")

            call = (
                f"resolve({request_id}, {key}, {json.dumps(block['rows'])}, "
                f"{block['last']})"
            )
        except Exception:  # never show a traceback; the grid is told it failed
            call = f"fail({request_id})"
        finally:
            if counted and key == self.key:
                self._inflight = max(0, self._inflight - 1)

        try:
            self._js(call)
        except Exception:
            pass

    async def on_context(self, event):
        """The browser reports a right click on a cell (event ``logview_ctx``)."""
        args = event.args if isinstance(event.args, dict) else {}

        try:
            row_id = int(args["id"])
            column = args["col"]
            selection = args.get("sel", "")
        except (KeyError, TypeError, ValueError):
            return

        if column not in CONTEXT_COLUMNS or self.context_handler is None:
            return

        if not isinstance(selection, str):
            selection = ""

        try:
            await self.context_handler(row_id, column, selection[:MAX_SELECTION])
        except Exception:  # never show a traceback; the menu just does not open
            pass

    async def on_star(self, event):
        """The browser clicked the ★ cell (event ``logview_star``)."""
        args = event.args if isinstance(event.args, dict) else {}

        try:
            row_id = int(args["id"])
        except (KeyError, TypeError, ValueError):
            return

        handler = self.star_handler

        if handler is None:
            return

        try:
            result = handler(row_id)

            if inspect.isawaitable(result):
                await result
        except Exception:  # never show a traceback; the star just stays
            pass

    async def on_locate(self, event):
        """The browser asks where a row (``id`` + ``time``) or a time
        (``pin``) is now (event ``logview_locate``), so the view can stay
        there while rows are added."""
        args = event.args if isinstance(event.args, dict) else {}

        try:
            key = int(args["key"])
            seq = int(args["seq"])
            pin = args.get("pin")
            row_id = None if pin else int(args["id"])
            stamp = None if pin else args["time"]
        except (KeyError, TypeError, ValueError):
            return

        if key != self.key:
            return

        try:
            if pin:
                result = await run.io_bound(
                    self.session.position_of_time,
                    self.filter,
                    str(pin),
                    self.order,
                    self.context,
                )
            else:
                result = await run.io_bound(
                    self.session.position_of_row,
                    self.filter,
                    self.order,
                    stamp,
                    row_id,
                    self.context,
                )
        except Exception:
            return

        if key == self.key and result.ok:
            self._js(f"relocate({key}, {seq}, {int(result.index)})")
