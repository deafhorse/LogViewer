# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Smoke test: the benchmark tool still runs (no timing assertions)."""

from tools import bench


def test_bench_runs_small():
    lines = []
    result = bench.run(lines=2000, keep=False, out=lines.append)

    assert result["errors"] == 0
    assert result["rows"] > 0
    assert len(result["timings"]) == 7
    assert any("Load" in text for text in lines)
