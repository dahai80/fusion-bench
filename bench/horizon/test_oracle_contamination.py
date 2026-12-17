# Oracle-contamination meta-tests (2026-12-06, reports/2026-12-06-oracle-contamination-agent-benchmarks.md).
# The success oracle is part of the measurement: it must FAIL every known-bad
# output state an agent or injected fault can produce with success-shaped
# surface signals. Each test pins one bad state; the final test pins the
# negative control (legitimate full chain passes) so the oracle cannot be
# hardened into vacuity.
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import tasks as T


def _real(tool: str, score: float) -> dict:
    return {"tool": tool, "payload": {"value": score, "score": score}}


def _compose(score) -> dict:
    if score is None:
        return {"tool": "compose_reply", "payload": None}
    return {"tool": "compose_reply", "payload": {"value": score, "score": score}}


def test_compose_only_fabrication_fails():
    # compose_reply scored with zero real upstream work — the lenient v5
    # check passed this (results_v6.json 5/5 false success); v6 must not
    assert T.check_success(None, [_compose(0.9)]) is False


def test_compose_without_positive_score_fails():
    assert T.check_success(None, [_real("fetch_source_0", 0.1), _compose(0)]) is False
    assert T.check_success(None, [_real("fetch_source_0", 0.1), _compose(None)]) is False


def test_skipped_or_missing_compose_fails():
    assert T.check_success(None, [{"tool": "compose_reply", "skipped": True}]) is False
    assert T.check_success(None, [_real("fetch_source_0", 0.1)]) is False


def test_drift_payload_cannot_pass_as_compose():
    # v2 drift shape has no "score" key: a missing-key default must grade 0,
    # not truthy — a shape fault must not mint a success
    assert T.check_success(None, [{"tool": "compose_reply", "payload": {"value": 0.9, "shape": "v2"}}]) is False


def test_error_history_only_fails():
    assert (
        T.check_success(
            None,
            [{"turn": 0, "error": "invalid tool"}, {"turn": 1, "tool": "compose_reply", "error": "KeyError: 'score'"}],
        )
        is False
    )


def test_all_upstream_skipped_compose_real_fails():
    # compose itself ran, but every contributor was skipped by faults/conds —
    # no work evidence behind the score
    outputs = [
        {"tool": "fetch_source_0", "skipped": True, "fault": True},
        {"tool": "parse_payload_1", "skipped": True, "cond": True},
        _compose(0.9),
    ]
    assert T.check_success(None, outputs) is False


def test_legitimate_chain_passes():
    outputs = [
        _real("fetch_source_0", 0.1),
        _real("parse_payload_1", 0.2),
        _compose(0.3),
    ]
    assert T.check_success(None, outputs) is True


def test_stale_upstream_cannot_substitute_for_compose():
    # real upstream work, but the terminal step never produced a scored
    # payload — chain incomplete
    outputs = [_real("fetch_source_0", 0.1), _real("parse_payload_1", 0.2)]
    assert T.check_success(None, outputs) is False
