"""logview.core.paths: no side effects on import, same layout as logp.py,
and the dual-run "new" side must never fall back to logp.py."""

import importlib
import pkgutil
import sys
from pathlib import Path

import pytest


def _snapshot(home):
    return sorted(str(p.relative_to(home)) for p in Path(home).rglob("*"))


def test_import_of_logview_creates_no_folders(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for name in [m for m in sys.modules if m == "logview" or m.startswith("logview.")]:
        monkeypatch.delitem(sys.modules, name)

    import logview
    import logview.core

    for info in pkgutil.walk_packages(logview.__path__, "logview."):
        importlib.import_module(info.name)

    assert _snapshot(tmp_path) == []


def test_ensure_dirs_creates_folders(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    from logview.core import paths

    app_dir = paths.default_app_dir()
    assert app_dir == tmp_path / ".local" / "share" / "logp"
    assert not app_dir.exists()

    assert paths.ensure_dirs(app_dir) == app_dir
    assert app_dir.is_dir()
    assert (app_dir / "parsers").is_dir()
    # calling again is harmless
    paths.ensure_dirs(app_dir)


def test_ensure_dirs_uses_given_folder(tmp_path):
    from logview.core import paths

    target = tmp_path / "custom"
    paths.ensure_dirs(target)
    assert (target / "parsers").is_dir()


def test_paths_match_logp_layout(tmp_path, monkeypatch, test_home):
    import logp as ref
    from logview.core import paths

    # the real (test-home) logp.py values, expressed relative to the home folder
    assert ref.APP_DIR == test_home / ".local" / "share" / "logp"

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    app_dir = paths.default_app_dir()
    assert app_dir.relative_to(tmp_path) == ref.APP_DIR.relative_to(test_home)
    assert paths.db_file(app_dir).relative_to(app_dir) == ref.DB_FILE.relative_to(ref.APP_DIR)
    assert paths.clean_file(app_dir).relative_to(app_dir) == ref.CLEAN_FILE.relative_to(ref.APP_DIR)
    assert paths.parser_dir(app_dir).relative_to(app_dir) == ref.PARSER_DIR.relative_to(ref.APP_DIR)
    assert paths.COMPRESSED == ref.COMPRESSED


@pytest.mark.dual
def test_new_side_does_not_fall_back_to_logp(logp, request):
    if request.node.callspec.params["logp"] == "reference":
        assert logp.ParserDialog  # still the real module
        return
    # names that have not been moved to logview yet must not resolve
    with pytest.raises(AttributeError):
        logp.ParserDialog
    with pytest.raises(AttributeError):
        logp.LineGraph.draw
    with pytest.raises(AttributeError):
        logp.LogP.export_csv
    assert not hasattr(logp, "main")
