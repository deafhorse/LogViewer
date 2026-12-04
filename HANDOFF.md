# logp - handoff

## 0. Current state (update after every finished task)

**START HERE (2026-12-04): Spec #2 — LogView "Log Analysis Studio" COMPLETE on `main` (all 11 of 11 tickets merged, `3,215 passed, 12 skipped`, +508 new tests).**
Built cleanly in parallel **Tracks / Lanes** (isolated worktrees under `LogViewer Project`, all archived):
| Track / Lane | Ticket | Commit | What the user gets |
|---|---|---|---|
| Foundation | **S1** | `dbd95fc` | Studio Shell v2: 72 px 2-row command bar, Empty-State Welcome Screen, Activity Rail + `ui.splitter` Sidebar & 4-tab Inspector Drawer, Status Bar, Dark/Light/System tokens (`settings.json`), `CommandRegistry` + `Ctrl+K` Command Palette |
| Foundation | **S2** | `82ef8e8` | Named Workspaces (WAL-safe per-Workspace `.db` Log Store + Welcome cards + switcher), deterministic per-file color tags, ≤ 8 Pinned Investigation Lenses with async match counts, `--data-dir` / `LOGVIEW_DATA_DIR` |
| Lane A | **S3** | `dbb2427` | Smart Detail Inspector (full multi-line viewer, JSON/XML pretty-print, `ui.json_editor`, clickable IP/Call-ID/UUID/URL entity chips, `Copy Safe`) + Safe-Share PII Redaction on Copy & streaming CSV/JSON Export (formula guard still last) |
| Lane A | **S5** | `7a20b72` | Reload-surviving `(source, line)` Bookmarks (star gutter, `B`/`F9`, `Alt+↑↓`, notes, CSV/MD export), merged-view **Δt** (`limit+1`, zero new indexes), 3 fixed Density/Wrap presets (`24/30/62 px`, never `autoHeight`), promote JSON `extra` keys to Grid Columns |
| Lane B | **S4** | `a332255` | XSS-Proof DOM-Node Highlights everywhere (zero `innerHTML`, `createTextNode` + `<mark>.textContent`, Global Library presets in `highlights.json` + Workspace ad-hoc rules) + Inline `Ctrl+F` Find (`F3`/`Shift+F3` without filtering) |
| Lane C | **S6** | `59365eb` | Interactive Click-Through ECharts Timeline (SQL `GROUP BY` buckets ≤ 2,000, click bar to jump, drag-brush to set `From`/`To`, `ResizeObserver`) |
| Lane C | **S7** | `c4216ff` | Patterns ("Noise Killer" streaming fingerprinter, 5k cap, 250k default + "Scan all", wildcard Mute w/ generic-template quality guard + "What's New?" Before/After & File A/B incident diff) |
| Lane D | **S8** | `70d987e` | Bulletproof Read-Only SQL Console over `current_view` (per-run `mode=ro` + `SQLITE_LIMIT_ATTACHED=0` + `PRAGMA query_only=ON` + authorizer + CTE bound-param injection + `progress_handler` Stop/10 s timeout + `ui.codemirror` + 5 Starter Recipes + `id` click-through) |
| Lane E | **S9** | `4745fb5` | Live Tail UI (`FOLLOWING`/`PAUSED_FOLLOW` + `+N new rows · Resume Follow` pill + per-file 30 s pulse dot + resume-position/line seeding bug fix) |
| Lane E | **S10** | `a4f9686` | Per-File Non-Destructive Clock-Skew Offsets (`raw_timestamp TEXT`, 0% overhead when unused, atomic WAL chunked update + hybrid FTS5 sync, 3-mode Offset Dialog: Relative / Timezone / Align-to-event; `test_records.py` updated for `raw_timestamp`) |
| Lane F | **S11** | `0d662d3` | Cross-Platform Desktop Polish: CLI file args + `--workspace`, authenticated loopback FastAPI single-instance handoff (`instance.json` + constant-time bearer token, proxy bypass), rotating `logview-app.log` (resolves old open point a), spike-gated pywebview native drag-and-drop, Windows `.ico` + portable `.zip` + HKCU `register_open_with.ps1`, Debian 13 `pyproject.toml` + `--browser` default (`--window` opt-in) + `install_debian.sh` + `.desktop` |

- **Windows build ready:** `.venv\Scripts\python tools\build_exe.py --zip` -> `dist\LogView\LogView.exe` (1,250 files, 71.0 MB, embedded icon) and `dist\LogView-win64-portable.zip` (36.2 MB, includes `portable.txt`).
- **Not visually verified by agents (needs human eyes):** live desktop window rendering of all 4 Inspector tabs (ECharts hover/brush, CodeMirror SQL editor, JSON tree, Detail entities), live DOM highlight spans & `preview` 3-line wrap in WebView2, real Explorer "Open with LogView" HKCU script, real pywebview drag-and-drop, and a real Debian 13 desktop run (`install_debian.sh` + `.desktop`).
- **Deferred to Spec #3:** Split diff view, multi-widget dashboards, hierarchical filter trees, Visual Parser Wizard, persistent `template_hash` index, Inno Setup `.iss` / `.deb`, retiring `logp.py`. Remote/network connectors & cloud telemetry stay permanently out of scope.

**Previous milestone (2026-12-04): Phase 6 (pulled forward) DONE - 6.1 `b0dc7e1`, 6.1b `4df1bcf`,
6.2 `1948de9`.** `python -m logview` opens a desktop window; `--browser` = tab mode.
Build the .exe: `.venv\Scripts\python tools\build_exe.py` -> `dist\LogView\LogView.exe`
(one folder, ~70 MB, never committed). **Waiting for the user:** look at the window + .exe
(Open Files / Open Folder / Save As dialogs, message boxes, resume) - not verifiable by agents.
Open points: (a) in the built .exe `sys.stdout/stderr` were not None (PyInstaller 6.22.3), so
`logview-app.log` is never written - the redirect stays as a safety net, unconfirmed;
(b) the .exe smoke test ran against the user's real data folder (`%USERPROFILE%\.local\share\logp`)
- a `--data-dir` / env override for tests would be cleaner (small task); (c) NiceGUI native
`_request` has no timeout (see 6.1). **Next after the user's check: Phase 5** (+ LogViewPlus
ideas below, undecided).

**Phase 6 log (2026-12-04, user request): desktop window + Windows .exe.**
User decisions 2026-12-04: (1) standalone app, a one-folder .exe with extra DLLs next to it is
fine; (2) "full NiceGUI": use NiceGUI's own native mode (pywebview window) and its own
`app.native.main_window.create_file_dialog` for Open/Save, instead of tkinter popups behind the
browser; (3) new packages approved: `pywebview` (6.2.1, Edge WebView2 backend, works on Python
3.15) and `pyinstaller` (6.22.3). This amends ADR-0001 (browser tab mode) and ADR-0002 (tkinter
dialogs on Windows) -> record as ADR-0004.
Plan (one commit per step):
- **6.1 Desktop window.** `logview/ui/app.py`: default = NiceGUI native window (`native=True`,
  ~1400x900, title "logview"), still bound to 127.0.0.1; `--browser` = old browser-tab mode
  (Debian / fallback); if pywebview cannot start, fall back to browser mode with a plain
  message. `__main__.py`: `multiprocessing.freeze_support()` (needed for the .exe). New
  `logview/ui/window_dialog.py`: async Open Files / Open Folder / Save As via
  `app.native.main_window.create_file_dialog`, returning the existing `DialogResult`; call
  sites in `main_page.py` / `export_dialog.py` use it in window mode, otherwise the existing
  `native_dialog` providers (+ in-app fallback) unchanged. Tests with a fake main window;
  ADR-0004; `requirements.txt` pins. Proof: tests + app opens as its own window.
- **6.2 Windows .exe.** `tools/build_exe.py` (PyInstaller via NiceGUI's packaging rules,
  one-folder, windowed, name `LogView`), output in `dist/` (gitignored, never committed).
  A windowed .exe has no console: start-up errors ("already running", "port in use", data
  folder) must show a Windows message box. Proof: build, start `dist\LogView\LogView.exe`,
  open a synthetic log, export, close, restart -> Workspace resumes.
  **6.1 DONE (2026-12-04):** reviewed by an independent agent; fixes: window dialog refuses
  filter labels pywebview would reject (would hang NiceGUI), 600 s timeout -> in-app fallback,
  Save As adds the default extension, call-site tests. Known limit: after a timeout NiceGUI's
  native worker thread stays parked (no timeout in its `_request`). WebView2 missing = app ends
  (not detected yet) -> handled in 6.2.
- **6.1b Full NiceGUI (user 2026-12-04 "why not go full NiceGUI").** Retire the tkinter /
  kdialog / zenity providers (they pop up behind the browser). Window mode: NiceGUI window
  dialog (6.1). `--browser` mode: the in-app NiceGUI folder browser directly. `native_dialog.py`
  keeps only `DialogResult` + shared helpers; architecture test: tkinter forbidden everywhere.
  ADR-0004 amended (supersedes ADR-0002). Runs in parallel with 6.2 (separate worktrees).
- Side task LogViewPlus: two licence checks (DeepSeek, read-only) agree `License.pdf` is a
  joke document, not Clearcove's real EULA; DevExpress/Rebex never. **Not decompiled.** Only if
  the user shows the installer's EULA allows it. Ideas from the shipped API doc (own words):
  group similar messages with counts; IP-aware columns + subnet filter; time from file name /
  file date when lines have none; pin/hide/reorder columns saved in the Workspace; one-click
  summary of visible rows. -> candidates for Phase 5, not decided.

**START HERE (2026-12-04, end of the overnight full-auto run): Spec #1 (`4b → 3.6 → 3.7 → 3.8b`)
is COMPLETE and pushed to `deafhorse/LogViewer` on `main` (SHA-256 repo).** Working tree clean;
**2,669 tests pass, 11 skipped** (~83 s). Ready for your quick visual check in a real browser
and then **Phase 5** (daily-use features: Detail pane, Highlights, Bookmarks, Find, Chart, SQL
tab, live tail UI, named Workspaces).

**Overnight full-auto session summary (2026-12-03 / 2026-12-04 — GitHub Spec #1, sub-issues #2–#9, all closed):**
| Issue | Phase | Commit | What the user gets |
|---|---|---|---|
| — | Setup | `425367f` | GitHub remote (`deafhorse/LogViewer`, SHA-256), `docs/agents/*`, triage labels |
| — | Docs | `c1e2aa0` | `GLOSSARY.md` (`Log Store`, `Workspace`, `Global Library`) + ADRs `0001`–`0003` |
| #9 | 3.8b | `bc229fa` | 154.8 MB / 210k-line long-line benchmark + `--cprofile`; 1M-line load **24.26 s → 11.09–13.01 s** (peak 5.4 MB), 154.8 MB long-line load **7.88 s → 4.23–4.61 s** (peak 14.2 MB, DB 350 → 265 MB) |
| #2 | 4b | `88649db` | Modular 4-zone UI shell (`toolbar.py`, `sidebar.py`, `bottom_drawer.py`, `saved_panel.py`, `cell_menu.py`, `chips.py`); `main_page.py` shrunk 1,602 → 965 lines; headless Chrome verified |
| #3 | 4b | `c0ac2f4` | Filter history shows saved filter names (backward compatible with plain strings in `filters.json`) |
| #4 | 4b | `bcc5566` | Native OS Open Files / Open Folder / Save As (`logview/ui/native_dialog.py`: Windows `tkinter.filedialog`, Debian `kdialog`/`zenity`, automatic in-app `FolderBrowser` fallback; ADR-0002) |
| #5 | 3.6 | `fbfa7e8` | Persistent **Global Library** (`settings.json`: recent folders, sidebar visibility, sort order, last dialog dir; atomic writes, damaged-file backup; survives restarts & New Workspace) |
| #6 | 3.6 | `f341608` | Persistent **Log Store** (`logview.db`, separate from `logp.db`) & instant **Workspace** auto-save/resume (`workspace.json`) + **New Workspace** button (ADR-0003) |
| #8 | 3.7 | `e1f55f3` | Streaming CSV (mandatory formula-injection guard) & JSON export via native Save As + in-app fallback, optional context entries |
| #7 | 3.6 | `7de41f3` | Non-blocking stale-file banner with one-click **Reload changed files** + **Missing on disk (cached)** sidebar badges with Remove (FTS5-consistent via `Database.delete_source()`) |

**Not visually verified in a live desktop browser window yet:** real Windows Explorer / `kdialog` / `zenity` OS popups (mocked in tests by design), real-browser click-through of `#3`–`#8` (covered by NiceGUI simulated user tests; `#2` was verified in headless Chrome + CDP), and real Debian 13 run.
**How to start and try it:** `.venv\Scripts\python -m logview` (opens http://127.0.0.1:8080).

**Previous session summary 2026-12-03 (all committed, each step: plan here -> build -> tests ->
independent review -> browser check -> full suite -> commit; details per step in the open
list below and in `git log`):**
| Step | Commit | What the user gets |
|---|---|---|
| 4a.1 | 0f049fd | Explorer-like Browse dialog (in-app) |
| 3.4 | 4728465 | WAL storage, read-only search/count connections, true counts (no 10 000 cap) |
| 3.4b | 8935106 | scroll the whole result (virtual scrolling), newest first default, order toggle, Top/Bottom, Jump to time |
| 3.5a | bbad86b | faster loading (1M lines ~10 s load alone), progress in every tab, Cancel |
| 3.5b | fabe33e | bad lines never abort a file, BOM/UTF-16, no duplicates, tail/rotation, year from file date |
| 3.2 | d96acf6 | line numbers, stack traces/SIP dumps joined to their record, JSON extras, epoch times |
| 3.3a | 8f8d198 | filter language: NOT, implicit AND, unquoted IP:port, level>=, Unicode, clear errors |
| 3.3b1 | da68fc1 | click filters: level/file chips, From/To + Last 15 min/1 h/24 h, right-click Show only/Hide, Active filter line |
| 3.3b2 | 4f98363 | saved filters (chips, AND/OR/NOT), history of typed filters, filters.json |
| 3.3b3 | b453683 | context entries around matches (0/2/5/10), right-click "Show in context" |
| 3.8 | 6b16720 | FTS5 trigram pre-filter: rare word on 1M rows ~0.5 ms (was ~0.6 s) |
Numbers (1M lines, `tools\bench.py --no-trace`): load ~17.6-18.6 s (budget note: was 17.2 s
before 3.5b); filters 1-50 ms; index build ~27 s in the background after a load.
Also: CLAUDE.md now says Opus orchestrates and **all sub-agents use Haiku** (user decision;
memory note too). Leftover bench folders in %TEMP% deleted with the user's OK; bench data from
this run lives only in the session scratchpad.

**Directions offered to the user (pick one):** A) user tries the app on real logs first and
reorders the roadmap (recommended); B) 4b UI polish (top area is crowded; history shows texts
not saved names); C) Phase 5 daily-use features - highlights, bookmarks, detail pane first;
D) housekeeping - 3.8b ingest re-profile, 3.6 saved settings, 3.7 export.
**Open user decisions:** real OS file dialog vs in-app (default in-app); Debian test machine
(SQLite 3.46 / Python 3.13 untested); keep or retire the Tk app (end of Phase 5).
How the user starts it: `.venv\Scripts\python -m logview` (opens http://127.0.0.1:8080).

**Version / state (2026-12-02):** Phase 2 done - all non-UI logic of `logp.py` now lives in
`logview/` (layout: section 3) with **identical behaviour, bugs included**. Proved by the
dual-run harness: every characterisation test module (`pytestmark = pytest.mark.dual`) runs
against `logp.py` ("[reference]") and `logview` ("[new]"); the new side is a hand-built
namespace in `tests/conftest.py` that never falls back to logp.py (shims there are wiring
only). Steps 2.2 and 2.4 had independent reviews: no behavioural differences.
`logp.py` is the coworker's original single-file Tkinter app (about 3550 lines, now MIT) and
stays untouched as the reference until the NiceGUI version replaces it. It does not use
`logview`; the Tk app still runs on its own code.

**Phase 3.1 done (2026-12-02):** new parsers in `logview/core/parsers/`: `timestamps.py`
(shared time recognition), `asterisk.py`, `syslog.py`; `text.py` rewritten. Results:
- Stored time is always `YYYY-MM-DD HH:MM:SS.mmm` (23 chars, sortable as text; fixes B13).
  Zones (`Z`, `+01:00`, `+05`) are dropped, wall-clock kept as written. `,mmm` accepted.
  Bracketed/indented ISO times and `Mon dd HH:MM:SS` are recognised. JSON string times that
  are recognised are normalised; epoch numbers unchanged (3.2).
- Year rule (syslog/Asterisk have no year): year of "now", minus one if that would be more
  than 1 day in the future; Feb 29 searches back up to 8 years. "now" is injectable
  (`now=` on every parser, `timestamps.current_time()` default; tests pin 2026-12-02 12:00).
  Later (3.5) ingest could pass the file mtime instead of today.
- Levels: VERBOSE is a level (Asterisk also SECURITY/DTMF). Asterisk: word after `]` before
  `[`. Syslog: `LEVEL:` at start of the message, else INFO; host may not be a level word.
  Text: first level word among the first 4 words after the time; word 1 any case, words 2-4
  UPPER-case only ("connection error" = INFO; log4j/Python `[main] ERROR` = ERROR).
- Auto Detect per line: JSON -> Asterisk -> Syslog -> Text. Registry order: Auto Detect,
  Text, JSON, Asterisk, Syslog.
- `text.LOG_RE` is still the OLD logp.py regex, kept only for plugins; built-ins don't use it.
- Needs Python 3.11+ (atomic regex groups); target minimum is 3.13 (Debian stable, see user
  goals); `.venv` has 3.15.2.
- Still open (not in 3.1): stack-trace / SIP-dump continuation lines stay separate INFO rows
  without time (multi-line, with 3.2); syslog words `err:`/`crit:`/`emerg:`/`alert:` are not
  levels; WARN vs WARNING not unified (3.3).

**How to verify:** `.venv\Scripts\python -m pytest -q` (2502 passed + 11 skipped, about 66 s, all must pass).
`tests/test_parsers_phase3.py` holds the logview-only tests for 3.1.
`tests/conftest.py` redirects HOME/USERPROFILE to a temp folder before importing `logp`
(import creates `~/.local/share/logp`). Compressed fixtures are built at test time from
the plain sample logs in `tests/data/` (synthetic, RFC 5737 addresses).
`tests/test_architecture.py` enforces the layering (core <- services <- ui; no tkinter/logp
anywhere in `logview/`), static imports only.
Not covered by tests: LogP UI methods (except `build_sql_query`), LineGraph, ParserDialog,
`HighlightManager.add`, CSV import/export, SQL tab, reload/clean-shutdown, damaged zip member,
real Tk threading (`Ingest` load/tail only via a stub app), loads over 5000 rows (several
batches), `LogSession` with a running load.

**How Phase 3 changes behaviour:** a fix makes the "[new]" side intentionally differ from
"[reference]". For the affected test, stop dual-running it (or split it) and assert the new
behaviour on logview only; keep the old expectation for logp.py. Never edit expectations
silently - each changed expectation is named in the commit message.

**Setup:** `py -m venv .venv`, then `.venv\Scripts\python -m pip install -r requirements.txt`.

**User feedback (2026-12-03, binding):** "The UI could be more user friendly, fluent - and the
filters... none is gonna remember by heart or find it very comfortable to write them, but it's a
nice option." -> Typed filter language = power-user option only. Filtering must work by
clicking: level chips, file chips, time range pickers, right-click a cell -> "Show only this" /
"Hide this" / "Show from here", saved filters as one-click chips. Every click-built filter is
shown as text in the filter box (so users learn the syntax by seeing it). Plus a general
UI polish pass (layout, spacing, toolbar, feedback while working) - step 4b, after 3.3b.

**User goals (2026-12-03, binding for all later steps):**
- **Robust and no lag with big logs.** Rows live in SQLite, never all in memory or in the
  browser; the grid pages from the database; loading runs in the background and the screen
  stays usable. Targets (check with a generated synthetic benchmark, not committed):
  1 million lines load without freezing the page; a filter shows its first page in under 1 s;
  app memory does not grow with file size. Measure a baseline first (with 3.4), then tune.
- **Good filtering** (ideas from LogViewPlus, own implementation): quick filters (level
  check boxes, time range from/to, file, text or regex), saved named filters, **combine filters**
  (AND / OR / NOT of saved filters), filter history, show N context lines around a match,
  several files merged into one timeline (sorted by time, file column shows the source).
- **Runs on Debian stable too** (Debian 13, Python 3.13): minimum Python is **3.13**; no
  language features newer than 3.13; no Windows-only code without a Linux path (drive letters
  only on Windows, `/` and home on Linux; `pathlib` everywhere); file names are case-sensitive
  on Linux. Development stays on Windows / Python 3.15 (`.venv`, rebuilt 2026-12-03).

**Open list (in order):** (target architecture: section 3)
0. **NEXT: Phase 4a - NiceGUI walking skeleton** (user decision 2026-12-03: before the rest of
   Phase 3, to test the UI<->services threading early and let the user try the app).
   Scope - only this:
   - Start with `.venv\Scripts\python -m logview` (`logview/__main__.py` -> `logview/ui/`).
     `ui.run(host="127.0.0.1", reload=False)`, opens a normal browser tab (no native window).
   - One `LogSession` per app process (single local user); its database is **emptied at
     every start** (fixes B7 for the new app); `close()` on app shutdown.
   - Open file/folder: path text field + a simple server-side folder browser dialog (lists
     drives/folders/files on this PC; no browser upload). Parser drop-down from the registry.
   - Log grid (virtualised, e.g. `ui.aggrid`) with time, level, file name, message; filter box
     using the existing filter language; filter errors shown in plain language, no crash.
     Uses today's queries (10000-row limit, newest first) - paging comes with 3.4.
   - Status line: loading progress / done / errors.
   - Threading rule: ingest callbacks run on worker threads and must NOT touch NiceGUI
     elements. They put events into a thread-safe queue; a `ui.timer` on the page drains it
     and updates the screen. This is `schedule` for NiceGUI.
   - Live tail off in the skeleton (comes in Phase 5).
   - Not in scope: chart, highlights, SQL tab, CSV, tail, saved settings, styling polish.
   - Proof: tests for the non-visual parts (queue bridge, start-up clearing, path browser
     listing) + a NiceGUI smoke test if `nicegui.testing` works without a real browser; then
     look at the running app in the browser with the synthetic sample logs. Report what was
     NOT checked.
   **Step A DONE (2026-12-03, independently reviewed, fixes applied):**
   `services/events.py` (`EventQueue` per tab, `EventHub` fan-out, `ingest_callbacks()`;
   bounded 1000, status coalesced, "dropped" event when full), `services/browse.py`
   (`roots`, `list_dir`, `files_in` = logp.py rule, `BrowseError` plain messages),
   `services/session.py` (`LogSession.for_app()` = own `logview.db`, emptied at start,
   guarded by a single-instance lock `logview.lock` -> `AlreadyRunningError`;
   `search(filter, offset, limit)` -> `SearchResult(rows, error, detail)`, never raises).
   **Notes for Step B (from the review):** call `search` and `files_in` via
   `await run.io_bound(...)` (they block; a big LIKE or `C:\` walk would freeze all tabs);
   warn or cap when a whole drive is chosen; on a "dropped" event re-read full state
   (sources + new search); never mix UI callbacks with `ingest_callbacks()` (`schedule` runs
   on the worker thread); create the session so a second start shows the "already running"
   message instead of a traceback.
   **Step B DONE (2026-12-03):** `logview/__main__.py`, `ui/app.py` (127.0.0.1 only, plain
   "already running" / "port in use" messages), `ui/main_page.py` (Open adds files and skips
   ones already open, Clear all, filter, AG Grid with level colours + hover for full message,
   status/count line, per-tab queue + 0.2 s timer, `run.io_bound` for search/browse; drives
   refused, >2000 files asks, >20000 refused), `ui/folder_browser.py`, `ui/logic.py` (pure
   helpers), `.claude/launch.json` (preview "logview"). Tests: `test_ui_logic.py`,
   `test_ui_smoke.py` (NiceGUI simulated user inside `asyncio.run`; pytest-asyncio not
   installed). Checked in the built-in browser with `tests/data`: load, merge, filter, bad
   filter, browse dialog, clear all, colours, tooltip, console clean. NOT checked: two tabs at
   once, big files, port-busy start end to end, dark mode, Ctrl+C shutdown, Linux.
   Lesson: the smoke test does not run grid JavaScript - always check the browser console.
   **Detailed design (planned 2026-12-03):**
   - `logview/ui/app.py`: starts the server (`--port`, default 8080; `--no-browser` for
     previews), creates the single `LogSession` on startup, `close()` on shutdown.
   - `logview/ui/main_page.py`: top to bottom - path field, "Browse..." button, parser
     drop-down, "Open" button; filter box (applies on Enter); virtualised grid (time, level,
     file name, message); status line.
   - `logview/ui/folder_browser.py`: dialog listing drives / folders / files on this PC.
   - `logview/services/events.py`: the thread bridge. Worker threads only put events
     ("loading", "error in file X", "done, N rows") into a thread-safe queue. **One queue per
     open browser tab** (so a second tab does not steal events); a `ui.timer` (0.2 s) per tab
     drains it and updates status line + grid.
   - `logview/services/browse.py`: list a folder (folders first, then files; roots at the top:
     drive letters on Windows, `/` and the home folder on Linux), folder -> file list (same rule as logp.py: all files, recursive), plain-language
     errors for "not found" / "access denied".
   - `logview/services/session.py`: option to empty the DB at start; `search(filter, offset=0,
     limit=...)` (paging-ready signature; the skeleton still uses the 10000-row cap) that
     returns grid rows or a plain-language error, e.g. "The filter could not be read: an
     operator at the end has nothing after it. Example: level=ERROR AND source=*asterisk*".
   - **Own database file `logview.db`** (same folder `~/.local/share/logp/`), so emptying it
     at start never wipes the old Tk app's `logp.db`. Plugin folder stays shared.
     (Recommended by both the 4a session and the orchestrator; user had not answered before
     the pause - treat as the default unless the user says otherwise.)
   - Tests: bridge with several threads, folder listing, folder -> files, DB emptied at start,
     `search` good/bad filters, architecture rule; NiceGUI smoke test if feasible.
0b. **4a.1 Explorer-like folder dialog - DONE 2026-12-03 (commit 0f049fd).** Was planned as: keep the in-app dialog
   (a web page cannot open the OS Explorer or see real paths) but make it feel like Explorer:
   address bar you can type into (Enter = go) + clickable breadcrumb segments; quick links on
   the left (drives, Home, Desktop, Documents, Downloads where they exist; on Linux `/`, home,
   `/var/log`); list as a table with icon, name, size (KB/MB), modified date; folders first;
   single click selects, double click enters a folder / opens a file; a name filter box
   (e.g. `*.log`); "Open" in the dialog opens the selected file or the current folder directly
   (no second click on the main Open); recently opened folders (in memory, saved in 3.6).
   `browse.Entry` gets a `modified` time (additive). Tests for new helpers; look at it in the
   browser.
0c. **3.4 Big-log speed - DONE 2026-12-03 (commit 4728465, reviewed).** Result: fast mode
   (WAL, read + count connections, read-only, checkpoint), `count()`, pager, no 10000 cap.
   1M lines: search during load worst 3.4 s -> 0.18 s, first page 2.6 ms, peak WAL 24 MB.
   Throttle during load only follows the tab that started the load (ingest has no "busy"
   state; revisit in 3.5). Plan was (benchmark part: `tools/bench.py`, run with
   `.venv\Scripts\python tools\bench.py [--lines N]`; preview the app with launch config
   `logview-preview` on port 8091 - 8080 may be the user's own instance):** logview only; `logp.py` and the
   dual-run expectations stay as they are (new behaviour behind options that only
   `LogSession.for_app()` turns on).
   - **Benchmark first:** `tools/bench.py` (not a test) generates a synthetic log
     (RFC 5737 addresses, mixed levels/sources; default 1,000,000 lines) in a temp folder,
     loads it through a `LogSession` in a temp app folder and prints: load time, lines/s, DB
     size, Python peak memory (tracemalloc), and timings of: first page, `level=ERROR`, a
     text search, a source filter, a page deep in the result, the total count, plus a search
     while a load is running. Record the baseline numbers here.
   - **Storage (for the new app only):** WAL journal + `synchronous=NORMAL`; index on
     `(timestamp, id)` so "newest first" pages come straight from the index; a **second,
     read-only connection** for searches so a search does not wait for the loader's commits
     (today one connection + one lock: every search queues behind each 5000-row insert).
     The read-only connection is also the base for the SQL tab later (B3).
   - **Paging (B4):** OFFSET/LIMIT pages (benchmark: fast enough, see baseline);
     `count(filter)` separately (runs in the background, the UI shows it when ready). The
     10000 cap goes away in the app.
   - **UI:** pager under the grid: Newest / Newer / Older / Oldest, page size (1000 default),
     "rows X-Y of N"; filter change jumps to newest.
   - **Baseline (2026-12-03, `tools/bench.py`, Windows, Python 3.15.2, SQLite 3.53.4):**
     1.05M rows (73.6 MB text + 3 MB syslog): load **77 s = 13.6k lines/s** (main weak spot ->
     3.5), DB 346 MB (~330 B/row), Python peak memory 16.9 MB (same at 200k -> no growth).
     Search *during* load: median 270 ms, worst **3.4 s** (shared connection + lock -> the read
     connection + WAL is justified). After load: first page 26 ms, `level=ERROR` 117 ms, text
     94 ms, source 27 ms, OFFSET 500000 24 ms, COUNT(*) ~60 ms. -> plain OFFSET paging is
     fast enough here; **keyset paging dropped** (simpler); the real 3.4 needs are the read
     connection/WAL, removing the 10000 cap with a pager, and showing the true match count.
   - Then re-run the benchmark, record before/after; tune only what the numbers show
     (ingest speed itself is 3.5). Not in 3.4: chart counts (with the chart, Phase 5), SQL
     tab (Phase 5).
   - Independent review (storage/SQL).
0d. **3.4b Scroll the whole result - DONE 2026-12-03 (commit 8935106, reviewed, checked in
   the browser with 1.05M rows: ~0.1 s anywhere, 13 MB browser memory).** Code:
   `ui/log_grid.py` (AG Grid infinite model + JS datasource; events `logview_rows`,
   `logview_locate`), `session.search(order=)`, `position_of_time`, `position_of_row`.
   Known limits: during a fast load the view position is best-effort for ~2 s (count cycle);
   the pin of a jumped-to time may release early on a late scroll event. Plan was: users like
   to "load the whole file and scroll" (LogViewPlus does, then gets slow/hogs memory). Do it
   with **virtual scrolling**: AG Grid infinite row model; the scrollbar spans all N matching
   rows; the browser only holds the visible block plus a small cache (e.g. blocks of 200-500
   rows, max ~10 blocks); blocks are fetched from SQLite on demand via `search(offset, limit)`
   (off the event loop). Replaces the pager buttons. Extras: "Jump to time" (find the row
   position of the first row at/before a given time with a COUNT on the indexed timestamp,
   then scroll there), Top / Bottom buttons. Filter change -> scroll to top, new row count.
   New rows during a load: keep the user's scroll position; refresh N.
   **DECIDED (user 2026-12-03): newest at top by default**, one-click toggle to oldest-first
   (file order). Memory must stay flat for any file size; check with the 1M benchmark data in
   the browser. Needs a check of NiceGUI 4.1 support for a server-side datasource (JS
   `getRows` -> server event -> rows back); if impossible without new packages, stop and
   report.
0e. **3.5 Ingest, split in two steps. 3.5a DONE 2026-12-03 (commit bbad86b, reviewed):**
   1M lines load alone 10.2 s (was 14.0 s; old "45-77 s" was mostly tracemalloc overhead in
   bench - use `tools\bench.py --no-trace` for real numbers); Ingest = one worker + job
   queue, busy/progress for all tabs, Cancel.
   **3.5b DONE 2026-12-03 (commit fabe33e, reviewed, browser-checked):** bad lines kept as
   time-less INFO rows + one notice per file; JSON non-time values -> empty time + ` [time: ...]`;
   BOM/UTF-16 detection; insert never loses a batch; same file under another spelling = already
   open; tail only with a saved position, rotation -> from 0, partial last line buffered; year
   from file mtime. Bench --no-trace 18.2 s (+3%). 3.2, all of 3.3 and 3.8 DONE too; **PAUSED for a roadmap review with the user.**
   Plan was:
   - **3.5a Speed + busy state.** Measure first: profile a 200k-line bench load (cProfile,
     report the top costs: reading/decoding, Auto Detect per line, regexes, timestamp
     normalisation, executemany/commit). Then fix what dominates, e.g. detect the format once
     per file from the first lines instead of per line where safe (keep per-line fallback for
     mixed files - behaviour must stay identical, prove with the existing parser tests), larger
     insert batches inside one transaction, pre-compiled regexes, avoid per-row allocations.
     Target: 1M lines in well under 30 s on this PC (baseline 45-77 s). Also add a session-wide
     "loading" state (ingest busy flag + progress: files done / total, rows so far) so every
     tab throttles and shows progress, and a working **Cancel** button (cancel flag cleared for
     the next load; the partially loaded file is marked as such; no saved position for
     unfinished files).
   - **3.5b Correctness:** **one bad line must never abort a file** (found in 3.5a: a line
     starting with `Å¿` + `ep  2 10:15:03 ...` matches the case-insensitive syslog regex and
     `_MONTH_NUMBER["Å¿ep"]` raises KeyError -> whole file fails; pre-existing in logp.py too ->
     split the dual-run expectation): catch per-line parser errors, store the line as an INFO
     row without time, count them, report "N lines could not be read" once per file. Known
     crash inputs (3.5a review, all pre-existing): `Å¿ep` in syslog/text/Asterisk/JSON times
     (fix: `_MONTH_NUMBER.get`); JSON values SQLite cannot store abort the whole *batch*
     (`{"time": {"a":1}}` / `[1]` ProgrammingError, `{"time": 99999999999999999999}`
     OverflowError, `{"msg": "\ud800"}` UnicodeEncodeError) -> keep timestamp only if str /
     64-bit int / float, else str() or None; encode text with errors="replace"; insert must not
     lose a batch because of one row. Also: a cut (cancelled) file has no saved position, so a
     later tail() would re-read it from 0 -> duplicates (with B1/B14). Name the dual-run
     split: rows kept from a file that fails mid-way now depend on the 0.5 s flush. No duplicate rows when the same file is opened again or on reload
     (B1, B14); `LogSession.close` waits for worker threads; partial last line kept in a
     buffer until its newline arrives (for tail later); BOM / encoding detection (UTF-8 with
     BOM, UTF-16 LE/BE BOM, fallback with replacement characters - never crash) (B10, B11);
     rotation detection (file got smaller -> start from 0); year for year-less dates from the
     file's modification time instead of "today"; tail toggle off/on cannot start two
     threads. Each with tests on synthetic files. Independent review for both steps.
1. Phase 3 - Improvements, one step each, each with tests for the new behaviour:
   3.1 DONE (see above)
   3.2 LogRecord instead of 4-tuple: line number, raw line, extra JSON fields (B10);
       join continuation lines (stack traces, SIP dumps) to the record above instead of
       separate time-less INFO rows; JSON epoch-number timestamps -> canonical format
       **DONE 2026-12-03 (reviewed, browser-checked; see git log "3.2:").** Decision from
       the review: a joined record takes the most severe level among its lines (so an ERROR
       line without time stays findable by level). Known limits: tooltip shows line breaks as
       spaces (detail pane, Phase 5); a continuation arriving in a later tail read becomes
       its own row; live tail thread only tested via single polls.
       3.3 then split into 3.3a/3.3b (below).
       **Plan (2026-12-03, orchestrator defaults, full-auto):**
       - Switch: like `fast`, the new record behaviour is on only via `LogSession.for_app()`
         (`records=True` passed down to Database/Ingest); default off keeps logp.py
         equivalence and the dual-run tests unchanged. Parsers keep returning 4-tuples
         (plugin contract unchanged); ingest adds the extra fields.
       - Schema (records mode): new columns `line INTEGER` (1-based line number of the
         record's first line in its file / archive member) and `extra TEXT` (compact JSON of
         the JSON-log fields other than time/level/message; NULL otherwise). No raw-line
         column: message is already the full line for text formats; raw would double the DB.
         Existing DB without the columns: `ALTER TABLE ADD COLUMN`.
       - Continuation lines: a non-blank line whose parse gives no time, that is not JSON and
         not a bad line, is appended (`\n` + line) to the previous record of the same file;
         lines before the first timed record stay their own rows. A record is closed by the
         next timed line, end of file, Cancel, or a cap (500 lines or 256 KB -> next line
         starts a new time-less row). Works across chunk/batch boundaries. Tail: the pending
         record is flushed at the end of each read (a continuation arriving later becomes its
         own row - known limit). Line numbers continue across tail reads (saved with position).
         Filters see the whole joined message (intended: a stack-trace word finds its record).
       - JSON numbers as time: seconds / ms / us / ns since 1970 are recognised by magnitude
         (result year 2000-2100 only), converted to **local time** of this PC, canonical
         `YYYY-MM-DD HH:MM:SS.mmm`; other numbers keep the 3.5b rule (empty time +
         ` [time: ...]`). Numeric strings are not converted.
       - UI: new "Line" column (narrow, after File); a multi-line message shows its first
         line + ` (+N lines)` in the grid (full text later in the detail pane, Phase 5).
       - Tests: records mode on synthetic Java/Python stack traces, SIP dump, JSON with extra
         fields and epoch s/ms/us/ns, chunk-boundary join, cap, gz/zip line numbers, tail
         continuing line numbers; benchmark must stay within +10% (bench uses for_app).
   3.3 one wildcard/match rule for SQL and Python; NOT, implicit AND, unquoted IP:port and
       times; clear errors (B6, B12); level aliases: WARN = WARNING, syslog `err:`,
       `crit:`, `emerg:`, `alert:` recognised as levels
       **Split (2026-12-03): 3.3a filter language (core), 3.3b quick / saved / combined
       filters, history and context lines (UI + storage of saved filters).**
       **3.3a DONE 2026-12-03 (reviewed, browser-checked; git log "3.3a:").** Load time
       budget nearly used: 1M lines 17.2 -> 18.6 s over 3.5b/3.2/3.3a (each within +10%) -
       before adding more per-row work, profile ingest again (candidate: a perf pass with
       3.8). 3.3b1 DONE 2026-12-03 (reviewed, browser-checked; git log "3.3b1:").
       Known limits 3.3b1: facet counts cover all data (not the active filter); times
       stored without ms or with `T` (plugins) compare as text; a level/file name with
       `*`/`?` gets a disabled chip; >~190 hidden files in hide mode hits the 200-condition
       cap (Show only avoids it). 3.3b2 DONE 2026-12-03 (reviewed, browser-checked; git log
       "3.3b2:"): saved filters in filters.json (app folder); history = typed filters only
       (decision). Polish ideas for 4b: history shows filter text, not saved names; chips
       area grows tall with many saved filters. 3.3b3 DONE 2026-12-03 (reviewed,
       browser-checked; git log "3.3b3:"). Known limits: context by row id, so tail/reload
       rows (and other files' tail batches during a first load) can leave gaps; during a load
       every batch rebuilds a cached context set (~0.35 s near the cap). **3.3 complete.**
       3.8 DONE 2026-12-03 (FTS5 pre-filter; git log "3.8:"): rare word on 1M rows ~0.5 ms;
       index built in the background after a load (~27 s / 1M rows, +~200 MB DB). Not checked:
       SQLite 3.46 (Debian), live tail in the browser. **PAUSED here by the user (2026-12-03)
       to review the roadmap.** Next candidates: 3.8b ingest re-profile, 3.6, 3.7, 4b polish,
       Phase 5.
       **3.3b plan (orchestrator defaults; shaped by the user feedback "nobody remembers filter
       syntax"):** a filter bar above the grid, all click-driven:
       - Level chips (one per level present, with counts; click toggles; default all on).
       - File chips (one per open file, toggle) - replaces typing source=.
       - Time range: From / To fields (same formats as Jump to time) + quick buttons
         "last 15 min / 1 h / 24 h" relative to the newest row.
       - Right-click a cell (level, file, message word / selection, time): "Show only this",
         "Hide this", "Show from this time", "Show until this time".
       - The text box stays for typed filters; chips + box combine with AND; a small line
         under the bar shows the combined filter as text (learn by seeing); "Clear filters".
       - Saved filters: "Save" names the current combination; saved ones appear as chips;
         click = apply, shift/ctrl-click = combine (AND), menu: OR / NOT / rename / delete.
         Stored per user in the app data folder (JSON, plain), not in the log DB.
       - History: last 20 applied filters in a dropdown on the box.
       - Context lines: "Show N lines around matches" (0/2/5/10) - matching rows bold, the
         others dimmed; built via SQL on id ranges per file (records mode line numbers).
       **3.3b3 plan (orchestrator, 2026-12-03):** "Context: 0 / 2 / 5 / 10" selector = N
       *entries* (records, not physical lines) before and after each match in the same file,
       found by row id (one worker loads one file at a time, so a file's ids are contiguous
       in load order) -> uses the primary key, NO new index (load budget). Match rows normal,
       context rows dimmed (grey text). Cap: context only when the filter has <= 10 000
       matches, else a plain note. Known limit: rows added later by tail or a reload are not
       contiguous with the first load. Plus right-click "Show in context" on any row: clear
       all filters and jump to that row (position_of_row), row briefly highlighted.
       Split if big: 3.3b1 chips + time range + right-click + combined text; 3.3b2 saved
       filters + history; 3.3b3 context lines.
       **3.3a plan (orchestrator defaults, full-auto):**
       - Switch: the new language is used when the session runs in app mode (same switch as
         records, `LogSession.for_app()`); the old `FilterParser`/`FilterEngine` behaviour stays
         for the dual-run tests. New code in `logview/core/filter/` (one AST, two back ends:
         SQL and Python `matches()`, which must agree - prove with a test that runs every
         example filter both ways over the same synthetic rows).
       - Syntax: words and `field=value` / `field!=value` terms; `AND`, `OR`, `NOT`
         (case-insensitive keywords), parentheses; **implicit AND** between neighbours;
         precedence NOT > AND > OR. A token ends only at whitespace or a parenthesis, so
         `192.0.2.10:5060`, `10:15:03`, `sip:*@example.com` work unquoted. `x=y` is a field
         term only if `x` is a known field (level, source/file, message, line); else it is a
         plain word. `"..."` for text with spaces; `\"` inside quotes.
       - One wildcard rule: a bare word matches anywhere in the message (substring);
         `field=value` matches the whole value; `*` = any text, `?` = one character, in both;
         case-insensitive (Unicode: ASCII needles use LIKE; non-ASCII needles use a
         registered casefold function - only then pays the cost). `!=` also matches rows
         where the field is empty (fixes B6 NULL drop).
       - Levels: `level=WARN` = WARNING; ERR = ERROR, CRIT = CRITICAL; `level>=WARNING`
         (and `>`, `<`, `<=`) using the 3.2 severity table. In records mode ingest also stores
         WARN as WARNING, ERR as ERROR, CRIT as CRITICAL; syslog `err:`/`crit:`/`emerg:`/
         `alert:` at the message start become levels ERROR/CRITICAL/EMERG/ALERT.
       - Errors in plain words with the position, e.g. "The filter ends with AND - add what
         should follow, or remove AND.", "Quote opened at position 7 is never closed.",
         "Missing ')'.", "Unknown level 'WARNNG' - known levels: ...". The UI shows them under
         the filter box (existing error path) and keeps the old result.
       - Update the filter hint examples (they are tested to compile) to show NOT and an
         unquoted IP:port.
       - Decided while building/reviewing: bare words search time, level, source and message
         (as before - JSON levels are not in the message); `level=FOO` (unknown) is allowed
         (plugins), only comparisons reject unknown levels; `field:value` kept as an alias of
         `=` from the old syntax, so `line:42` / `file:///x` are field terms, not text.
   3.4 storage: paging + total count (B4), chart counts via SQL GROUP BY, read-only
       connection for SQL console (B3), stale DB / per-session DB (B7)
   3.5 ingest: no duplicates (B1, B14), working cancel, rotation detection, partial-line
       buffer, BOM/encoding (B10, B11). From the 2.4 review: cancel mid-file still inserts
       the last batch and saves the full file position (tail then skips unloaded rows);
       the cancel flag is never cleared (object unusable after one cancel); flag checked
       per row (cost); `LogSession.close` closes the DB without waiting for threads;
       toggling tail off/on within 1 s starts a second tail thread. Year for year-less
       syslog/Asterisk dates from the file's modification time instead of "today".
   3.6 saved settings (highlight rules, recent folders)
   3.7 export module: CSV with formula guard, JSON
   3.8 optional: SQLite FTS5 full-text search, `--debug` diagnostics
       **3.8 plan (orchestrator, 2026-12-03):** FTS5 as a *pre-filter only* - results never
       change, it only skips rows that cannot match.
       - App/records mode only. External-content FTS5 table over `logs` (content='logs',
         content_rowid='id') with the `trigram` tokenizer, case-insensitive (no
         remove_diacritics). Needs SQLite >= 3.34 (Debian 13 has 3.46; venv 3.53); if trigram
         is missing, no index and everything works as today.
       - Built in the background *after* a load finishes (status "Indexing for fast search..."),
         in id chunks so it can be cancelled and never blocks searches; new rows (later loads,
         tail) are indexed in the same way afterwards. The session remembers up to which id the
         index is complete. Load time itself must not grow (budget).
       - Use: for a filter term that is an ASCII text needle with a literal run of >= 3
         characters (bare word or message/any-column substring), candidates =
         `id IN (SELECT rowid FROM fts WHERE fts MATCH ?) OR id > indexed_upto`, and the exact
         3.3a condition is still applied on top. Non-ASCII needles, needles shorter than 3
         literal characters, `!=`/NOT terms and OR branches without a usable needle -> no
         pre-filter for that part (correct, just not faster). Bare words also match time/level/
         source: index those columns too, or only use the pre-filter for message-only terms -
         builder decides, results must be identical.
       - Proof: the SQL-vs-Python agreement tests run with and without the index and must give
         the same rows; search/count/position_of_*/context unchanged; bench: rare-word filter on
         1M rows from ~0.5-0.7 s to < 50 ms; load time unchanged; report index build time and
         DB size growth.
       - Later (separate step 3.8b): re-profile ingest (load 17.2 -> ~18 s over 3.5b-3.3a).
   **Order after 4a (revised 2026-12-03 for the user goals above):** 3.4 (paging, indexes,
   benchmark baseline), 3.5 (ingest robustness), 3.2, 3.3 + the new filter features (quick
   filters, saved and combined filters, context lines), 3.8 FTS5 (fast text search on big
   files), then 3.6, 3.7.
2. Phase 4 - rest of the shell after 4a: paging in the grid (with 3.4), cancel button for a
   running load (with 3.5), layout polish.
3. Phase 5 - Port features: highlights, chart (ECharts), SQL tab (read-only, row cap),
   CSV (formula guard), live tail (push only new lines).
   **Feature ideas taken from LogViewPlus, adapted (user request 2026-12-03; own design, no
   copying of its look). Order inside Phase 5 = this list unless the user reorders:**
   a. **Highlights everywhere:** select a word in a message (or type it / a regex) ->
      "Highlight" -> every occurrence in every loaded file is marked in its colour (only the
      word, not the whole row; whole-row colour as an option). A small panel lists the rules
      (on/off, colour, delete). Rules saved (3.6). Ports logp.py's HighlightManager idea.
   b. **Bookmarks:** star a row (click or key `B`), optional note; a bookmarks panel lists
      them in time order, click = jump there (works with scrolling, 3.4b "jump to row");
      next/previous bookmark keys. Identity = file + line number (needs 3.2 line numbers), so
      bookmarks survive a reload and the DB emptying at start; saved (3.6); exportable.
   c. **Find without filtering:** a find box with next/previous that jumps between matches
      and highlights them while all rows stay visible (filters hide, find keeps context).
   d. **Context around a match:** in a filtered view, "Show in context" on a row clears the
      filter and jumps to that row with its neighbours (merged timeline); plus the planned
      "N context lines" filter option (3.3).
   e. **Detail pane:** the selected row's full message and raw line(s) - multi-line stack
      traces / SIP dumps after 3.2 - and parsed fields (JSON keys as a table); copy button.
   f. **Per-file colour tag** in the file column + a file list panel with on/off per file
      (show/hide one file without closing it).
   g. **Time tools:** "time since previous row" column (spot gaps/slow steps), jump to time
      (3.4b), time range filter from a chart selection.
   h. **Chart** (already planned): rows per level over time; click/drag on the chart = jump /
      time filter.
   i. **Workspaces:** save and reopen a set of files + filters + highlights + bookmarks (3.6).
   j. **Keyboard:** shortcuts for find, next/previous match/bookmark, top/bottom, toggle
      order; dark mode switch.
   k. **Export** the current filtered rows (CSV with formula guard / JSON, 3.7), bookmarks
      with notes.
   Out of scope (rules): anything network-facing (SFTP/remote logs, sharing), cloud.
4. Phase 6 (optional) - packaging (native window or .exe).

**Open decisions for the user:**
- DECIDED 2026-12-03 (ADR-0001): Stay on Python + SQLite/FTS5 + NiceGUI (standalone Phase 6 packaging via PyInstaller); browser tab mode.
  AMENDED 2026-12-04 (user): desktop window by default (NiceGUI native mode / pywebview),
  `--browser` keeps the tab mode; Windows .exe pulled forward (see section 0, steps 6.1/6.2).
- DECIDED 2026-12-03 (ADR-0002): Native OS file/folder/save dialogs via isolated `logview/ui/native_dialog.py` (`tkinter.filedialog` on Windows, `kdialog`/`zenity` on Debian) with automatic in-app `FolderBrowser` fallback.
- DECIDED 2026-12-03 (ADR-0003): Keep the **Log Store** (`logview.db`, separate from `logp.db`) across restarts with auto-saved **Workspace** (`workspace.json`), stale-file banner, and explicit **New Workspace** clear (replaces earlier "wipe DB on every start").
- DEFAULT (2026-12-03): Debian check = a second venv on Python 3.13 on Windows (catches
  language-version problems only); a real Debian run (WSL, VM or the user's own Debian PC)
  later. User 2026-12-03: no Debian machine available - real Debian run postponed until
  one is (WSL, VM or own PC); keep following the Debian rules meanwhile.
- OPEN: keep the Tk version working, or retire it once the NiceGUI version is equal?
  (Not needed before Phase 5 ends - ask the user then.)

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
  `matches()` is Unicode (`MÃœLLER`).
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
- 2026-12-02: `logp.py` stays as untouched reference (only its licence header changed).
- 2026-12-02: Licence changed from Apache-2.0 to MIT; the original author (coworker) agreed.
  The user keeps that agreement (email/chat) outside the repo. `LICENSE` = MIT, `NOTICE` = credit.
  New files carry `SPDX-License-Identifier: MIT`.
- 2026-12-02: Core modules must not import nicegui or tkinter (enforced by
  `tests/test_architecture.py`).
- 2026-12-02: Phase 2 rule "move first, then improve": logview copies logp.py behaviour
  exactly; every improvement happens in Phase 3 as its own step with tests.
- 2026-12-02: Package name `logview` (not `logp`, which would clash with logp.py).
  `core/parsers/jsonlog.py` (not json.py, to avoid shadowing the stdlib).
- 2026-12-02 (3.1): one stored time format `YYYY-MM-DD HH:MM:SS.mmm`, zone dropped (Asterisk
  and syslog on the Debian VMs are local time without zone; converting zoned lines to UTC
  would misalign them). Year rule as in section 0. Level read from its position, widened to
  the first 4 words (UPPER-case after word 1) so log4j/Python formats keep their level -
  user's choice after review.
- 2026-12-02: Ingest talks to any UI only through callbacks; `schedule(fn, *args)` is the
  "run on the UI thread" hook (Tk: root.after; NiceGUI: to be decided in Phase 4).

## 3. Target architecture (decided 2026-12-02)

Three layers; each may only import from the layers below it (enforced by a test from 2.5):

```
logview/
  ui/          NiceGUI screens only (Phase 4+). Shows data, forwards clicks. No logic.
  services/    The app's brain, usable without any screen (tests, later a CLI):
    session.py   LogSession: owns sources, database, filters, highlights, settings
    ingest.py    load + tail jobs (background, progress/error/done callbacks, cancel)
  core/        Pure building blocks. No nicegui, no tkinter, no own threads,
               no side effects on import (folders are created by the app at start).
    paths.py     where database and plugin folder live (passed in, not global)
    parsers/     base.py (contract), text.py, jsonlog.py, auto.py, registry.py (plugins)
    readers.py   plain + compressed files
    storage.py   SQLite database
    filter/      syntax.py (expression -> tree), to_sql.py, match.py, wildcard.py (shared)
    queries.py   final query (order, limit; paging in Phase 3)
    chartdata.py chart numbers + level colours
    highlight.py highlight rule model + spans (no colour picker, no widget ids)
```

Why: in logp.py the logic lives in the window class (1400 lines, untestable). With
`services/`, the NiceGUI screens are a thin remote control and everything is testable
without a browser. "Move first, then improve": Phase 2 moves with identical behaviour
(proved by running every characterisation test against logp.py and logview), Phase 3
changes behaviour one step at a time.

Licence header for every new file:
`# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors`
`# SPDX-License-Identifier: MIT`

## 4. Moving to another computer + running in full auto (written 2026-12-03)

### 4.1 Move (only committed files travel - no logs, databases, venv)
On the old PC (PowerShell):
```powershell
cd "C:\claude_code\log viewer"
git status          # must be clean
git bundle create "$HOME\Desktop\logp.bundle" --all
```
Copy `logp.bundle` to the new PC (USB stick / own cloud drive). Do not copy the project folder
itself: it may contain the `.venv`, caches and local databases.

On the new PC (PowerShell; needs Git and Python 3.11+ via the `py` launcher - 3.15.2 was used):
```powershell
git clone "$HOME\Desktop\logp.bundle" "C:\code\log viewer"
cd "C:\code\log viewer"
git remote remove origin        # the bundle is not a server; nothing is ever pushed
git config user.name "<your name>"
git config user.email "<your e-mail>"
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m pytest -q   # expect: all pass (1067 at the time of the move)
```
Not carried over (on purpose): `.venv`, `.pytest_cache`, `.claude/settings.local.json`,
Claude's own memory/sessions from the old PC. Everything needed is in this file + CLAUDE.md.

### 4.2 Starting Claude Code on the new PC
Open the folder in Claude Code and give it a first message like:
"Read CLAUDE.md and HANDOFF.md (section 0 'START HERE' and section 4). Verify the setup by
running the test suite, then continue with open list item 0 (Phase 4a) in full-auto mode."

### 4.3 Full-auto rules (summary - the binding version is in CLAUDE.md "Full-auto mode")
- Works through the open list in order, one step at a time: plan -> build (sub-agents) ->
  tests -> independent review where required -> local commit -> HANDOFF update -> next step.
- Uses the defaults recorded under "Open decisions"; stops and waits only for the stop
  points listed in CLAUDE.md (the user follows along on the phone).
