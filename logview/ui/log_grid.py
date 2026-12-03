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

import json

from nicegui import run, ui

from logview.services.session import MAX_OFFSET, MAX_PAGE_SIZE
from logview.ui import logic

EVENT_NAME = "logview_rows"
LOCATE_EVENT = "logview_locate"
CONTEXT_EVENT = "logview_ctx"
CONTEXT_COLUMNS = ("time", "level", "file", "message", "line")
FLASH_MS = 2000  # how long "Show in context" highlights the row
MAX_SELECTION = 1000  # characters of selected text taken from the browser
ROW_BUFFER = 10  # rows the grid draws above/below the visible ones (its default)
MAX_IN_FLIGHT = 2  # block reads at once per grid (the grid asks for 2 at most)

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

  lv.refresh = (gridId) => { lv.gridId = gridId; const a = api(); if (a) a.refreshInfiniteCache(); };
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
    "maxsel": MAX_SELECTION,
    "flash": FLASH_MS,
}

# Context rows (not matches themselves) are grey; the flashed row is yellow.
_STYLE = """
<style>
.lv-context .ag-cell { color: #8a8f98 !important; font-weight: normal !important; }
.lv-flash { background-color: #fff3a8 !important; }
</style>
"""

ROW_CLASS_RULES = (
    "{ 'lv-context': (p) => !!(p.data && p.data.dim),"
    " 'lv-flash': (p) => !!(p.data && window.logview.flashId === p.data.id) }"
)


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

    # ---- building ---------------------------------------------------------

    def build(self):
        """Create the grid element (call inside the page)."""
        ui.add_head_html(f"<script>{_SCRIPT}</script>{_STYLE}")
        ui.on(EVENT_NAME, self.on_rows)
        ui.on(LOCATE_EVENT, self.on_locate)
        ui.on(CONTEXT_EVENT, self.on_context)

        self.element = (
            ui.aggrid(
                {
                    "columnDefs": self.columns,
                    "rowModelType": "infinite",
                    "cacheBlockSize": logic.BLOCK_SIZE,
                    "maxBlocksInCache": logic.MAX_CACHED_BLOCKS,
                    "blockLoadDebounceMillis": 60,
                    "rowBuffer": ROW_BUFFER,
                    "maxConcurrentDatasourceRequests": 2,
                    "animateRows": False,
                    "overlayNoRowsTemplate": "No rows to show.",
                    "tooltipShowDelay": 300,
                    # right click: our own menu (AG Grid Community has none);
                    # the cell text can be selected to pick it
                    "preventDefaultOnContextMenu": True,
                    "enableCellTextSelection": True,
                    ":onCellContextMenu": "(p) => window.logview.context(p)",
                    ":rowClassRules": ROW_CLASS_RULES,
                }
            )
            .classes("w-full")
            .style("height: calc(100vh - 360px); min-height: 300px")
            .mark("grid")
        )
        # evaluated in the browser when the grid is created
        self.element.options[":datasource"] = (
            f"window.logview.makeDatasource({self.element.id})"
        )
        self.element.log_grid = self
        return self.element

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
        exact row count when this block reached the end, else -1 (unknown)."""
        if key != self.key:
            return None

        try:
            start = min(max(0, int(start)), MAX_OFFSET)
            limit = min(max(0, int(end) - start), MAX_PAGE_SIZE)
        except (TypeError, ValueError, OverflowError):
            return None

        text, order, context = self.filter, self.order, self.context
        result = await run.io_bound(
            self.session.search, text, start, limit, order, context
        )

        if key != self.key or (text, order, context) != (
            self.filter, self.order, self.context
        ):
            return None  # the view changed while reading: drop the answer

        if not result.ok:
            self.last_error = result.error
            return None

        rows = logic.grid_rows(result.rows)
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
