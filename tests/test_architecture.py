# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Layering rules for the ``logview`` package, enforced by reading the code.

Why this exists, in plain terms: the "core" (parsing, storage, filtering,
highlighting, chart data) must keep working without any screen - from a
script, a test, or a future command-line tool.  So it may not depend on the
services layer, on the NiceGUI user interface, or on tkinter.  The same
goes one level up: "services" (background loading and tailing) may use the
core but not the user interface.

    logview.core      <- standard library + logview.core only
    logview.services  <- standard library + logview.core + logview.services
    logview.ui        <- anything, except logp (the old script) and tkinter

Nothing in the package may import ``logp`` or ``tkinter``.  tkinter was retired
with the old file pickers (ADR-0004, which supersedes ADR-0002), so no module
in ``logview`` may use it - not even the shared dialog result module.

The check is static: every ``.py`` file is parsed with ``ast`` and its import
statements are collected; no module is actually imported or run.
"""

import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = ROOT / "logview"

FORBIDDEN_EVERYWHERE = ("logp", "tkinter")
"""Never imported anywhere in ``logview``: the old script, and tkinter (ADR-0004)."""

ALLOWED_PREFIXES = {
    "core": ("logview.core",),
    "services": ("logview.core", "logview.services"),
    "ui": None,  # None = no restriction beyond FORBIDDEN_EVERYWHERE
}


def _module_name(path):
    """Dotted module name of a file under the repo root."""
    rel = path.relative_to(ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts), path.name == "__init__.py"


def _is_under(name, prefix):
    return name == prefix or name.startswith(prefix + ".")


def collect_imports(source, module, is_package):
    """Absolute module names imported by ``source`` (a module's code)."""
    tree = ast.parse(source)
    package = module if is_package else module.rpartition(".")[0]
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base_parts = package.split(".") if package else []
                keep = len(base_parts) - (node.level - 1)
                base = ".".join(base_parts[: max(keep, 0)])
                if node.module:
                    base = f"{base}.{node.module}" if base else node.module
            else:
                base = node.module or ""
            found.append(base)
            # "from logview.services import x" may name a submodule:
            for alias in node.names:
                if alias.name != "*":
                    found.append(f"{base}.{alias.name}")
    return found


def violations(source, module, is_package=False):
    """List of ``(imported_name, reason)`` breaking the layering rules."""
    layer = module.split(".")[1] if module.startswith("logview.") else None
    allowed = ALLOWED_PREFIXES.get(layer)
    bad = []
    seen = set()
    for name in collect_imports(source, module, is_package):
        top = name.split(".")[0]
        if name in seen:
            continue
        seen.add(name)
        if top in FORBIDDEN_EVERYWHERE:
            bad.append((name, f"{top} is forbidden anywhere in logview"))
            continue
        if allowed is None or top in sys.stdlib_module_names:
            continue
        if not any(_is_under(name, prefix) for prefix in allowed):
            # "from logview.core import x" yields the extra candidate
            # "logview.core.x", already allowed; a name only fails when no
            # allowed prefix covers it.
            bad.append((name, f"layer '{layer}' may not import it"))
    return bad


def _package_files():
    return sorted(PACKAGE_DIR.rglob("*.py"))


@pytest.mark.parametrize(
    "path",
    _package_files(),
    ids=lambda p: p.relative_to(ROOT).as_posix(),
)
def test_layering(path):
    module, is_package = _module_name(path)
    bad = violations(path.read_text(encoding="utf-8"), module, is_package)
    assert not bad, "\n".join(
        f"{path.relative_to(ROOT).as_posix()} imports {name}: {why}"
        for name, why in bad
    )


def test_package_files_found():
    assert _package_files(), "no .py files found under logview/"


def test_checker_catches_violations():
    # core file importing tkinter, the services layer, and a third party
    src = "import tkinter\nfrom logview.services import x\nimport nicegui\n"
    names = {n for n, _ in violations(src, "logview.core.demo")}
    assert "tkinter" in names
    assert "logview.services" in names
    assert "nicegui" in names

    # services file importing the UI, via a relative import
    names = {n for n, _ in violations("from ..ui import page\n", "logview.services.demo")}
    assert "logview.ui" in names

    # logp is forbidden even in ui; NiceGUI there is fine
    assert violations("import logp\n", "logview.ui.demo")
    assert not violations("import nicegui\nfrom logview.core import x\n", "logview.ui.demo")

    # a clean core file passes (stdlib + relative core import)
    assert not violations("import os\nfrom .paths import COMPRESSED\n", "logview.core.demo")


def test_native_dialog_does_not_import_tkinter():
    """ADR-0004: the shared result module no longer depends on tkinter."""
    adapter = PACKAGE_DIR / "ui" / "native_dialog.py"
    assert adapter.is_file(), "the shared dialog result module is missing"
    source = adapter.read_text(encoding="utf-8")
    assert not violations(source, "logview.ui.native_dialog")
    names = collect_imports(source, "logview.ui.native_dialog", False)
    assert not [name for name in names if name.split(".")[0] == "tkinter"]


def test_no_module_in_logview_imports_tkinter():
    """ADR-0004 (supersedes ADR-0002): tkinter is forbidden in every logview module."""
    checked = []

    for path in _package_files():
        module, is_package = _module_name(path)
        source = path.read_text(encoding="utf-8")
        names = collect_imports(source, module, is_package)
        assert not [name for name in names if name.split(".")[0] == "tkinter"], (
            path.relative_to(ROOT).as_posix()
        )
        checked.append(path)

    assert checked, "no .py files found under logview/"

    # the checker itself still catches tkinter in every layer
    for module in (
        "logview.core.demo",
        "logview.services.demo",
        "logview.ui.main_page",
        "logview.ui.toolbar",
    ):
        assert violations("import tkinter\n", module), module

    assert violations("from tkinter import filedialog\n", "logview.ui.main_page")

    # other ui modules may use the shared result type without gaining tkinter access
    assert not violations(
        "from logview.ui import native_dialog\n", "logview.ui.main_page"
    )
