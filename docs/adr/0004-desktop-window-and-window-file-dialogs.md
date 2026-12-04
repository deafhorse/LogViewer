# Desktop Window by Default and Window File Dialogs

`logview` now opens in its own desktop window by default (NiceGUI native mode, `pywebview`, 1400x900, bound to 127.0.0.1). Open Files, Open Folder and Save As use the window's own file dialog (`create_file_dialog`). The browser-tab mode stays available with `--browser`. This amends ADR-0001 (browser-tab mode) and supersedes ADR-0002 (native OS dialogs): tkinter, kdialog and zenity are retired as of 2026-12-04 (see the amendment below).

## Context

The user asked for a standalone app that feels like a desktop program, with the one-folder Windows `.exe` planned for Phase 6. A browser tab with dialogs that pop up behind it does not fit that. ADR-0002 rejected NiceGUI native mode because of a new dependency and runtime risk; the user has since approved `pywebview` (6.2.1, Edge WebView2 on Windows) and `pyinstaller` (6.22.3) for this purpose.

## Decision

- `python -m logview` opens a desktop window. `--browser` opens the old browser tab. If `pywebview` cannot be loaded, the app prints a plain message and falls back to browser mode.
- `--port` defaults to nothing: in window mode NiceGUI picks a free port; in browser mode the port is 8080. An explicit `--port` is checked in both modes.
- `logview/ui/window_dialog.py` returns a `DialogResult`, the shared result type defined in `logview/ui/native_dialog.py`. Call sites use it only when a desktop window exists (`window_dialog.is_available()`); otherwise they use the in-app NiceGUI folder browser (Open Files / Open Folder) or the in-app path box (Save As).
- `multiprocessing.freeze_support()` is called first in `__main__`, because NiceGUI starts the window in a child process and a frozen `.exe` needs it.
- `pywebview` and `pyinstaller` are pinned in `requirements.txt`.

## Amendment 2026-12-04 (step 6.1b, "go full NiceGUI")

- The tkinter, kdialog and zenity file pickers are retired. They opened as separate OS windows that could end up behind the browser tab, which confused the user.
- `logview/ui/native_dialog.py` keeps only the shared `DialogResult`, `DEFAULT_FILETYPES` and `default_extension`.
- Browser mode (`--browser`) and any window-picker failure (`not_available`) use the in-app NiceGUI browser directly: `MainPage.browse_clicked` / `FolderBrowser` for Open Files and Open Folder; the in-app path box `ask_path` in `export_dialog.py` for Save As.
- Nothing in `logview/` imports tkinter or calls kdialog/zenity. `tests/test_architecture.py` forbids tkinter in every module.
- This supersedes ADR-0002. Its tkinter exception and kdialog/zenity fallback no longer apply.

## Consequences

- The window dialog runs on the event loop (the window call is already asynchronous). No blocking picker runs in a worker thread any more.
- Browser-mode users (and Debian without a window stack) use the in-app NiceGUI folder browser; no OS popup can appear behind the browser tab.
- In tests there is no window, so `is_available()` is False by default. The window path is tested with a patched `window_dialog` (`tests/test_ui_smoke.py`: `FakeWindowPicker`, `install_window_picker`).
- On Windows the Edge WebView2 Runtime is checked in the registry before the window opens; if it is missing, the app opens in the browser instead (step 6.2). A broken GTK/Qt setup on Linux is still NOT detected: if the window cannot start there, NiceGUI ends the app (use `--browser`).
- Windowed `.exe` builds have no console, so start-up errors are shown in a Windows message box (`report_startup_error`, step 6.2).
