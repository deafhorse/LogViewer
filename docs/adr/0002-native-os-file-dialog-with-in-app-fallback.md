# Native OS File Dialogs via Local Server Helper with In-App Fallback

Status: superseded by ADR-0004 (2026-12-04)

`logview` stays a local browser-tab NiceGUI app and opens native OS file/folder/save pickers from the local Python server—`tkinter.filedialog` on Windows 11, and `kdialog` (KDE) or `zenity` (GNOME) on Debian Linux—with automatic (and menu-selectable) fallback to the existing in-app Explorer dialog. Because browsers hide real filesystem paths for security and cannot avoid copying huge log files over HTTP on upload, invoking the OS dialog server-side gives real local paths with zero new pip dependencies.

## Considered Options

- **NiceGUI Native Window mode (`pywebview`)**: provides built-in native dialogs and a desktop window, but introduces a new dependency (`pywebview`), Linux WebKit/GTK or Qt runtime requirements, and Python 3.15 compatibility risk on Windows.
- **In-app Explorer dialog only**: zero OS integration needed, but feels less natural than Windows Explorer / KDE Dolphin / GNOME Files for daily desktop use.

## Consequences

- The "no `tkinter` anywhere in `logview/`" architecture test is relaxed strictly for a single isolated `logview/ui/` native-dialog adapter; `tkinter` remains forbidden in `core/`, `services/`, and all other `ui/` modules.
- Top-level open/export actions split into **Open Files…** and **Open Folder…** (and **Save As…** for export) because native OS pickers separate file and folder selection.
- Headless, SSH, or minimal Linux environments without `kdialog`/`zenity` fall back transparently to the in-app Explorer dialog.
