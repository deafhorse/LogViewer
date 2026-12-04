# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Tests of the Windows .exe build (ADR-0004, step 6.2) - no build is run here.

``tools/build_exe.py`` is loaded from its file and only ``build_args()`` is
called, so the PyInstaller arguments are checked without building anything.
"""

import importlib.util
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BUILD_SCRIPT = ROOT / "tools" / "build_exe.py"
ENTRY_SCRIPT = ROOT / "packaging" / "launch_logview.py"


def load_build_module():
    spec = importlib.util.spec_from_file_location("build_exe", BUILD_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def build():
    return load_build_module()


def value_after(args, flag):
    return args[args.index(flag) + 1]


# ---- build_args ------------------------------------------------------------


def test_build_is_windowed_one_folder_and_clean(build):
    args = build.build_args(ROOT, nicegui_dir=ROOT / "fake-nicegui")

    assert value_after(args, "--name") == "LogView"
    for flag in ("--windowed", "--onedir", "--noconfirm", "--clean"):
        assert flag in args, flag


def test_build_all_arguments_are_strings(build):
    args = build.build_args(ROOT, nicegui_dir=ROOT / "fake-nicegui")

    assert all(isinstance(arg, str) for arg in args)


def test_build_adds_the_whole_nicegui_folder_as_data(build, tmp_path):
    nicegui_dir = tmp_path / "nicegui"
    args = build.build_args(ROOT, nicegui_dir=nicegui_dir)

    assert value_after(args, "--add-data") == f"{nicegui_dir}{os.pathsep}nicegui"


def test_build_finds_the_installed_nicegui_folder(build):
    pytest.importorskip("nicegui")

    args = build.build_args(ROOT)

    data = value_after(args, "--add-data")
    folder, _, target = data.rpartition(os.pathsep)
    assert target == "nicegui"
    assert (Path(folder) / "__init__.py").is_file()


def test_build_excludes_tkinter_and_collects_pywebview(build):
    args = build.build_args(ROOT, nicegui_dir=ROOT / "fake-nicegui")

    assert value_after(args, "--exclude-module") == "tkinter"
    assert value_after(args, "--collect-all") == "webview"


def test_build_keeps_its_output_inside_the_repo(build):
    args = build.build_args(ROOT, nicegui_dir=ROOT / "fake-nicegui")

    assert value_after(args, "--paths") == str(ROOT)
    assert value_after(args, "--distpath") == str(ROOT / "dist")
    assert value_after(args, "--workpath") == str(ROOT / "build")
    assert value_after(args, "--specpath") == str(ROOT / "build")


def test_build_entry_script_is_the_launcher_and_comes_last(build):
    args = build.build_args(ROOT, nicegui_dir=ROOT / "fake-nicegui")

    assert args[-1] == str(ENTRY_SCRIPT)
    assert ENTRY_SCRIPT.is_file()


# ---- the entry script ------------------------------------------------------


def test_entry_script_calls_freeze_support_before_main():
    source = ENTRY_SCRIPT.read_text(encoding="utf-8")

    freeze = source.index("multiprocessing.freeze_support()")
    run = source.index("sys.exit(main())")
    assert freeze < run
    assert 'if __name__ == "__main__":' in source
    assert "from logview.ui.app import main" in source


# ---- ignored build output --------------------------------------------------


def test_build_output_is_ignored_by_git():
    lines = {
        line.strip()
        for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    }

    assert {"build/", "dist/", "*.spec"} <= lines
