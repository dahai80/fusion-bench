"""Tool-signature hints on repeated tool failures (issue #101).

Skills#15 A/B evidence: at 4B, prompt-level API guidance has ~0 follow rate —
the agent invents python-pptx APIs that do not exist and blind-retries them.
This module mirrors the #83 verifier-feedback pattern at the tool layer: after
the SAME tool-call family fails N consecutive times inside one task, a one-shot
signature hint — extracted from the installed library via introspection, not
prose — is prefixed into the next tool observation.

Registry is keyed by (library, error-class) matchers; default threshold 0 keeps
legacy behavior byte-identical.
"""

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Callable

logger = logging.getLogger(__name__)

HINT_PREFIX = "TOOL HINT (signature from installed library):"


def _pptx_slides_hint() -> str:
    """Introspect the installed python-pptx for the real slide-adding API.

    Returns "" when python-pptx is not importable — a missing hint source is
    logged and skipped, never guessed."""
    try:
        from pptx.slides import Slides

        sig = inspect.signature(Slides.add_slide)
    except Exception as e:  # noqa: BLE001 — hint source must never break the run
        logger.warning("python-pptx introspection unavailable, no hint injected: %s", e)
        return ""
    return (
        f"prs.slides.add_slide{sig} is the ONLY slide-adding API in python-pptx "
        "(prs.slides.add(), pr.create_slide() and pr.slides.slides[...] do not exist). "
        "Example: slide = prs.slides.add_slide(prs.slide_layouts[1]). "
        "The Blank layout (index 6) has no title placeholder — only layouts that "
        "define one expose slide.shapes.title."
    )


# (family, command pattern, output error-class pattern, hint builder)
FAMILY_PATTERNS: list[tuple[str, str, str, Callable[[], str]]] = [
    (
        "python-pptx:slides-add",
        r"\.slides\.add\(|create_slide\(|\.slides\.slides\[|\.title\s*=",
        r"TypeError|AttributeError",
        _pptx_slides_hint,
    ),
]


class ToolHintTracker:
    """Counts consecutive failures per call family and emits one hint per family."""

    def __init__(self, threshold: int):
        self.threshold = max(0, int(threshold))
        self.fails: dict[str, int] = {}
        self.fired: set[str] = set()
        self.fired_count = 0

    def observe(self, command: str, output: str, is_error: bool) -> str:
        """Feed one tool outcome back; returns the (possibly hint-prefixed) output."""
        if self.threshold <= 0 or not is_error:
            return output
        for family, cmd_re, err_re, builder in FAMILY_PATTERNS:
            if not re.search(cmd_re, command) or not re.search(err_re, output):
                continue
            self.fails[family] = self.fails.get(family, 0) + 1
            if self.fails[family] < self.threshold or family in self.fired:
                return output
            self.fired.add(family)
            try:
                hint = builder()
            except Exception as e:  # noqa: BLE001 — a broken hint source must never break the run
                logger.warning("hint builder for family=%s raised, skipping: %s", family, e)
                hint = ""
            if not hint:
                return output
            self.fired_count += 1
            logger.warning("tool hint fired family=%s after %d consecutive failures", family, self.fails[family])
            return f"{output}\n\n{HINT_PREFIX} {hint}"
        return output
