"""The benchmark and its picture run on synthetic video without a GPU (docs/09 s4.5)."""

import csv
import importlib.util
import json
from pathlib import Path

import pytest

from app.core import latency
from app.tools import bench


def test_benchmark_runs_on_synthetic_input(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "WARM_UP_S", 1.0)
    assert bench.main(["--synthetic", "--cameras", "1", "2", "--seconds", "5", "--out", str(tmp_path)]) == 0
    json_file = next(tmp_path.glob("bench_synthetic_*.json"))
    result = json.loads(json_file.read_text())
    assert [(r["cameras"], r["simulated"]) for r in result["rows"]] == [(1, False), (2, True)]
    for row in result["rows"]:
        assert row["events"] > 0 and row["analysis_fps_min"] > 0 and row["rule_to_alert_p95_ms"] is not None
    # The run with 3 cameras is missing, so the goals are not answered instead of being called met.
    assert set(result["targets_met"].values()) == {None}
    with open(json_file.with_suffix(".csv"), newline="") as f:
        assert len(list(csv.DictReader(f))) == 2

    script = Path(__file__).resolve().parents[2] / "scripts/plot_bench.py"
    spec = importlib.util.spec_from_file_location("plot_bench", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.plot(result, tmp_path / "bench.png")
    assert (tmp_path / "bench.png").stat().st_size > 10_000


def test_goals_are_judged_with_three_cameras():
    row = {"cameras": 3, "analysis_fps_min": 7.9, "frame_to_alert_p95_ms": 1999}
    assert bench.targets([row]) == {"analysis_8_fps_with_3_cameras": False, "event_to_alert_p95_under_2_s": True}


@pytest.mark.parametrize(("share", "expected"), [(0.5, 50), (0.95, 95), (1.0, 100)])
def test_percentile(share, expected):
    assert latency.percentile([float(v) for v in range(100, 0, -1)], share) == expected
    assert latency.percentile([], share) is None
