"""ABBA rotation + environment-validity tests (digest res_2026-12-14 item 4)."""

import pytest

from fusion_bench.harness_bench.abba import (
    EnvironmentProbe,
    abba_schedule,
    split_warmup_steady,
    thermal_drift_ratio,
)


def test_abba_schedule_even():
    assert abba_schedule(4) == ["A", "B", "B", "A"]
    assert abba_schedule(8) == ["A", "A", "B", "B", "B", "B", "A", "A"]
    assert abba_schedule(2) == ["A", "B"]


def test_abba_schedule_odd_raises():
    with pytest.raises(ValueError):
        abba_schedule(3)


def test_split_warmup_steady():
    turns = [
        {"role_switched": True, "ttft": 100},
        {"role_switched": False, "ttft": 50},
        {"role_switched": False, "ttft": 55},
        {"role_switched": True, "ttft": 110},
        {"role_switched": False, "ttft": 52},
    ]
    out = split_warmup_steady(turns)
    assert len(out["warmup"]) == 2
    assert len(out["steady"]) == 3


def test_thermal_drift_ratio_zero_when_empty():
    assert thermal_drift_ratio([], []) == 0.0


def test_thermal_drift_ratio_symmetric():
    assert thermal_drift_ratio([100, 100], [100, 100]) == 0.0
    assert thermal_drift_ratio([100, 100], [110, 110]) == pytest.approx(0.10)


def test_environment_probe_valid():
    probe = EnvironmentProbe(max_thermal_drift=0.15, max_kv_evictions=50)
    out = probe.check([100, 100], [110, 110], kv_evictions=10)
    assert out["valid"] is True
    assert out["reason"] == ""


def test_environment_probe_thermal_invalid():
    probe = EnvironmentProbe(max_thermal_drift=0.15, max_kv_evictions=50)
    out = probe.check([100, 100], [120, 120], kv_evictions=10)
    assert out["valid"] is False
    assert "thermal drift" in out["reason"]


def test_environment_probe_kv_invalid():
    probe = EnvironmentProbe(max_thermal_drift=0.15, max_kv_evictions=50)
    out = probe.check([100, 100], [110, 110], kv_evictions=60)
    assert out["valid"] is False
    assert "kv evictions" in out["reason"]
