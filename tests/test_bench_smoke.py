# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Smoke test: the benchmark tool still runs (no timing assertions)."""

import time

from tools import bench


def test_bench_runs_small():
    lines = []
    result = bench.run(lines=2000, keep=False, out=lines.append)

    assert result["errors"] == 0
    assert result["rows"] > 0
    assert len(result["timings"]) == 7
    assert any("Load" in text for text in lines)


def test_bench_runs_small_long_lines_profile():
    """Step 3.8b: the long-line profile loads and stays fast at a tiny size."""
    lines = []
    started = time.perf_counter()
    result = bench.run(
        lines=800,
        keep=False,
        out=lines.append,
        trace_memory=False,
        fts=False,
        profile="long-lines",
    )
    elapsed = time.perf_counter() - started

    assert elapsed < 2.0
    assert result["profile"] == "long-lines"
    assert result["errors"] == 0
    assert result["rows"] > 0
    assert result["input_bytes"] > 0
    assert any("Profile: long-lines" in text for text in lines)


def test_long_lines_profile_mixes_normal_payload_and_huge_lines(tmp_path):
    """The generated workload has all three shapes the issue asks for."""
    path = tmp_path / "long_lines.log"
    bench.write_long_lines_log(path, 2000)
    lengths = [
        len(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]

    assert len(lengths) == 2000
    assert max(lengths) >= 50_000  # occasional very long single lines
    assert sum(length > 1024 for length in lengths) > 100  # multi-KB payloads
    assert sum(length < 200 for length in lengths) > 1000  # normal lines
