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


import types  # noqa: E402

# ---------------------------------------------------------------------------
# Dual-run harness
#
# A test module opts in with one line at module level:
#
#     pytestmark = pytest.mark.dual
#
# Every test in that module that uses the ``logp`` fixture then runs twice:
# ids ``[reference]`` (the real logp.py) and ``[new]`` (the ``logview``
# package, through the adapter below).  Modules without the marker run once,
# against logp.py only.
#
# The "new" adapter is a plain namespace that lists, by hand, every name moved
# to logview so far.  It never falls back to logp.py: a name that is not
# listed raises AttributeError.  Extend it when a step moves more code.
# ---------------------------------------------------------------------------

IMPLEMENTATIONS = ["reference", "new"]


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "dual: run the module's tests against both logp.py (reference) and logview (new)",
    )


def pytest_generate_tests(metafunc):
    if "logp" in metafunc.fixturenames and metafunc.definition.get_closest_marker("dual"):
        metafunc.parametrize("logp", IMPLEMENTATIONS, indirect=True)


@pytest.fixture(scope="session", autouse=True)
def _pinned_clock():
    """Year-less syslog/Asterisk times ("Dec  2 10:15:03") get the year of the
    reference date.  Pin "now" for the test session so the expected canonical
    times (year 2026) do not depend on the day the tests run; undo at the end."""
    from datetime import datetime

    from logview.core.parsers import timestamps

    from logview.services import ingest

    original = timestamps.current_time
    original_reference = ingest.file_reference_time
    timestamps.current_time = lambda: datetime(2026, 12, 2, 12, 0, 0)
    # the loader reads year-less dates with the file's modification time
    # (3.5b); the test files get today's date, so pin that to the clock too.
    # Tests of the feature itself put ``ingest.mtime_reference`` back.
    ingest.file_reference_time = lambda path: None
    yield
    timestamps.current_time = original
    ingest.file_reference_time = original_reference


def _build_new_namespace():
    from logview.core import paths, readers
    from logview.core.parsers import (
        AsteriskParser,
        AutoParser,
        JSONLogParser,
        ParserRegistry,
        SyslogParser,
        TextLogParser,
        LOG_RE,
    )

    from logview.core import queries
    from logview.core.filter import FilterEngine, FilterParser
    from logview.core.storage import Database

    app_dir = paths.default_app_dir()  # Path.home() is the temp home here
    paths.ensure_dirs(app_dir)
    plugin_dir = paths.parser_dir(app_dir)

    class BoundParserRegistry(ParserRegistry):
        """logview's registry takes the plugin folder as an argument; the
        tests (written for logp.py's global PARSER_DIR) call it without one."""

        def __init__(self, plugin_dir_=plugin_dir):
            super().__init__(plugin_dir_)

    class LogPQueries:
        """Shim for the one LogP method the tests call without a window:
        ``logp.LogP.build_sql_query(stub, expression)`` where stub has a
        ``filters`` attribute.  Delegates to logview.core.queries.  The rest
        of LogP (the Tk window) is not moved and not available here."""

        @staticmethod
        def build_sql_query(self, expression):
            return queries.build_sql_query(self.filters, expression)

    from logview.core import highlight as _highlight
    from logview.core.chartdata import LEVEL_COLORS, ChartData

    # logp.py reads the level colours as LineGraph.COLORS (a UI class).  The
    # tests still use that name, so a one-attribute namespace points it at the
    # moved constant.  No logic.
    line_graph = types.SimpleNamespace(COLORS=LEVEL_COLORS)

    class HighlightManagerShim:
        """Stands in for logp.HighlightManager, which is a Tk class.

        regex/contrast/conditions are the pure functions from
        logview.core.highlight.  apply() calls the pure spans() and turns each
        span into the same ``tag_add(tag, "<line>.0 + N chars", ...)`` call that
        logp.py makes on the text widget.  rules/counter/remove/clear are the
        trivial list handling of logp.py.  add() (colour picker) is not moved.
        """

        regex = staticmethod(_highlight.regex)
        contrast = staticmethod(_highlight.contrast)
        conditions = staticmethod(_highlight.conditions)

        def __init__(self, app):
            self.app = app
            self.rules = []
            self.counter = 0

        def remove(self, rule):
            if rule in self.rules:
                self.rules.remove(rule)

        def clear(self):
            self.rules.clear()

        def apply(self, line, text):
            for start, end, rule in _highlight.spans(text, self.rules, self.app.filters):
                self.app.log_text.tag_add(
                    rule["tag"],
                    f"{line}.0 + {start} chars",
                    f"{line}.0 + {end} chars",
                )

    LogPQueries.graph_query = staticmethod(queries.build_graph_query)

    from logview.services import ingest as _ingest

    def source_manager(app):
        """Stands in for logp.SourceManager(app): the same stub app (the
        tests' stand-in for the Tk window) is mapped member by member onto
        the callbacks of logview.services.ingest.Ingest.  Wiring only.
        Lambdas read the stub's members at call time, like logp.py did."""
        return _ingest.Ingest(
            app.db,
            app.parser_registry,
            on_source_added=lambda source, parser_name: app.source_tree.insert(
                "", "end", values=(source, parser_name)
            ),
            on_sources_cleared=lambda: [
                app.source_tree.delete(item) for item in app.source_tree.get_children()
            ],
            on_status=lambda text: app.status.set(text),
            on_error=lambda title, message: app.error(title, message),
            on_loaded=lambda total: app.loaded(total),
            on_refresh=lambda: app.refresh(),
            schedule=lambda fn, *args: app.root.after(0, lambda: fn(*args)),
            live_tail=lambda: app.live_tail,
        )

    class NewNamespace(types.SimpleNamespace):
        """Same as a plain namespace, plus ``time``: tests patch ``logp.time``
        (logp.py's ``import time``); here that must reach the ``time`` name
        used inside logview.services.ingest.  Pass-through only."""

        @property
        def time(self):
            return _ingest.time

        @time.setter
        def time(self, value):
            _ingest.time = value

    return NewNamespace(
        SourceManager=source_manager,
        ChartData=ChartData,
        LineGraph=line_graph,
        HighlightManager=HighlightManagerShim,
        APP_DIR=app_dir,
        DB_FILE=paths.db_file(app_dir),
        CLEAN_FILE=paths.clean_file(app_dir),
        PARSER_DIR=plugin_dir,
        COMPRESSED=paths.COMPRESSED,
        LOG_RE=LOG_RE,
        TextLogParser=TextLogParser,
        JSONLogParser=JSONLogParser,
        AutoParser=AutoParser,
        AsteriskParser=AsteriskParser,
        SyslogParser=SyslogParser,
        ParserRegistry=BoundParserRegistry,
        SourceReader=readers.SourceReader,
        Database=Database,
        FilterParser=FilterParser,
        FilterEngine=FilterEngine,
        LogP=LogPQueries,
    )


_new_namespace = None


@pytest.fixture(scope="session")
def logp(request):
    """The implementation under test: logp.py ("reference") or logview ("new")."""
    global _new_namespace
    if getattr(request, "param", "reference") == "new":
        if _new_namespace is None:
            _new_namespace = _build_new_namespace()
        return _new_namespace
    return _logp


@pytest.fixture
def is_new(logp):
    """True when the dual-run is on the logview side (Phase 3 behaviour)."""
    return logp is not _logp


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
