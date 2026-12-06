"""Tests for the per-model fail-rate spike check (issue #131)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from fusion_bench.mining.fail_spike import fail_spikes, write_alerts


def _rows(now: datetime, model: str, total: int, failures: int) -> list[dict]:
    rows = []
    for i in range(total):
        rows.append(
            {
                "model": model,
                "timestamp": (now - timedelta(hours=i % 24)).isoformat(),
                "success": i >= failures,
            }
        )
    return rows


@pytest.fixture
def now():
    return datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)


def test_spike_alerts_when_fail_rate_crosses_threshold(now):
    rows = _rows(now, "glm-5", total=100, failures=20) + _rows(now, "qwen3.5-4b", total=100, failures=5)
    alerts = fail_spikes(rows, threshold=0.10, min_requests=20)
    assert [a["model"] for a in alerts] == ["glm-5"]
    assert alerts[0]["fail_rate"] == 0.2
    assert alerts[0]["failures"] == 20
    assert alerts[0]["requests"] == 100


def test_trailing_window_excludes_old_rows(now):
    inside = _rows(now, "glm-5", total=100, failures=0)
    old = [{"model": "glm-5", "timestamp": (now - timedelta(hours=48)).isoformat(), "success": False}] * 100
    alerts = fail_spikes(inside + old, threshold=0.10, min_requests=20)
    assert alerts == []


def test_min_requests_suppresses_small_samples(now):
    rows = _rows(now, "glm-5", total=10, failures=5)
    assert fail_spikes(rows, threshold=0.10, min_requests=20) == []
    alerts = fail_spikes(rows, threshold=0.10, min_requests=5)
    assert len(alerts) == 1


def test_window_anchor_is_data_newest_not_wall_clock(now):
    rows = _rows(now, "glm-5", total=100, failures=15)
    rows.append({"model": "glm-5", "timestamp": "2020-01-01T00:00:00+00:00", "success": False})
    alerts = fail_spikes(rows, threshold=0.10)
    assert len(alerts) == 1
    assert alerts[0]["window_end"] == now.isoformat()


def test_unparsable_and_missing_timestamps_ignored(now):
    rows = _rows(now, "glm-5", total=100, failures=20)
    rows += [{"model": "glm-5", "timestamp": "garbage", "success": False}, {"model": "glm-5", "success": False}]
    alerts = fail_spikes(rows, threshold=0.10)
    assert len(alerts) == 1 and alerts[0]["requests"] == 100


def test_write_alerts_shape(tmp_path):
    alerts = [
        {
            "model": "m",
            "requests": 50,
            "failures": 10,
            "fail_rate": 0.2,
            "threshold": 0.1,
            "window_hours": 24,
            "window_end": "t",
        }
    ]
    out = write_alerts(alerts, 50, tmp_path / "alerts.json")
    payload = json.loads(out.read_text())
    assert payload["week"] == 50
    assert payload["alert_count"] == 1
    assert payload["deterministic_check"] is True
    assert payload["triage_required"] is True
