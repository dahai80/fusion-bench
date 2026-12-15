"""ABBA block rotation + environment-validity instrumentation for harness
bench (digest res_2026-12-14 item 4, BV-RSI).

ABBA rotation kills cache carryover between arms; the first turn after a
role switch is warmup and excluded from steady-state statistics. An
environment probe reports thermal drift and KV-eviction pressure; an
invalid environment invalidates the whole block, not the hypothesis.
Pure stdlib."""

import logging
from typing import Any

logger = logging.getLogger(__name__)


def abba_schedule(n_blocks: int) -> list[str]:
    """A-B-B-A block rotation for n_blocks (must be even). Each ABBA unit
    is 4 blocks: A,B,B,A. For n_blocks=4 the result is [A,B,B,A]; for 8
    it is [A,A,B,B,B,B,A,A]. Odd n_blocks raises ValueError."""
    if n_blocks % 2 != 0:
        raise ValueError("ABBA rotation needs an even number of blocks")
    if n_blocks == 2:
        return ["A", "B"]
    a = n_blocks // 4
    b = n_blocks // 2
    return ["A"] * a + ["B"] * b + ["A"] * a

def split_warmup_steady(turns: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """First turn after a role switch is warmup; the rest is steady state.
    Each turn dict carries 'role_switched': bool."""
    warmup = []
    steady = []
    for t in turns:
        if t.get("role_switched"):
            warmup.append(t)
        else:
            steady.append(t)
    return {"warmup": warmup, "steady": steady}


def thermal_drift_ratio(first_half_ttft: list[float], second_half_ttft: list[float]) -> float:
    """ABBA drift metric: |mean(second) - mean(first)| / mean(first).
    A ratio > max_thermal_drift_ratio invalidates the block (environment
    problem, not a hypothesis problem)."""
    if not first_half_ttft or not second_half_ttft:
        return 0.0
    m1 = sum(first_half_ttft) / len(first_half_ttft)
    m2 = sum(second_half_ttft) / len(second_half_ttft)
    if m1 == 0:
        return 0.0
    return abs(m2 - m1) / m1


class EnvironmentProbe:
    """Minimal environment-validity probe for a single block. Reports
    thermal drift and KV-eviction count; the caller decides thresholds."""

    def __init__(self, max_thermal_drift: float = 0.15, max_kv_evictions: int = 50):
        self.max_thermal_drift = max_thermal_drift
        self.max_kv_evictions = max_kv_evictions

    def check(
        self,
        first_half_ttft: list[float],
        second_half_ttft: list[float],
        kv_evictions: int,
    ) -> dict[str, Any]:
        drift = thermal_drift_ratio(first_half_ttft, second_half_ttft)
        valid = drift <= self.max_thermal_drift and kv_evictions <= self.max_kv_evictions
        reason = ""
        if drift > self.max_thermal_drift:
            reason = f"thermal drift {drift:.1%} > {self.max_thermal_drift:.0%}"
        if kv_evictions > self.max_kv_evictions:
            reason = f"kv evictions {kv_evictions} > {self.max_kv_evictions}"
        return {"valid": valid, "thermal_drift": drift, "kv_evictions": kv_evictions, "reason": reason}
