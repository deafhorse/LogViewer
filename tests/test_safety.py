"""Safety checks for the test setup itself: logp.py must only ever touch the temporary home."""

from pathlib import Path


def test_app_dir_is_inside_the_temp_home(logp, test_home):
    app_dir = Path(logp.APP_DIR).resolve()
    assert test_home in app_dir.parents
    assert app_dir == test_home / ".local" / "share" / "logp"


def test_parser_db_and_clean_file_paths_are_inside_app_dir(logp):
    assert logp.PARSER_DIR == logp.APP_DIR / "parsers"
    assert logp.DB_FILE == logp.APP_DIR / "logp.db"
    assert logp.CLEAN_FILE == logp.APP_DIR / "clean.shutdown"


def test_app_and_parser_dirs_were_created_at_import(logp):
    assert logp.APP_DIR.is_dir()
    assert logp.PARSER_DIR.is_dir()


def test_temp_home_is_not_the_real_home(logp, test_home):
    # the real home would normally be a different location than a logp_test_home_* folder
    assert test_home.name.startswith("logp_test_home_")
    assert Path.home().resolve() == test_home


def test_default_database_file_was_not_created_by_the_tests(logp):
    # Database() is always given an explicit path in the tests, so the default file never appears
    assert not logp.DB_FILE.exists()


def test_import_does_not_start_a_tk_window(logp):
    import tkinter

    assert getattr(tkinter, "_default_root", None) is None
