"""Tests for tool-signature hints on repeated tool failures (issue #101)."""

import inspect

import pytest

from fusion_bench.office_bench.runner import ToolHintRunner
from fusion_bench.office_bench.tool_hints import FAMILY_PATTERNS, HINT_PREFIX, ToolHintTracker

PPTX_ERROR = (
    "Traceback (most recent call last):\n"
    '  File "<stdin>", line 1, in <module>\n'
    "AttributeError: 'Slides' object has no attribute 'add'\n"
)


FAKE_HINT = "prs.slides.add_slide(slide_layout) is the ONLY slide-adding API."


@pytest.fixture
def fake_family(monkeypatch):
    import fusion_bench.office_bench.tool_hints as th

    monkeypatch.setattr(
        th,
        "FAMILY_PATTERNS",
        [("python-pptx:slides-add", th.FAMILY_PATTERNS[0][1], th.FAMILY_PATTERNS[0][2], lambda: FAKE_HINT)],
    )


class TestToolHintTracker:
    def test_no_fire_below_threshold(self, fake_family):
        t = ToolHintTracker(2)
        out = t.observe("prs.slides.add()", PPTX_ERROR, True)
        assert HINT_PREFIX not in out
        assert t.fired_count == 0

    def test_fires_once_at_threshold(self, fake_family):
        t = ToolHintTracker(2)
        t.observe("prs.slides.add()", PPTX_ERROR, True)
        out = t.observe("prs.slides.add()", PPTX_ERROR, True)
        assert HINT_PREFIX in out
        assert FAKE_HINT in out
        assert t.fired_count == 1

    def test_no_duplicate_after_fire(self, fake_family):
        t = ToolHintTracker(1)
        first = t.observe("pr.create_slide()", PPTX_ERROR, True)
        second = t.observe("pr.create_slide()", PPTX_ERROR, True)
        assert HINT_PREFIX in first
        assert HINT_PREFIX not in second
        assert t.fired_count == 1

    def test_success_resets_nothing_but_error_free_output_untouched(self):
        t = ToolHintTracker(1)
        out = t.observe("echo hi", "ok\n", False)
        assert out == "ok\n"
        assert t.fails == {}

    def test_unmatched_error_untouched(self):
        t = ToolHintTracker(1)
        out = t.observe("python3 -c '1/0'", "ZeroDivisionError: division by zero\n", True)
        assert out == "ZeroDivisionError: division by zero\n"

    def test_missing_hint_source_fails_soft(self, monkeypatch):
        import fusion_bench.office_bench.tool_hints as th

        def boom():
            raise ImportError("pptx missing")

        monkeypatch.setattr(th, "FAMILY_PATTERNS", [("f", r"x", r"TypeError", boom)])
        t = ToolHintTracker(1)
        out = t.observe("x()", "TypeError: nope", True)
        assert HINT_PREFIX not in out
        assert "f" in t.fired

    def test_off_by_default_keeps_output_identical(self):
        t = ToolHintTracker(0)
        out = t.observe("prs.slides.add()", PPTX_ERROR, True)
        assert out == PPTX_ERROR


class TestToolHintRunner:
    def test_wraps_execute_output_with_hint(self, monkeypatch, fake_family):
        async def fake_execute(self, command, workspace):
            return PPTX_ERROR, True

        from fusion_bench.harness_bench import runners as hb

        monkeypatch.setattr(hb.FusionHarnessRunner, "_execute", fake_execute)
        runner = ToolHintRunner(client=object(), max_steps=2, tool_hint_fails=1)
        import asyncio

        out, is_error = asyncio.run(runner._execute("prs.slides.add()", None))
        assert is_error is True
        assert HINT_PREFIX in out

    def test_zero_threshold_is_legacy_passthrough(self, monkeypatch, fake_family):
        async def fake_execute(self, command, workspace):
            return PPTX_ERROR, True

        from fusion_bench.harness_bench import runners as hb

        monkeypatch.setattr(hb.FusionHarnessRunner, "_execute", fake_execute)
        runner = ToolHintRunner(client=object(), max_steps=2, tool_hint_fails=0)
        import asyncio

        out, _ = asyncio.run(runner._execute("prs.slides.add()", None))
        assert out == PPTX_ERROR
        assert runner.tool_hints_fired == 0


def test_run_office_default_disables_hints():
    from fusion_bench.office_bench import runner

    sig = inspect.signature(runner.run_office)
    assert sig.parameters["tool_hint_fails"].default == 0


def test_registry_shape():
    for family, cmd_re, err_re, builder in FAMILY_PATTERNS:
        assert family and cmd_re and err_re
        assert callable(builder)
