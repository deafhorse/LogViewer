# logp - handoff

## 0. Current state (update after every finished task)

**Version / state (2026-12-02):** Phase 1 done - characterisation tests (438) pin today's
behaviour of `logp.py`, including known bugs (marked `bug Bn` in test comments).
`logp.py` is the coworker's original single-file Tkinter app (3558 lines, Apache-2.0) and
stays untouched as the reference until the NiceGUI version replaces it.

**How to verify:** `.venv\Scripts\python -m pytest -q` (about 15 s, all must pass).
`tests/conftest.py` redirects HOME/USERPROFILE to a temp folder before importing `logp`
(import creates `~/.local/share/logp`). Compressed fixtures are built at test time from
the plain sample logs in `tests/data/` (synthetic, RFC 5737 addresses).
Not covered by tests: LogP UI methods (except `build_sql_query`), LineGraph, ParserDialog,
`HighlightManager.add`, CSV import/export, SQL tab, reload/clean-shutdown, damaged zip member,
real Tk threading (`SourceManager` load/tail only via a stub app).

**Setup:** `py -m venv .venv`, then `.venv\Scripts\python -m pip install -r requirements.txt`.

**Open list (in order):**
1. Licence: user wants MIT instead of Apache-2.0. Pending user choice: (a) coworker agrees in
   writing -> whole project MIT, NOTICE = credit line; or (b) new code MIT, NOTICE keeps the
   coworker's copyright + Apache notice for parts derived from `logp.py`.
2. Phase 2 - Extract the core into `logp/core/` (parsers, readers, storage, filterlang,
   chartdata, highlight_model, ingest, csvio, queries), behaviour unchanged, tests green.
   Loader/tail talk back via callbacks, not the window. Architecture test: core imports
   neither nicegui nor tkinter.
3. Phase 3 - Core bug fixes, one per step (suggested order): duplicate rows on reload/tail
   race (B1), Asterisk/syslog timestamps (B2), filter errors (B6), stale DB after crash (B7),
   read-only SQL (B3).
4. Phase 4 - NiceGUI shell on 127.0.0.1: layout, virtualised log grid, server-side path picker.
5. Phase 5 - Port features: highlights, chart (ECharts), SQL tab (read-only, row cap),
   CSV (formula guard), live tail (push only new lines).
6. Phase 6 (optional) - packaging (native window or .exe).

**Open decisions for the user:**
- Browser tab or own desktop window (NiceGUI native mode)?
- Empty the database at every start?
- Keep the Tk version working, or retire it once the NiceGUI version is equal?

**Out of scope for now:** new features beyond what `logp.py` has; anything network-facing.

## 1. Review of logp.py (2026-12-02, code reading only - nothing was run)

### What it does
Open files/folders/archives (.gz .bz2 .xz .zip by extension), parse (Auto/Text/JSON + Python
plugins from `~/.local/share/logp/parsers`), store in SQLite (`~/.local/share/logp/logp.db`,
table `logs(id, timestamp, level, source, message)`, indexes on timestamp/level/source),
filter language (`(error OR warning) AND source=*sip*`, `level!=INFO`, quotes, `*`/`?`
wildcards, case-insensitive substring) compiled to parameterised SQL LIKE, highlight rules
(colour per filter expression), per-minute chart (tk Canvas), free SQL tab, CSV import/export,
live tail (1 s polling), crash warning via `clean.shutdown`.

### Class map (line numbers in logp.py)
Pure logic: TextLogParser 69, JSONLogParser 86, AutoParser 124, ParserRegistry 141,
Database 234, SourceReader 304, FilterParser 390, FilterEngine 555,
ChartData 725 (reads colours from LineGraph - move out).
Mixed: HighlightManager 1710 (model pure, apply = Tk), SourceManager 1849 (load/tail logic
pure, but talks to `app` widgets).
UI: LineGraph 817, ParserDialog 2028, LogP 2129 (~1400-line god object), main 3531.

### Bugs and risks (code reading - confirm with tests before fixing)
- B1 (high) Duplicate rows: `reload()` 3466 does not clear the DB; tail can re-read a file from
  offset 0 while it is still loading (positions set only after load, 1926/1971); rotation
  resets position without removing old rows.
- B2 (high) `LOG_RE` 56: level word is mandatory, so timestamp is lost when there is no level;
  only ISO timestamps at line start; Asterisk/syslog formats never parsed; stack-trace
  continuation lines become separate INFO rows with NULL time.
- B3 (high for web) SQL tab 2828 runs any SQL (DROP, ATTACH, PRAGMA). In a web UI: read-only
  connection, SELECT only, row cap. Unbounded fetchall freezes UI.
- B4 (medium) Logs and chart silently capped at 10000 rows; chart shows the oldest 10000 and
  ignores the filter.
- B5 (high) Every refresh (incl. 1 s tail) overwrites the edited SQL; stale params cause
  "incorrect number of bindings".
- B6 (high) Filter: trailing operator (`error AND`) -> TypeError in `clean(None)` 543;
  `level=WARN` matches WARNING; no implicit AND; values with `:`/`=` need quotes;
  `!=` drops NULL rows; chart highlight (regex, unanchored) can disagree with SQL (anchored).
- B7 (medium) DB only cleared on clean exit; after a crash old rows mix in; two instances share
  one DB file; DELETE without VACUUM.
- B8 (medium/low) Worker threads call `root.after` (not officially thread-safe in Tk);
  `toggle_tail` can start a second tail thread; loader not stopped on clear/remove/close;
  CSV export without formula-injection guard; directory open also reads binary files;
  UTF-8 only, BOM not stripped; bare `except` in tail hides errors; partial last line in tail
  parsed as two rows; possible regex backtracking (LOG_RE on long lines, tokenizer 405).
- Highlight toggle column check (`highlight_click` 3126) may target the wrong column - unverified.
- Safe: filter-to-SQL uses bound parameters and whitelisted columns.

### Further findings from Phase 1 tests (confirmed by running, pinned in tests)
- B9 Parsing (`LOG_RE` 56-62): `VERBOSE` is not a level (most Asterisk lines become INFO);
  level words match anywhere and in any case ("connection error" -> ERROR, first wins);
  indented or bracketed timestamps (`[2026-12-02 10:15:07]`) are lost; `10:15:03,456` is cut
  to `10:15:03`.
- B10 JSON (103-121): BOM on first line breaks detection (raw line becomes message);
  numeric timestamps stored as text; level `0`/"" falls through to severity; empty message
  falls back to the raw line; `warn` stays WARN.
- B11 Reader (309-343): compression chosen by extension only (plain `x.gz` -> OSError,
  gzip named `x.log` -> garbage).
- B12 Filter: values with `:` must be quoted (`192.0.2.10:5060`, `10:15:03`, `sip:*@` fail
  or misparse); unterminated quote silently searches for the quote char; lone `AND`/`)`
  become search words; `NOT` unsupported; SQL LIKE is ASCII-only case-insensitive while
  `matches()` is Unicode (`MÜLLER`).
- B13 Sorting: `ORDER BY timestamp` is text order, so `T` vs space separators and mixed
  formats misorder.
- B14 `SourceManager.add` (1858-1872) re-loads a source that is already listed -> doubled rows
  (concrete case of B1).
- B15 Chart highlight index counts invalid rules too (`ChartData` 788);
  `HighlightManager.apply` ignores field names and `!=`.
- Minor: AUTOINCREMENT ids keep counting after `clear()`.

### Porting notes (Tk -> NiceGUI)
- File dialogs: use a server-side path picker (no browser upload of multi-GB logs).
- Chart: ECharts/Plotly with built-in zoom and hover; keep ChartData.
- Log view: virtualised grid, highlight spans computed server-side.
- Colour chooser -> `ui.color_picker`; rules Treeview -> table with checkboxes.
- Tail: server-side timer, push only appended rows.

## 2. Design decisions
- 2026-12-02: Opus orchestrates, Sonnet/Haiku implement (see CLAUDE.md).
- 2026-12-02: `logp.py` stays as untouched reference; licence header + NOTICE kept.
- 2026-12-02: Core modules must not import nicegui or tkinter (to be enforced by a test).
