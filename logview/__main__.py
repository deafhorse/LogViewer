# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""``python -m logview`` starts the log viewer in the browser."""

import sys

from logview.ui.app import main

if __name__ == "__main__":
    sys.exit(main())
