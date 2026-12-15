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
    assert abba_schedule(8) == ["A", "B", "B", "A", "A", "B", "B", "A"]
    assert abba_schedule(12) == ["A", "B", "B", "A"] * 3


def test_abba_schedule_odd_raises():
    with pytest.raises(ValueError):
        abba_schedule(3)
    with pytest.raises(ValueError):
        abba_schedule(2)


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


async def test_abba_comparison_schedule_and_warmups(tmp_path, monkeypatch):
    import fusion_bench.harness_bench.compare as compare_mod
    from fusion_bench.harness_bench.runners import HarnessRunResult

    async def fake_run(self, task, workspace):
        return HarnessRunResult(
            task_id=task.task_id,
            harness=self.harness,
            passed=True,
            tokens_in=100,
            tokens_out=50,
            llm_calls=2,
            wall_s=1.0,
        )

    monkeypatch.setattr(compare_mod.ModelClient, "__init__", lambda self, **kwargs: None)
    monkeypatch.setattr(compare_mod.MiniSweRunner, "run", fake_run)
    monkeypatch.setattr(compare_mod.FusionHarnessRunner, "run", fake_run)
    report = await compare_mod.run_comparison(
        model="offline",
        task_ids=["create-notes"],
        runs=4,
        abba=True,
        out_dir=tmp_path,
    )
    task = report["tasks"]["create-notes"]
    assert task["abba"]["schedule"] == [
        "mini-swe",
        "fusion-harness",
        "fusion-harness",
        "mini-swe",
        "mini-swe",
        "fusion-harness",
        "fusion-harness",
        "mini-swe",
    ]
    assert task["mini-swe"]["metrics"]["runs"] == 4
    assert task["mini-swe"]["warmup_runs"] == [1, 2, 4]
    assert task["fusion-harness"]["warmup_runs"] == [1, 3]
    assert task["abba"]["environment"]["valid"] is True
    assert task["abba"]["environment"]["kv_evictions"] is None
    assert report["summary"]["mini-swe"]["effective_tprt"]["tprt"] == 250.0


async def test_abba_rejects_bad_run_counts():
    from fusion_bench.harness_bench.compare import run_comparison

    with pytest.raises(ValueError, match="even --runs >= 4"):
        await run_comparison(model="offline", task_ids=["create-notes"], runs=2, abba=True)
    with pytest.raises(ValueError, match="exactly two"):
        await run_comparison(model="offline", task_ids=["create-notes"], runs=4, harnesses=["mini-swe"], abba=True)
