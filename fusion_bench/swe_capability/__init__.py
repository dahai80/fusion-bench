"""Public code-capability score (Multi-SWE-bench, metric matrix M1, issue #74).

Real docker-episode resolution rate over a deterministic published subset of
multi-swe-bench/multi-swe-bench (Java/Go/Rust). No synthetic numbers: the rate
publishes only when the episode count meets the sufficiency floor, otherwise
"insufficient". See docs/swe-capability-spec-74.md.
"""

from .report import MIN_EPISODES, build_report, render_markdown, verify_report
from .subset import SUBSET_SEED, SUBSET_SIZE, select_subset

__all__ = [
    "SUBSET_SEED",
    "SUBSET_SIZE",
    "MIN_EPISODES",
    "select_subset",
    "build_report",
    "render_markdown",
    "verify_report",
]
