"""LogSession: can be created in a temporary folder, closed, and stays inside it."""

from pathlib import Path

from logview.services.session import LogSession


def _snapshot(folder):
    return sorted(p.relative_to(folder).as_posix() for p in Path(folder).rglob("*"))


def test_session_creates_its_folders_only_in_app_dir_and_closes(tmp_path, test_home):
    before = _snapshot(test_home)
    app_dir = tmp_path / "appdata"

    session = LogSession(app_dir)

    assert session.app_dir == app_dir
    assert (app_dir / "parsers").is_dir()
    assert (app_dir / "logp.db").is_file()
    assert session.highlight_rules == []
    assert session.ingest.sources == []
    assert "Auto Detect" in session.parsers.names()
    assert session.db.query("SELECT COUNT(*) FROM logs")[1][0][0] == 0

    session.close()

    assert session.ingest.cancel_event.is_set()
    assert _snapshot(test_home) == before  # nothing created in the (temp) home folder
    assert _snapshot(tmp_path) == ["appdata", "appdata/logp.db", "appdata/parsers"]
