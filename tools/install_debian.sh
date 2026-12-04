#!/usr/bin/env bash
# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
#
# Install LogView for the current user on Debian 13 (or another Linux):
#
#     bash tools/install_debian.sh
#
# Everything stays under ~/.local and ~/.config; no administrator rights and
# no system-wide change are needed.
# Layout:
#   ~/.local/share/logview/venv          private Python environment
#   ~/.local/bin/logview                 command that starts the app
#   ~/.local/share/applications/logview.desktop
#   ~/.local/share/icons/hicolor/scalable/apps/logview.svg
#
# Remove it again with: rm -rf ~/.local/share/logview
#                       rm -f ~/.local/bin/logview \
#                             ~/.local/share/applications/logview.desktop \
#                             ~/.local/share/icons/hicolor/scalable/apps/logview.svg

set -euo pipefail

MIN_PYTHON_MAJOR=3
MIN_PYTHON_MINOR=13

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
PYTHON="${PYTHON:-python3}"

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$DATA_HOME/logview"
VENV="$APP_DIR/venv"
BIN_DIR="$HOME/.local/bin"
DESKTOP_DIR="$DATA_HOME/applications"
ICON_DIR="$DATA_HOME/icons/hicolor/scalable/apps"

say() {
    printf '%s\n' "$*"
}

fail() {
    printf 'Error: %s\n' "$*" >&2
    exit 1
}

if ! command -v "$PYTHON" >/dev/null 2>&1; then
    fail "Python was not found ('$PYTHON'). Install Python 3.13 and its venv package first (Debian: python3 and python3-venv)."
fi

if ! "$PYTHON" - "$MIN_PYTHON_MAJOR" "$MIN_PYTHON_MINOR" <<'PYCHECK'
import sys
raise SystemExit(0 if sys.version_info >= (int(sys.argv[1]), int(sys.argv[2])) else 1)
PYCHECK
then
    found="$("$PYTHON" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
    fail "LogView needs Python ${MIN_PYTHON_MAJOR}.${MIN_PYTHON_MINOR} or newer; '$PYTHON' is $found. Debian 13 ships Python 3.13."
fi

say "Installing LogView into $APP_DIR"

mkdir -p "$APP_DIR" "$BIN_DIR" "$DESKTOP_DIR" "$ICON_DIR"

if [ ! -x "$VENV/bin/python" ]; then
    say "Creating the private Python environment..."
    if ! "$PYTHON" -m venv "$VENV"; then
        fail "The Python environment could not be created. On Debian, install the python3-venv package first."
    fi
fi

say "Installing the app and its dependencies (this downloads them once)..."
"$VENV/bin/python" -m pip install --upgrade pip >/dev/null
"$VENV/bin/python" -m pip install --upgrade "$REPO_ROOT"

cat > "$BIN_DIR/logview" <<WRAPPER
#!/usr/bin/env bash
# Created by LogView's tools/install_debian.sh - safe to delete.
exec "$VENV/bin/logview" "\$@"
WRAPPER
chmod 755 "$BIN_DIR/logview"

install -m 644 "$REPO_ROOT/packaging/linux/logview.desktop" "$DESKTOP_DIR/logview.desktop"
install -m 644 "$REPO_ROOT/packaging/assets/logview.svg" "$ICON_DIR/logview.svg"

# Refresh the desktop menu and icon cache where the tools exist; they are
# optional and never fail the install.
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
fi

say ""
say "Done. Start LogView with: logview"
say "Or choose LogView in your application menu, or right-click a log file."
say "Log files are opened locally; nothing is uploaded."

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *)
        say ""
        say "Note: $BIN_DIR is not in PATH for this shell."
        say "Add it once (then log out and in):"
        say "  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.bashrc"
        ;;
esac
