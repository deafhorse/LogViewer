# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Build the Windows app: ``dist/LogView/LogView.exe`` (one folder, no console).

Run with the project venv on Windows::

    python tools/build_exe.py

PyInstaller writes the output to ``dist/`` and its work files to ``build/``
(both ignored by git).  The arguments come from :func:`build_args`, a pure
function, so the tests can check them without building anything.

Why these flags (ADR-0004, step 6.2):

* ``--windowed`` - no console window; start-up errors use a message box.
* ``--onedir`` - a folder with the .exe and its DLLs, starts faster than one file.
* ``--add-data nicegui`` - NiceGUI needs its own static files (as ``nicegui-pack``
  does).
* ``--collect-all webview`` - pywebview's own hook adds its DLLs and JavaScript
  files; collecting the whole package makes sure no back-end module is missed
  (the back-ends are imported inside functions).
* ``--exclude-module tkinter`` - tkinter is retired everywhere (ADR-0004),
  so the .exe never needs it.
* ``--icon`` - the multi-size Windows icon, when it exists.
* ``--zip`` (optional, :func:`create_portable_zip`) - ``dist/LogView-win64-
  portable.zip`` with the whole folder and a ``portable.txt`` marker, so the
  unzipped copy keeps its data in ``LogView/data`` instead of the user folder.
"""

import argparse
import importlib.util
import os
import sys
import zipfile
from pathlib import Path

APP_NAME = "LogView"
ENTRY_SCRIPT = Path("packaging") / "launch_logview.py"
ICON_PATH = Path("packaging") / "assets" / "logview.ico"
PORTABLE_ZIP_NAME = "LogView-win64-portable.zip"
PORTABLE_MARKER = "portable.txt"
PORTABLE_MARKER_TEXT = (
    "LogView portable copy.\n"
    "The database, workspace and settings stay in the data folder next to\n"
    "LogView.exe instead of %USERPROFILE%\\.local\\share\\logp.\n"
    "Delete this file to use the normal user folder again.\n"
)


def installed_nicegui_dir():
    """Folder of the installed nicegui package, found without importing it."""
    spec = importlib.util.find_spec("nicegui")
    if spec is None or not spec.submodule_search_locations:
        raise SystemExit(
            "nicegui is not installed in this Python. Install the project "
            "requirements first: pip install -r requirements.txt"
        )
    return Path(list(spec.submodule_search_locations)[0])


def build_args(repo_root, nicegui_dir=None):
    """The PyInstaller arguments for the Windows one-folder build."""
    repo_root = Path(repo_root)
    if nicegui_dir is None:
        nicegui_dir = installed_nicegui_dir()

    args = [
        "--name", APP_NAME,
        "--windowed",
        "--onedir",
        "--noconfirm",
        "--clean",
        "--distpath", str(repo_root / "dist"),
        "--workpath", str(repo_root / "build"),
        "--specpath", str(repo_root / "build"),
        "--paths", str(repo_root),
        "--add-data", f"{nicegui_dir}{os.pathsep}nicegui",
        "--collect-all", "webview",
        "--exclude-module", "tkinter",
    ]

    icon = repo_root / ICON_PATH

    if icon.is_file():
        args.extend(["--icon", str(icon)])

    args.append(str(repo_root / ENTRY_SCRIPT))
    return args


def create_portable_zip(repo_root, app_name=APP_NAME):
    """Zip ``dist/<app_name>`` as a portable copy; returns the zip path.

    ``portable.txt`` is written beside the .exe first, so the unzipped folder
    keeps its data in ``<folder>/data`` (``resolve_app_dir`` in
    ``logview/ui/app.py``).  The zip itself lands in ``dist/``.
    """
    repo_root = Path(repo_root)
    app_dir = repo_root / "dist" / app_name

    if not app_dir.is_dir():
        raise SystemExit(
            f"Cannot make the portable zip: {app_dir} does not exist. "
            "Build the .exe first (python tools/build_exe.py)."
        )

    (app_dir / PORTABLE_MARKER).write_text(PORTABLE_MARKER_TEXT, encoding="utf-8")

    zip_path = repo_root / "dist" / PORTABLE_ZIP_NAME

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(app_dir.rglob("*")):
            if path.is_file():
                archive.write(
                    path,
                    (Path(app_name) / path.relative_to(app_dir)).as_posix(),
                )

    return zip_path


def main(argv=None):
    """Run PyInstaller on the entry script of this repository."""
    parser = argparse.ArgumentParser(
        description="Build the Windows LogView .exe (one folder)."
    )
    parser.add_argument(
        "--zip",
        action="store_true",
        help=(
            "also create dist/LogView-win64-portable.zip with a portable.txt "
            "marker (data stays in the app folder)"
        ),
    )
    options = parser.parse_args(argv)

    import PyInstaller.__main__

    repo_root = Path(__file__).resolve().parent.parent
    args = build_args(repo_root)

    print("PyInstaller arguments:")
    for arg in args:
        print(" ", arg)

    PyInstaller.__main__.run(args)

    print(f"Done. The app is in: {repo_root / 'dist' / APP_NAME}")

    if options.zip:
        zip_path = create_portable_zip(repo_root)
        print(f"Portable zip: {zip_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
