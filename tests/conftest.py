"""Shared test setup.

Importing logp.py has a side effect: it creates ~/.local/share/logp and a
parsers folder inside the user's home directory.  To keep the real home folder
untouched we point USERPROFILE and HOME at a temporary directory *before* the
first import of logp.  The temp directory is removed when the test run ends.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(__file__).resolve().parent / "data"

# Must happen before "import logp" (Path.home() is evaluated at import time).
TEST_HOME = Path(tempfile.mkdtemp(prefix="logp_test_home_")).resolve()
os.environ["USERPROFILE"] = str(TEST_HOME)
os.environ["HOME"] = str(TEST_HOME)
os.environ.pop("HOMEDRIVE", None)
os.environ.pop("HOMEPATH", None)

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import logp as _logp  # noqa: E402


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(TEST_HOME, ignore_errors=True)


@pytest.fixture(scope="session")
def logp():
    """The imported logp.py module (reference implementation)."""
    return _logp


@pytest.fixture(scope="session")
def test_home():
    """The temporary home directory logp.py was imported with."""
    return TEST_HOME


@pytest.fixture(scope="session")
def data_dir():
    """Folder with the synthetic sample logs."""
    return DATA_DIR


@pytest.fixture
def engine(logp):
    return logp.FilterEngine()


@pytest.fixture
def db(logp, tmp_path):
    """A fresh, empty Database in a temporary folder."""
    database = logp.Database(tmp_path / "test.db")
    yield database
    try:
        database.close()
    except Exception:
        pass


def read_rows(logp_module, path, parser=None):
    """Read a file with SourceReader and parse every line (skipping None)."""
    parser = parser or logp_module.AutoParser()
    reader = logp_module.SourceReader()
    source = str(path)
    rows = []
    for line in reader.lines(source):
        row = parser.parse(line, source)
        if row:
            rows.append(row)
    return rows


@pytest.fixture
def load_rows(logp):
    """Callable: load_rows(path, parser=None) -> list of parsed row tuples."""

    def _load(path, parser=None):
        return read_rows(logp, path, parser)

    return _load
