# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""``python -m logview`` starts the log viewer in its own window (or ``--browser``)."""

import multiprocessing
import sys

from logview.ui.app import main

if __name__ == "__main__":
    # NiceGUI starts the desktop window in a child process; a frozen .exe needs
    # this call first so the child does not start the whole app again.
    multiprocessing.freeze_support()
    sys.exit(main())
