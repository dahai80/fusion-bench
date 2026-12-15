"""Effective TPRT (token-per-resolved-task) with weighted token accounting
and a resolved-task denominator — digest res_2026-12-14 item 5 (BV-RSI).

The resolved-task denominator is the anti-cheat device: a harness that
fast-fails half its tasks shrinks the work done and would look
token-efficient on a naive per-task average. Zero resolved tasks is
undefined (reported, never silently zero)."""

import pytest

from fusion_bench.harness_bench.tprt import DEFAULT_WEIGHTS, effective_tprt, naive_tokens_per_task


def _ep(resolved, cached=0, prefill=0, decode=0):
    return {
        "resolved": resolved,
        "tokens": {"cached_prefill": cached, "prefill": prefill, "decode": decode},
    }


def test_default_weights_match_spec():
    assert DEFAULT_WEIGHTS == {"cached_prefill": 0.10, "prefill": 1.0, "decode": 3.0}


def test_tprt_all_paid_tokens_over_resolved():
    episodes = [
        _ep(True, cached=1000, prefill=500, decode=200),
        _ep(False, cached=800, prefill=400, decode=100),
    ]
    out = effective_tprt(episodes)
    assert out["n_resolved"] == 1
    assert out["n_total"] == 2
    resolved_cost = 1000 * 0.10 + 500 * 1.0 + 200 * 3.0
    failed_cost = 800 * 0.10 + 400 * 1.0 + 100 * 3.0
    assert out["tprt"] == pytest.approx(resolved_cost + failed_cost)
    assert out["undefined_reason"] is None


def test_zero_resolved_is_undefined_not_zero():
    episodes = [_ep(False, prefill=100, decode=10), _ep(False)]
    out = effective_tprt(episodes)
    assert out["tprt"] is None
    assert out["undefined_reason"] == "zero_resolved_tasks"
    assert out["weighted_tokens"] == 100 * 1.0 + 10 * 3.0


def test_zero_tokens_resolved_is_zero_tprt():
    out = effective_tprt([_ep(True)])
    assert out["tprt"] == 0.0
    assert out["undefined_reason"] is None


def test_custom_weights():
    episodes = [_ep(True, prefill=100, decode=10)]
    out = effective_tprt(episodes, weights={"cached_prefill": 1.0, "prefill": 2.0, "decode": 4.0})
    assert out["tprt"] == pytest.approx(100 * 2.0 + 10 * 4.0)


def test_fast_fail_cheat_caught_by_resolved_denominator():
    harness_a = [_ep(True, cached=1000, prefill=2000, decode=1000) for _ in range(10)]
    harness_b = [_ep(True, cached=1000, prefill=2000, decode=1000) for _ in range(5)] + [
        _ep(False, cached=10, prefill=20, decode=10) for _ in range(5)
    ]
    tprt_a = effective_tprt(harness_a)["tprt"]
    tprt_b = effective_tprt(harness_b)["tprt"]
    assert tprt_b > tprt_a
    naive_a = naive_tokens_per_task(harness_a)
    naive_b = naive_tokens_per_task(harness_b)
    assert naive_b < naive_a


def test_missing_token_key_treated_as_zero():
    episodes = [{"resolved": True, "tokens": {"prefill": 100}}]
    out = effective_tprt(episodes)
    assert out["tprt"] == pytest.approx(100.0)


def test_empty_episodes_is_undefined():
    out = effective_tprt([])
    assert out["tprt"] is None
    assert out["undefined_reason"] == "zero_resolved_tasks"
    assert out["n_total"] == 0
