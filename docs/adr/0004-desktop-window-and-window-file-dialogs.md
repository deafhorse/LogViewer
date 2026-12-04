# Desktop Window by Default and Window File Dialogs

`logview` now opens in its own desktop window by default (NiceGUI native mode, `pywebview`, 1400x900, bound to 127.0.0.1). Open Files, Open Folder and Save As use the window's own file dialog (`create_file_dialog`). The browser-tab mode stays available with `--browser`. This amends ADR-0001 (browser-tab mode) and ADR-0002 (tkinter dialogs on Windows): tkinter, kdialog and zenity stay as the browser-mode path.

## Context

The user asked for a standalone app that feels like a desktop program, with the one-folder Windows `.exe` planned for Phase 6. A browser tab with dialogs that pop up behind it does not fit that. ADR-0002 rejected NiceGUI native mode because of a new dependency and runtime risk; the user has since approved `pywebview` (6.2.1, Edge WebView2 on Windows) and `pyinstaller` (6.22.3) for this purpose.

## Decision

- `python -m logview` opens a desktop window. `--browser` opens the old browser tab. If `pywebview` cannot be loaded, the app prints a plain message and falls back to browser mode.
- `--port` defaults to nothing: in window mode NiceGUI picks a free port; in browser mode the port is 8080. An explicit `--port` is checked in both modes.
- `logview/ui/window_dialog.py` returns the same `DialogResult` as `native_dialog.py`. Call sites use it only when a desktop window exists (`window_dialog.is_available()`); otherwise they use the existing `native_dialog` providers and the in-app fallback, unchanged.
- `multiprocessing.freeze_support()` is called first in `__main__`, because NiceGUI starts the window in a child process and a frozen `.exe` needs it.
- `pywebview` and `pyinstaller` are pinned in `requirements.txt`.

## Consequences

- The window dialog runs on the event loop (the window call is already asynchronous); the tkinter/kdialog/zenity providers still run in a worker thread.
- Browser-mode users (and Debian without a window stack) keep the earlier behaviour.
- In tests there is no window, so `is_available()` is False and the existing native-dialog path is what gets tested.
- A missing WebView2 runtime or GTK/Qt setup is NOT detected today; the import check cannot see it. If the window cannot start, NiceGUI ends the app. A start-up check with a plain message box is planned for step 6.2.
- Windowed `.exe` builds have no console, so start-up errors need a message box (Phase 6.2).
