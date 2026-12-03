# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Benchmark for big logs (steps 3.4, 3.8b).  Not a test: it prints numbers.

    .venv\\Scripts\\python tools\\bench.py [--profile default|long-lines] [--lines N] [--keep]
    .venv\\Scripts\\python tools\\bench.py --profile long-lines --cprofile

What it does (all in fresh temp folders, never the real app folder):
  1. writes a synthetic main log (``--lines`` lines) and a smaller syslog-style
     file (RFC 5737 addresses only, deterministic); ``--profile long-lines``
     generates a ~150 MB / 200k-line realistic IT support workload mixing
     normal lines, multi-KB JSON/XML/SIP payloads, stack-trace continuations
     and occasional 50 KB - 200 KB single lines;
  2. loads both through ``LogSession.for_app`` with Auto Detect and measures
     load time, lines/s, database size and Python peak memory (tracemalloc
     counts Python allocations only, not SQLite's own memory);
  3. runs ``search("")`` from the main thread while the load is running;
  4. after the load, times typical searches and counts (median of 3).
"""

import argparse
import cProfile
import io
import platform
import pstats
import random
import shutil
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
import tracemalloc
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from logview.services.events import ingest_callbacks  # noqa: E402
from logview.services.session import LogSession  # noqa: E402

LEVELS = (
    ("INFO", 80),
    ("DEBUG", 10),
    ("WARNING", 6),
    ("ERROR", 3.9),
    ("FATAL", 0.1),
)
COMPONENTS = (
    "gateway", "scheduler", "billing", "auth-service", "mediaproxy",
    "dbpool", "cache", "notifier", "router", "audit",
)
ADDRESSES = tuple(
    f"{net}.{host}"
    for net in ("192.0.2", "198.51.100", "203.0.113")
    for host in (1, 7, 23, 42, 77, 101, 150, 200, 254)
)
MESSAGES = (
    "request completed in {n} ms from {ip}",
    "connection from {ip} accepted",
    "retrying upstream {ip} after timeout",
    "cache miss for key user:{n}",
    "session {n} refreshed for {ip}",
    "queue depth {n}",
    "health check ok on {ip}",
    "write to {ip} failed: connection reset",
)
RARE_WORD = "zq-rare-7731"
RARE_EVERY = 50_000
SYSLOG_HOSTS = ("edge01", "edge02", "core01")
SYSLOG_PROCS = ("sshd", "cron", "kernel", "ntpd", "postfix")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

PROFILES = ("default", "long-lines")
DEFAULT_LINES = {
    "default": 1_000_000,
    "long-lines": 200_000,
}

# Reusable synthetic payload fragments (RFC 5737 addresses & invented names only)
_XML_ITEM = (
    '<event host="svc-alpha.example.test" peer="192.0.2.42" '
    'code="200" region="eu-west-demo" detail="upstream-sync-ok"/>'
)
_SIP_HEADER = (
    "Via: SIP/2.0/UDP 198.51.100.23:5060;branch=z9hG4bK-demo-01;rport | "
    "From: <sip:agent01@pbx-node01.example.test>;tag=demo42 | "
    "To: <sip:trunk02@203.0.113.77:5060> | "
    "Route: <sip:edge01.example.test;lr> | "
)
_JSON_BLOB_UNIT = (
    "node=worker-07.example.test,peer=203.0.113.101,status=ok,"
    "latency_ms=14,retries=0,shard=demo-3;"
)
_TRACE_FRAMES = (
    "com.example.support.GatewayException: upstream timeout on 192.0.2.77",
    "\tat com.example.support.Router.dispatch(Router.java:142)",
    "\tat com.example.support.PoolClient.send(PoolClient.java:88)",
    "\tat com.example.support.Worker.handle(Worker.java:219)",
    "Caused by: java.io.IOException: connection reset by 198.51.100.150",
)


class Sink:
    """Records ingest events; ``loaded`` is set when the load is finished."""

    def __init__(self):
        self.events = []
        self.loaded = threading.Event()

    def put(self, event):
        self.events.append(event)

        if event.kind == "loaded":
            self.loaded.set()


def write_text_log(path, lines, seed=1):
    rnd = random.Random(seed)
    names = [n for n, _ in LEVELS]
    weights = [w for _, w in LEVELS]
    now = datetime(2026, 1, 1, 0, 0, 0)

    with open(path, "w", encoding="utf-8", newline="\n") as out:
        for i in range(lines):
            now += timedelta(milliseconds=rnd.randint(1, 40))
            level = rnd.choices(names, weights)[0]
            message = rnd.choice(MESSAGES).format(
                n=rnd.randint(1, 99999), ip=rnd.choice(ADDRESSES)
            )

            if i % 5000 == 4999:
                message += " | detail: " + "x" * rnd.randint(300, 900)

            if i % RARE_EVERY == RARE_EVERY // 7:
                message += " " + RARE_WORD  # a rare word: 20 hits in 1M lines

            out.write(
                f"{now:%Y-%m-%d %H:%M:%S}.{now.microsecond // 1000:03d} "
                f"{level} [{rnd.choice(COMPONENTS)}] {message}\n"
            )


def write_syslog(path, lines, seed=2):
    rnd = random.Random(seed)
    now = datetime(2026, 1, 1, 0, 0, 0)

    with open(path, "w", encoding="utf-8", newline="\n") as out:
        for _ in range(lines):
            now += timedelta(seconds=rnd.randint(0, 3))
            out.write(
                f"{MONTHS[now.month - 1]} {now.day:2d} {now:%H:%M:%S} "
                f"{rnd.choice(SYSLOG_HOSTS)} {rnd.choice(SYSLOG_PROCS)}"
                f"[{rnd.randint(100, 9999)}]: peer {rnd.choice(ADDRESSES)} "
                f"status {rnd.randint(0, 9)}\n"
            )


def write_long_lines_log(path, lines, seed=3):
    """Realistic IT support log with mixed line lengths (~150 MB at 200k lines):
    normal lines, multi-KB XML/SIP/JSON payloads, multi-line stack traces, and
    occasional very long single lines (55 KB - 195 KB).  Synthetic RFC 5737
    addresses and invented names only."""
    rnd = random.Random(seed)
    names = [n for n, _ in LEVELS]
    weights = [w for _, w in LEVELS]
    now = datetime(2026, 1, 1, 0, 0, 0)

    xml_payloads = tuple(
        "<batch>" + _XML_ITEM * reps + "</batch>"
        for reps in (14, 18, 22, 26)
    )
    sip_payloads = tuple(_SIP_HEADER * reps for reps in (9, 12, 15))
    json_payloads = tuple(_JSON_BLOB_UNIT * reps for reps in (22, 28, 34))
    huge_xml = tuple(
        "<soap-dump>" + _XML_ITEM * reps + "</soap-dump>"
        for reps in (500, 850, 1250, 1750)  # ~56 KB, ~96 KB, ~141 KB, ~198 KB
    )
    huge_json = tuple(
        _JSON_BLOB_UNIT * reps
        for reps in (640, 1080, 1580, 2200)  # ~56 KB, ~95 KB, ~139 KB, ~194 KB
    )

    trace_left = 0

    with open(path, "w", encoding="utf-8", newline="\n") as out:
        for i in range(lines):
            if trace_left > 0:
                frame = _TRACE_FRAMES[len(_TRACE_FRAMES) - trace_left]
                trace_left -= 1
                out.write(f"{frame}\n")
                continue

            now += timedelta(milliseconds=rnd.randint(1, 40))
            ts = f"{now:%Y-%m-%d %H:%M:%S}.{now.microsecond // 1000:03d}"
            level = rnd.choices(names, weights)[0]
            comp = rnd.choice(COMPONENTS)
            ip = rnd.choice(ADDRESSES)
            rare = (" " + RARE_WORD) if (i % RARE_EVERY == RARE_EVERY // 7) else ""

            if i % 1000 == 50:
                # Very long single line: 55 KB - 200 KB
                slot = (i // 1000) % 4
                if (i // 1000) % 2 == 0:
                    out.write(
                        f"{ts} {level} [{comp}] soap response from {ip} "
                        f"payload={huge_xml[slot]}{rare}\n"
                    )
                else:
                    out.write(
                        f'{{"timestamp":"{ts}","level":"{level}",'
                        f'"service":"{comp}","peer":"{ip}",'
                        f'"message":"diagnostic snapshot{rare}",'
                        f'"blob":"{huge_json[slot]}"}}\n'
                    )
                continue

            if i % 250 == 190 and i + len(_TRACE_FRAMES) < lines:
                out.write(
                    f"{ts} ERROR [{comp}] request timeout from {ip} "
                    f"while syncing session {i}{rare}\n"
                )
                trace_left = len(_TRACE_FRAMES)
                continue

            roll = i % 100
            if roll < 10:
                out.write(
                    f"{ts} {level} [{comp}] xml payload from {ip} "
                    f"{xml_payloads[i % len(xml_payloads)]}{rare}\n"
                )
            elif roll < 18:
                out.write(
                    f"{ts} {level} [{comp}] sip invite from {ip} "
                    f"{sip_payloads[i % len(sip_payloads)]}{rare}\n"
                )
            elif roll < 25:
                out.write(
                    f'{{"timestamp":"{ts}","level":"{level}",'
                    f'"service":"{comp}","peer":"{ip}","req_id":{i},'
                    f'"message":"api call completed for {ip}{rare}",'
                    f'"payload":"{json_payloads[i % len(json_payloads)]}"}}\n'
                )
            else:
                message = rnd.choice(MESSAGES).format(
                    n=rnd.randint(1, 99999), ip=ip
                )
                out.write(f"{ts} {level} [{comp}] {message}{rare}\n")


def timed(fn, runs=3):
    """Median seconds of ``runs`` calls and the last result."""
    times = []
    result = None

    for _ in range(runs):
        start = time.perf_counter()
        result = fn()
        times.append(time.perf_counter() - start)

    return statistics.median(times), result


def count_rows(session, filter_text=""):
    """Plain COUNT(*) with the same WHERE that search() builds."""
    where, params = session.filters.compile(filter_text)
    sql = "SELECT COUNT(*) AS n FROM logs"

    if where:
        sql += f" WHERE {where}"

    _, rows = session.db.query(sql, params)

    return rows[0]["n"]


def human_size(size):
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{size} B"

        size /= 1024


def run(lines=None, keep=False, out=print, timeout=3600, trace_memory=True,
        fts=True, profile="default"):
    """Run the benchmark; returns a dict of the measurements."""
    if profile not in PROFILES:
        raise ValueError(f"Unknown profile {profile!r}; expected one of {PROFILES}")

    if lines is None:
        lines = DEFAULT_LINES[profile]

    data_dir = Path(tempfile.mkdtemp(prefix="logp_bench_data_"))
    app_dir = Path(tempfile.mkdtemp(prefix="logp_bench_app_"))
    result = {}
    session = None

    try:
        sys_lines = max(10, lines // 20)
        if profile == "long-lines":
            text_path = data_dir / "app_long_lines.log"
        else:
            text_path = data_dir / "app_service.log"
        sys_path = data_dir / "edge_syslog.log"

        start = time.perf_counter()
        if profile == "long-lines":
            write_long_lines_log(text_path, lines)
        else:
            write_text_log(text_path, lines)
        write_syslog(sys_path, sys_lines)
        text_bytes = text_path.stat().st_size
        sys_bytes = sys_path.stat().st_size
        input_bytes = text_bytes + sys_bytes
        out(f"Profile: {profile}")
        out(f"Generated in {time.perf_counter() - start:.1f} s")
        out(f"  {text_path.name}: {lines} lines, "
            f"{human_size(text_bytes)}")
        out(f"  {sys_path.name}: {sys_lines} lines, "
            f"{human_size(sys_bytes)}")

        sink = Sink()
        if trace_memory:
            tracemalloc.start()
        session = LogSession.for_app(
            app_dir=app_dir, **ingest_callbacks(sink)
        )
        # the index is measured on its own below: off during the load, so the
        # load time and the "before" numbers are plain
        session.db.use_fts = False

        load_start = time.perf_counter()
        session.ingest.add([str(text_path), str(sys_path)], "Auto Detect")

        during = []

        wal_file = app_dir / "logview.db-wal"
        wal_peak = 0

        while not sink.loaded.wait(0.05):
            try:
                wal_peak = max(wal_peak, wal_file.stat().st_size)
            except OSError:
                pass

            t0 = time.perf_counter()
            res = session.search("", limit=1000)
            during.append(
                (time.perf_counter() - load_start,
                 time.perf_counter() - t0, len(res.rows))
            )

            if time.perf_counter() - load_start > timeout:
                raise TimeoutError("Load did not finish in time.")

        load_time = time.perf_counter() - load_start
        peak = None

        if tracemalloc.is_tracing():
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()

        errors = [e for e in sink.events if e.kind == "error"]
        total_rows = count_rows(session)

        db_files = [
            p for p in app_dir.iterdir()
            if p.name.startswith("logview.db")
        ]
        db_size = sum(p.stat().st_size for p in db_files)

        result.update(
            profile=profile,
            input_bytes=input_bytes,
            lines=lines + sys_lines,
            rows=total_rows,
            load_seconds=load_time,
            lines_per_second=(lines + sys_lines) / load_time,
            mb_per_second=(input_bytes / (1024 * 1024)) / load_time,
            db_bytes=db_size,
            peak_bytes=peak,
            during_search=during,
            wal_peak_bytes=wal_peak,
            errors=len(errors),
        )

        deep = min(500_000, max(0, total_rows // 2))
        cases = [
            ("search('') first page", lambda: session.search("", limit=1000)),
            ("search level=ERROR",
             lambda: session.search("level=ERROR", limit=1000)),
            ("search text 'timeout'",
             lambda: session.search("timeout", limit=1000)),
            ("search source=*syslog*",
             lambda: session.search("source=*syslog*", limit=1000)),
            (f"search('', offset={deep}, limit=1000)",
             lambda: session.search("", offset=deep, limit=1000)),
            ("count() all rows", lambda: session.count("")),
            ("count() level=ERROR", lambda: session.count("level=ERROR")),
        ]
        rare_cases = [
            (f"search '{RARE_WORD}' first page",
             lambda: session.search(RARE_WORD, limit=1000)),
            (f"count '{RARE_WORD}'", lambda: session.count(RARE_WORD)),
            (f"search message=*{RARE_WORD}*",
             lambda: session.search(f"message=*{RARE_WORD}*", limit=1000)),
            ("search 'timeout' AND rare word",
             lambda: session.search(f"timeout {RARE_WORD}", limit=1000)),
        ]

        def measure(case_list):
            found = []

            for name, fn in case_list:
                seconds, res = timed(fn)
                size = (
                    len(res.rows) if hasattr(res, "rows")
                    else res.total if hasattr(res, "total") else res
                )
                found.append((name, seconds, size))

            return found

        timings = measure(cases)
        rare_before = measure(rare_cases)
        result["timings"] = timings
        result["rare_before"] = rare_before
        index = None

        if fts and session.db.fts_capable:
            session.db.checkpoint()
            size_before = sum(
                p.stat().st_size for p in app_dir.iterdir()
                if p.name.startswith("logview.db")
            )
            session.db.use_fts = True
            index_start = time.perf_counter()
            session.ingest.start_indexing()
            thread = session.ingest._index_thread

            if thread is not None:
                thread.join(timeout)

            index_time = time.perf_counter() - index_start
            session.db.checkpoint()
            size_after = sum(
                p.stat().st_size for p in app_dir.iterdir()
                if p.name.startswith("logview.db")
            )
            hint = session.db.fts_hint()
            index = {
                "seconds": index_time,
                "growth_bytes": size_after - size_before,
                "complete": hint is not None,
                "timings": measure(cases),
                "rare": measure(rare_cases),
            }
            result["index"] = index

        out("")
        out("=== Load ===")
        out(f"input size       : {human_size(input_bytes)}")
        out(f"rows in database : {total_rows}")
        out(f"load time        : {load_time:.2f} s")
        out(f"lines/s          : {result['lines_per_second']:,.0f}")
        out(f"throughput       : {result['mb_per_second']:.1f} MB/s")
        out(f"database size    : {human_size(db_size)}")
        if peak is None:
            out("Python peak mem  : not measured (--no-trace)")
        else:
            out(f"Python peak mem  : {human_size(peak)} (tracemalloc, "
                "Python allocations only; slows the load about 3x)")
        out(f"peak -wal size   : {human_size(wal_peak)} (during the load)")
        out(f"load errors      : {len(errors)}")

        out("")
        out("=== search('') during the load (main thread) ===")

        if during:
            durations = [d for _, d, _ in during]
            out(f"searches run     : {len(during)}")
            out(f"min / median / max: {min(durations) * 1000:.0f} / "
                f"{statistics.median(durations) * 1000:.0f} / "
                f"{max(durations) * 1000:.0f} ms")

            for at, dur, count in during[:5]:
                out(f"  at +{at:6.2f} s: {dur * 1000:7.0f} ms, {count} rows")

            if len(during) > 5:
                out(f"  ... ({len(during) - 5} more)")
        else:
            out("load finished before a search could run")

        out("")
        out("=== After the load (median of 3) ===")
        out(f"{'case':<42}{'median':>12}{'result':>12}")

        for name, seconds, size in timings:
            out(f"{name:<42}{seconds * 1000:>9.1f} ms{size:>12}")

        out("")
        out("=== Rare word (before the index) ===")
        out(f"{'case':<42}{'median':>12}{'result':>12}")

        for name, seconds, size in rare_before:
            out(f"{name:<42}{seconds * 1000:>9.1f} ms{size:>12}")

        if index is not None:
            out("")
            out("=== Full-text index (step 3.8) ===")
            out(f"index build time : {index['seconds']:.2f} s "
                f"({'complete' if index['complete'] else 'NOT complete'})")
            out(f"database growth  : {human_size(index['growth_bytes'])} "
                f"(files incl. -wal, after a checkpoint)")
            out(f"{'case (index on)':<42}{'median':>12}{'result':>12}")

            for name, seconds, size in index["rare"] + index["timings"]:
                out(f"{name:<42}{seconds * 1000:>9.1f} ms{size:>12}")
        elif fts:
            out("")
            out("Full-text index: not available in this SQLite.")

        out("")
        out(f"Python {platform.python_version()}, "
            f"SQLite {sqlite3.sqlite_version}, {platform.platform()}")

        return result
    finally:
        if tracemalloc.is_tracing():
            tracemalloc.stop()

        if session is not None:
            try:
                session.close()
            except Exception:
                pass

        if keep:
            out(f"Kept: {data_dir} and {app_dir}")
        else:
            shutil.rmtree(data_dir, ignore_errors=True)
            shutil.rmtree(app_dir, ignore_errors=True)


def profile_ingest(profile="default", lines=None, top=25, keep=False, out=print):
    """Load the same synthetic files synchronously under cProfile and print
    the hottest functions (own time and cumulative time).

    The normal benchmark loads in a worker thread, which cProfile does not
    see; this mode calls the loader's per-file path in the main thread, so
    the numbers are for finding hotspots, not for comparing wall time."""
    if profile not in PROFILES:
        raise ValueError(f"Unknown profile {profile!r}; expected one of {PROFILES}")

    if lines is None:
        lines = DEFAULT_LINES[profile]

    data_dir = Path(tempfile.mkdtemp(prefix="logp_bench_data_"))
    app_dir = Path(tempfile.mkdtemp(prefix="logp_bench_app_"))
    session = None

    try:
        sys_lines = max(10, lines // 20)
        if profile == "long-lines":
            text_path = data_dir / "app_long_lines.log"
        else:
            text_path = data_dir / "app_service.log"
        sys_path = data_dir / "edge_syslog.log"

        start = time.perf_counter()
        if profile == "long-lines":
            write_long_lines_log(text_path, lines)
        else:
            write_text_log(text_path, lines)
        write_syslog(sys_path, sys_lines)
        out(f"Profile: {profile} (cProfile)")
        out(f"Generated in {time.perf_counter() - start:.1f} s")
        out(f"  {text_path.name}: {lines} lines, "
            f"{human_size(text_path.stat().st_size)}")
        out(f"  {sys_path.name}: {sys_lines} lines, "
            f"{human_size(sys_path.stat().st_size)}")

        session = LogSession.for_app(
            app_dir=app_dir, **ingest_callbacks(Sink())
        )
        session.db.use_fts = False

        written = [0, 0, 0]
        profiler = cProfile.Profile()
        start = time.perf_counter()
        profiler.enable()

        try:
            for path in (text_path, sys_path):
                session.ingest._load_file(str(path), written)
        finally:
            profiler.disable()

        seconds = time.perf_counter() - start
        rows = count_rows(session)
        out("")
        out("=== cProfile: load (main thread, no search during the load) ===")
        out(f"load time        : {seconds:.2f} s")
        out(f"rows in database : {rows}")

        # Two views: where the time is spent inside a function, and which
        # function (with everything it calls) costs the most.
        for sort, title in (
            ("tottime", "own time"),
            ("cumtime", "cumulative time"),
        ):
            stream = io.StringIO()
            stats = pstats.Stats(profiler, stream=stream)
            stats.sort_stats(sort).print_stats(top)
            out("")
            out(f"--- top {top} by {title} ---")
            out(stream.getvalue().rstrip())

        return {
            "profile": profile,
            "lines": lines + sys_lines,
            "rows": rows,
            "load_seconds": seconds,
        }
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass

        if keep:
            out(f"Kept: {data_dir} and {app_dir}")
        else:
            shutil.rmtree(data_dir, ignore_errors=True)
            shutil.rmtree(app_dir, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="logview big-log benchmark")
    parser.add_argument("--profile", choices=PROFILES, default=None,
                        help="synthetic workload profile (default or long-lines)")
    parser.add_argument("--long-lines", action="store_true",
                        help="shorthand for --profile long-lines (~150 MB / 200k lines)")
    parser.add_argument("--lines", type=int, default=None,
                        help="lines in the main synthetic log "
                        "(default: 1,000,000 for default; 200,000 for long-lines)")
    parser.add_argument("--keep", action="store_true",
                        help="keep the temp folders")
    parser.add_argument("--no-fts", action="store_true",
                        help="skip the full-text index measurements")
    parser.add_argument("--no-trace", action="store_true",
                        help="do not trace Python memory (tracemalloc "
                        "slows the load about 3x; this gives the real speed)")
    parser.add_argument("--cprofile", action="store_true",
                        help="profile the load in the main thread and print "
                        "the top hotspots (no search / index measurements)")
    args = parser.parse_args(argv)

    profile = args.profile or ("long-lines" if args.long_lines else "default")
    if args.profile and args.long_lines and args.profile != "long-lines":
        parser.error("--long-lines cannot be combined with --profile default")

    lines = args.lines if args.lines is not None else DEFAULT_LINES[profile]

    if lines < 100:
        parser.error("--lines must be at least 100")

    if args.cprofile:
        profile_ingest(profile=profile, lines=lines, keep=args.keep)
    else:
        run(lines, args.keep, trace_memory=not args.no_trace,
            fts=not args.no_fts, profile=profile)

    return 0


if __name__ == "__main__":
    sys.exit(main())
