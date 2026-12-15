"""Effective TPRT: weighted tokens per RESOLVED task (digest res_2026-12-14
item 5, BV-RSI acceptance machinery). Token weights reflect real serving
cost asymmetry on the radix cache: cached prefill 0.10, uncached prefill
1.0, decode 3.0. The resolved-task denominator is the anti-cheat device —
a harness that fast-fails half its tasks shrinks the work done and must
NOT look token-efficient. Pure stdlib."""

import logging
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_WEIGHTS: dict[str, float] = {
    "cached_prefill": 0.10,
    "prefill": 1.0,
    "decode": 3.0,
}


def _weighted_tokens(tokens: dict[str, Any], weights: dict[str, float]) -> float:
    return sum(float(tokens.get(k, 0)) * w for k, w in weights.items())


def effective_tprt(
    episodes: list[dict[str, Any]],
    weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Weighted token cost per resolved task. Zero resolved tasks is
    UNDEFINED (tprt=None, undefined_reason set) — never silently zero,
    which would rank a totally-failed harness as perfectly efficient."""
    w = dict(DEFAULT_WEIGHTS if weights is None else weights)
    n_total = len(episodes)
    resolved = [e for e in episodes if e.get("resolved")]
    n_resolved = len(resolved)
    total_weighted = sum(_weighted_tokens(e.get("tokens", {}), w) for e in episodes)
    if n_resolved == 0:
        logger.warning("tprt: zero resolved tasks over %d episodes — TPRT undefined", n_total)
        return {
            "tprt": None,
            "n_resolved": 0,
            "n_total": n_total,
            "weighted_tokens": total_weighted,
            "undefined_reason": "zero_resolved_tasks",
        }
    return {
        "tprt": total_weighted / n_resolved,
        "n_resolved": n_resolved,
        "n_total": n_total,
        "weighted_tokens": total_weighted,
        "undefined_reason": None,
    }


def naive_tokens_per_task(episodes: list[dict[str, Any]]) -> float:
    """Contrast metric: raw tokens spread over ALL tasks. Fast-fail cheating
    makes this number look GOOD (work avoided); kept only so gate tests can
    assert the resolved-denominator version disagrees with it."""
    if not episodes:
        return 0.0
    total = sum(
        float(e.get("tokens", {}).get("cached_prefill", 0))
        + float(e.get("tokens", {}).get("prefill", 0))
        + float(e.get("tokens", {}).get("decode", 0))
        for e in episodes
    )
    return total / len(episodes)
