# Stay on Python + SQLite/FTS5 + NiceGUI

We are keeping Python, SQLite (with FTS5 trigram indexing), and NiceGUI as the application stack for `logview` rather than rewriting in Rust, TypeScript, or Flet. Searching, filtering, virtual scrolling, and FTS5 indexing already run at C/JS speed (0.5–50 ms queries and ~0.1 s scrolling on 1M rows), and everyday files (20–150 MB, ~200k lines) sit well inside Python's ingest comfort zone; standalone Windows `.exe` and Debian `.deb`/binary distribution will be handled via PyInstaller packaging.

## Considered Options

- **Python + small Rust parser (`PyO3`) now**: adds Rust toolchain and cross-OS native wheel build complexity before profiling (`3.8b`) proves Python parsing is actually a bottleneck on real files. Kept as a drop-in fallback behind `logview/core/parsers/` only if real benchmarks demand it.
- **Full rewrite in Rust + TypeScript (Tauri)**: smaller standalone binaries and faster raw parsing, but discards ~24,000 lines of working code and 2,502 tests and breaks compatibility with `logp.py` Python parser plugins.
- **Switch UI from NiceGUI to Flet**: lacks an AG-Grid-equivalent virtualized data grid for 1M+ rows and would require rewriting all of `logview/ui/` for no performance win.

## Consequences

- Preserves all existing parser/filter/storage code, tests, and custom Python parser plugin support.
- Ingest profiling (`3.8b`) remains the gate before introducing any compiled language extension.
