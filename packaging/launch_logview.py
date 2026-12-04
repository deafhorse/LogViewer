# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Entry script of the Windows .exe: the same start as ``python -m logview``.

``tools/build_exe.py`` turns this file into ``dist/LogView/LogView.exe``
(one folder, windowed, no console).  See ADR-0004.
"""

import multiprocessing
import sys

from logview.ui.app import main

if __name__ == "__main__":
    # NiceGUI starts the desktop window in a child process; a frozen .exe needs
    # this call first so the child does not start the whole app again.
    multiprocessing.freeze_support()
    sys.exit(main())
