# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Locations of the application's files.

Nothing here touches the disk when imported. Paths are computed from
Path.home() at call time; folders are created only by ensure_dirs().
Layout is identical to logp.py: ~/.local/share/logp with logp.db,
clean.shutdown and a parsers folder.
"""

import os
from pathlib import Path

COMPRESSED = (".gz", ".bz2", ".xz", ".zip")

DATA_DIR_ENV = "LOGVIEW_DATA_DIR"
"""Environment variable that overrides the application data folder."""


def default_app_dir():
    """Application data folder (not created).

    ``LOGVIEW_DATA_DIR`` overrides the location for tests and portable
    installs; an empty value means the normal location.
    """
    value = os.environ.get(DATA_DIR_ENV, "").strip()

    if value:
        return Path(value).expanduser()

    return Path.home() / ".local" / "share" / "logp"


def workspaces_dir(app_dir=None):
    """Folder of the saved Named Workspaces inside ``app_dir``."""
    return Path(app_dir if app_dir is not None else default_app_dir()) / "workspaces"


def db_file(app_dir=None):
    """Path of the SQLite database inside app_dir."""
    return Path(app_dir if app_dir is not None else default_app_dir()) / "logp.db"


LOGVIEW_DB_NAME = "logview.db"
"""Database file of the NiceGUI app (the old Tk app keeps using logp.db)."""


def logview_db_file(app_dir=None):
    """Path of the NiceGUI app's own database inside app_dir."""
    return Path(app_dir if app_dir is not None else default_app_dir()) / LOGVIEW_DB_NAME


FILTERS_NAME = "filters.json"
"""Saved filters and filter history of the NiceGUI app."""


def filters_file(app_dir=None):
    """Path of the saved-filters file inside app_dir."""
    return Path(app_dir if app_dir is not None else default_app_dir()) / FILTERS_NAME


def clean_file(app_dir=None):
    """Path of the clean-shutdown marker inside app_dir."""
    return Path(app_dir if app_dir is not None else default_app_dir()) / "clean.shutdown"


def parser_dir(app_dir=None):
    """Path of the parser plugin folder inside app_dir."""
    return Path(app_dir if app_dir is not None else default_app_dir()) / "parsers"


def ensure_dirs(app_dir=None):
    """Create the app folder and the parser plugin folder if missing.

    Returns the app folder as a Path.
    """
    app_dir = Path(app_dir if app_dir is not None else default_app_dir())
    app_dir.mkdir(parents=True, exist_ok=True)
    parser_dir(app_dir).mkdir(parents=True, exist_ok=True)
    return app_dir
