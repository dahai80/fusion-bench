"""Tests for the harness comparison benchmark (issue #48).

All model interaction is scripted (FakeModelClient) so the suite is fully
offline and deterministic; scoring depends only on verifiers and fixed
token counts.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from fusion_bench.harness_bench.detour import score_trajectory
from fusion_bench.harness_bench.model_client import ChatTurn
from fusion_bench.harness_bench.runners import (
    FusionHarnessRunner,
    MiniSweRunner,
    extract_action,
    fusion_harness_importable,
)
from fusion_bench.harness_bench.tasks import BUILTIN_TASKS, tasks_by_ids

FH_AVAILABLE = fusion_harness_importable()


class FakeModelClient:
    """Scripted model: pops one reply per chat() call, fixed token counts."""

    def __init__(self, replies: list[str], tokens_per_call: tuple[int, int] = (120, 40)):
        self.replies = list(replies)
        self.model = "fake-model"
        self.tokens_in, self.tokens_out = tokens_per_call
        self.calls = 0

    async def chat(self, messages: list[dict], max_tokens: int = 512) -> ChatTurn:
        self.calls += 1
        text = self.replies.pop(0) if self.replies else "DONE"
        return ChatTurn(
            text=text,
            prompt_tokens=self.tokens_in,
            completion_tokens=self.tokens_out,
            cached=False,
            latency_s=0.001,
        )


def test_extract_action_variants():
    assert extract_action("```bash\necho hi\n```") == "echo hi"
    assert extract_action("```sh\nls -la\n```") == "ls -la"
    assert extract_action("done\nDONE") == "DONE"
    assert extract_action("no action here") is None
    assert extract_action("```bash\n\n```") is None


def test_verify_feedback_round_fixes_task(tmp_path):
    # Issue #83: first attempt writes the string without the trailing period
    # (the exact docx failure mode); the validator detail fed back lets the
    # agent correct it in the bounded feedback round.
    import asyncio

    client = FakeModelClient(
        [
            "```bash\necho 'harness bench' > notes.md\n```",
            "DONE",
            "```bash\necho 'harness bench.' > notes.md\n```",
            "DONE",
        ]
    )
    task = tasks_by_ids(["create-notes"])[0]
    # Force the first attempt to fail: scratch dir verifier expects the exact
    # text; emulate the trailing-period miss with a verifier-wrapped task.
    from fusion_bench.harness_bench.tasks import HarnessTask

    def strict_verifier(workspace: Path):
        text = (workspace / "notes.md").read_text() if (workspace / "notes.md").exists() else ""
        return "harness bench." in text, "section:'harness bench.' not found in document text"

    strict = HarnessTask(
        task_id=task.task_id,
        instruction=task.instruction,
        setup_files=task.setup_files,
        reference_actions=[],
        verifier=strict_verifier,
    )
    result = asyncio.run(MiniSweRunner(client, verify_feedback_steps=2).run(strict, tmp_path / "ws"))
    assert result.passed, result.verify_detail
    assert result.verify_retries == 1
    assert result.steps == 2


def test_verify_feedback_disabled_repeats_blind(tmp_path):
    import asyncio

    from fusion_bench.harness_bench.tasks import HarnessTask

    def always_fail(workspace: Path):
        return False, "section:'x' not found"

    strict = HarnessTask(
        task_id="t",
        instruction="do it",
        setup_files={},
        reference_actions=[],
        verifier=always_fail,
    )
    client = FakeModelClient(["```bash\necho hi\n```", "DONE"])
    result = asyncio.run(MiniSweRunner(client, verify_feedback_steps=0).run(strict, tmp_path / "ws"))
    assert not result.passed
    assert result.verify_retries == 0
    assert result.llm_calls == 2


def test_verify_feedback_retry_still_failing_is_honest(tmp_path):
    import asyncio

    from fusion_bench.harness_bench.tasks import HarnessTask

    def always_fail(workspace: Path):
        return False, "section:'x' not found"

    strict = HarnessTask(
        task_id="t",
        instruction="do it",
        setup_files={},
        reference_actions=[],
        verifier=always_fail,
    )
    client = FakeModelClient(["```bash\necho hi\n```", "DONE", "```bash\necho ho\n```", "DONE"])
    result = asyncio.run(MiniSweRunner(client, verify_feedback_steps=2).run(strict, tmp_path / "ws"))
    assert not result.passed
    assert result.verify_retries == 1
    assert result.llm_calls == 4
    assert result.to_dict()["verify_retries"] == 1


def test_miniswe_solves_create_notes(tmp_path):
    client = FakeModelClient(["```bash\necho 'harness bench' > notes.md\n```", "DONE"])
    task = tasks_by_ids(["create-notes"])[0]
    import asyncio

    result = asyncio.run(MiniSweRunner(client).run(task, tmp_path / "ws"))
    assert result.passed, result.verify_detail
    assert result.steps == 1
    assert result.tokens_in == 240 and result.tokens_out == 80
    assert result.harness == "mini-swe"


def test_miniswe_gives_up_after_max_steps(tmp_path):
    client = FakeModelClient(["I am not sure what to do"] * 3)
    task = tasks_by_ids(["create-notes"])[0]
    import asyncio

    result = asyncio.run(MiniSweRunner(client, max_steps=3, verify_feedback_steps=0).run(task, tmp_path / "ws"))
    assert not result.passed
    assert result.steps == 0
    assert result.llm_calls == 3
    assert result.error == ""


def test_fusion_harness_runner_solves_task(tmp_path):
    if not FH_AVAILABLE:
        pytest.skip("fusion_harness not installed")
    client = FakeModelClient(["```bash\necho 'harness bench' > notes.md\n```", "DONE"])
    task = tasks_by_ids(["create-notes"])[0]
    import asyncio

    result = asyncio.run(FusionHarnessRunner(client).run(task, tmp_path / "ws"))
    assert result.passed, result.verify_detail
    assert result.harness == "fusion-harness"


def test_fusion_harness_budget_denies_llm(tmp_path):
    if not FH_AVAILABLE:
        pytest.skip("fusion_harness not installed")
    client = FakeModelClient(["```bash\necho 'harness bench' > notes.md\n```", "DONE"])
    task = tasks_by_ids(["create-notes"])[0]
    import asyncio

    # Budget of 10 tokens: after the first metered LLM call (160 tokens) both
    # the tool funnel and the next LLM call are denied.
    result = asyncio.run(FusionHarnessRunner(client, max_steps=2, budget_tokens=10).run(task, tmp_path / "ws"))
    assert not result.passed
    assert result.llm_calls == 2 and result.tokens_in == 120 and result.tokens_out == 40


def test_fusion_harness_missing_module_reports_error(tmp_path, monkeypatch):
    import fusion_bench.harness_bench.runners as runners_mod

    monkeypatch.setattr(runners_mod, "fusion_harness_importable", lambda: False)
    client = FakeModelClient(["DONE"])
    task = tasks_by_ids(["create-notes"])[0]
    import asyncio

    runner = runners_mod.FusionHarnessRunner(client)
    result = asyncio.run(runner.run(task, tmp_path / "ws"))
    assert "fusion_harness not installed" in result.error


def test_fusion_harness_one_funnel_set_per_run(tmp_path, monkeypatch):
    # HARN-002: one lifecycle bus, one LLM funnel, one tool funnel per run —
    # not a fresh funnel per LLM call / per command. Funnel state (loop
    # detector, execution counts, untrusted_seen) only means something when
    # it spans the whole run.
    import asyncio

    import fusion_harness.funnels as fh_funnels

    if not FH_AVAILABLE:
        pytest.skip("fusion_harness not installed")

    counts = {"llm": 0, "tool": 0}
    real_llm, real_tool = fh_funnels.LLMFunnel, fh_funnels.ToolFunnel

    class CountingLLM(real_llm):
        def __init__(self, *a, **k):
            counts["llm"] += 1
            super().__init__(*a, **k)

    class CountingTool(real_tool):
        def __init__(self, *a, **k):
            counts["tool"] += 1
            super().__init__(*a, **k)

    monkeypatch.setattr(fh_funnels, "LLMFunnel", CountingLLM)
    monkeypatch.setattr(fh_funnels, "ToolFunnel", CountingTool)
    client = FakeModelClient(["```bash\necho 'harness bench' > notes.md\n```", "DONE"])
    task = tasks_by_ids(["create-notes"])[0]
    result = asyncio.run(FusionHarnessRunner(client).run(task, tmp_path / "ws"))
    assert result.passed, result.verify_detail
    assert counts["llm"] == 1, f"expected 1 LLMFunnel per run, got {counts['llm']}"
    assert counts["tool"] == 1, f"expected 1 ToolFunnel per run, got {counts['tool']}"


def test_fusion_harness_tool_execution_routes_through_run_tool(tmp_path, monkeypatch):
    # HARN-002: execution goes through ToolFunnel.run_tool (admit + sandbox
    # routing + untrusted-result scan + provenance + record_result), not a
    # hand-rolled admit/execute/record sequence.
    import asyncio

    import fusion_harness.funnels as fh_funnels

    if not FH_AVAILABLE:
        pytest.skip("fusion_harness not installed")

    calls = []

    async def spy_run_tool(self, ctx, tool_name, args, executor, node_label=""):
        calls.append({"tool": tool_name, "args": dict(args), "label": node_label})
        return await executor(args)

    monkeypatch.setattr(fh_funnels.ToolFunnel, "run_tool", spy_run_tool)
    client = FakeModelClient(["```bash\necho 'harness bench' > notes.md\n```", "DONE"])
    task = tasks_by_ids(["create-notes"])[0]
    result = asyncio.run(FusionHarnessRunner(client).run(task, tmp_path / "ws"))
    assert result.passed, result.verify_detail
    assert len(calls) == 1, f"expected exactly 1 run_tool call, got {calls}"
    assert calls[0]["tool"] == "bash"
    assert "command" in calls[0]["args"]
    assert calls[0]["label"] == "harness-bench"


def test_fusion_harness_budget_denial_is_typed_terminal(tmp_path):
    # HARN-002: an LLM-funnel budget denial terminates the run with a typed
    # outcome on the result — it must not masquerade as an empty model reply
    # that the outer loop keeps prompting for more bash.
    import asyncio

    if not FH_AVAILABLE:
        pytest.skip("fusion_harness not installed")

    client = FakeModelClient(["```bash\necho 'harness bench' > notes.md\n```", "DONE"])
    task = tasks_by_ids(["create-notes"])[0]
    result = asyncio.run(
        FusionHarnessRunner(client, max_steps=4, budget_tokens=10).run(task, tmp_path / "ws")
    )
    assert not result.passed
    assert result.error, "budget denial must surface as a typed error, not silence"
    assert "denied" in result.error.lower() or "budget" in result.error.lower()


def test_fusion_harness_importable_broken_module_is_not_missing(tmp_path, monkeypatch):
    # HARN-002: only ImportError means "not installed". A harness tree that
    # raises another exception at import is broken and must fail visibly,
    # not be reported as absent.
    import importlib.abc

    class BrokenFinder(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname == "fusion_harness":
                raise RuntimeError("harness tree is broken")
            return None

    import sys

    # fusion_harness is usually already imported by earlier tests in this
    # process — evict it so `import fusion_harness` actually reaches the
    # meta_path finders instead of hitting the module cache.
    for name in [n for n in sys.modules if n == "fusion_harness" or n.startswith("fusion_harness.")]:
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(sys, "meta_path", [BrokenFinder()], raising=False)
    with pytest.raises(RuntimeError, match="harness tree is broken"):
        fusion_harness_importable()


def test_detour_scoring():
    refs = ["sed -i 's/Helo/Hello/' greeting.txt"]
    clean = score_trajectory(["sed -i 's/Helo/Hello/' greeting.txt"], refs, passed=True)
    assert clean["detours"] == 0 and clean["one_step_misses"] == 0 and clean["minimal_delta"] == 0

    detour = score_trajectory(["ls -la", "sed -i 's/Helo/Hello/' greeting.txt"], refs, passed=True)
    assert detour["detours"] == 1 and detour["one_step_misses"] == 1

    failed_detour = score_trajectory(["ls -la", "sed -i 's/Helo/Hello/' greeting.txt"], refs, passed=False)
    assert failed_detour["one_step_misses"] == 0 and failed_detour["detours"] == 1

    missing = score_trajectory(["ls"], refs, passed=False)
    assert missing["minimal_delta"] == 2  # 1 detour + 1 unmatched reference


def test_tasks_by_ids_unknown():
    with pytest.raises(ValueError, match="unknown harness-bench tasks"):
        tasks_by_ids(["no-such-task"])
    assert tasks_by_ids(None) == BUILTIN_TASKS
    assert tasks_by_ids([]) == BUILTIN_TASKS


def test_run_comparison_offline(tmp_path, monkeypatch):
    import fusion_bench.harness_bench.compare as compare_mod

    replies = ["```bash\necho 'harness bench' > notes.md\n```", "DONE"]

    def fake_client(base_url, model, seed=42, timeout=120.0):
        return FakeModelClient(replies)

    monkeypatch.setattr(compare_mod, "ModelClient", fake_client)
    harnesses = ["mini-swe"] + (["fusion-harness"] if FH_AVAILABLE else [])
    import asyncio

    report = asyncio.run(
        compare_mod.run_comparison(
            model="fake-model",
            task_ids=["create-notes", "compute-sum"],
            harnesses=harnesses,
            runs=2,
            max_steps=4,
            price_in_per_m=1.0,
            price_out_per_m=2.0,
            out_dir=tmp_path,
        )
    )
    assert report["schema"] == "fusion-bench/harness-comparison@v1"
    assert "create-notes" in report["tasks"] and "compute-sum" in report["tasks"]
    mini = report["tasks"]["create-notes"]["mini-swe"]["metrics"]
    assert mini["runs"] == 2
    assert mini["success_rate"] == 1.0
    assert mini["cache_hit_rate"] == 0.0
    # cost table: 2 tasks x len(harnesses) x 2 runs rows; priced > 0
    assert len(report["cost_table"]) == 2 * len(harnesses) * 2
    assert all(row["cost_usd"] > 0 for row in report["cost_table"])
    assert report["summary"]["mini-swe"]["detours_total"] >= 0
    # artifact files
    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert data["model"] == "fake-model"
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "Harness comparison report" in md
    assert "Per-run cost table" in md
    # workspaces cleaned up
    assert not list(tmp_path.glob("hb-*"))


def test_report_markdown_contains_task_tables(tmp_path, monkeypatch):
    import fusion_bench.harness_bench.compare as compare_mod
    from fusion_bench.harness_bench.report import render_markdown

    def fake_client(base_url, model, seed=42, timeout=120.0):
        return FakeModelClient(["```bash\necho 391 > sum.txt\n```", "DONE"])

    monkeypatch.setattr(compare_mod, "ModelClient", fake_client)
    import asyncio

    report = asyncio.run(
        compare_mod.run_comparison(
            model="fake-model", task_ids=["compute-sum"], harnesses=["mini-swe"], runs=1, out_dir=tmp_path
        )
    )
    md = render_markdown(report)
    assert "### task: compute-sum" in md
    assert "| mini-swe |" in md
    assert "Total per harness" in md


def test_cli_harness_bench_help():
    proc = subprocess.run(
        [sys.executable, "-m", "fusion_bench.cli", "harness-bench", "--help"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0
    assert "--harnesses" in proc.stdout


def test_chat_turn_ok_property():
    ok = ChatTurn(text="x", prompt_tokens=1, completion_tokens=1, cached=False, latency_s=0.1)
    bad = ChatTurn(text="", prompt_tokens=0, completion_tokens=0, cached=False, latency_s=0.1, error="boom")
    assert ok.ok and not bad.ok


async def test_chat_rejects_mismatched_served_model(monkeypatch):
    from fusion_bench.harness_bench.model_client import ModelClient

    captured = {}

    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "model": "glm-5",
                "choices": [{"message": {"content": "hi"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            }

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **k):
            captured["payload"] = k.get("json")
            return FakeResp()

    import fusion_bench.harness_bench.model_client as mc

    monkeypatch.setattr(mc, "bench_client", lambda **k: FakeClient())
    monkeypatch.setattr(mc, "cache_status", lambda r: "MISS")
    client = ModelClient(base_url="http://localhost:11432/v1", model="qwen3.5-4b-4bit")
    turn = await client.chat([{"role": "user", "content": "hi"}], max_tokens=5)
    assert not turn.ok
    assert "model mismatch" in turn.error
    assert turn.text == ""

    same = ModelClient(base_url="http://localhost:11432/v1", model="qwen3.5-4b-4bit")

    class SameResp(FakeResp):
        def json(self):
            body = super().json()
            body["model"] = "qwen3.5-4b-4bit"
            return body

    class FakeClient2(FakeClient):
        async def post(self, url, **k):
            return SameResp()

    monkeypatch.setattr(mc, "bench_client", lambda **k: FakeClient2())
    turn2 = await same.chat([{"role": "user", "content": "hi"}], max_tokens=5)
    assert turn2.ok and turn2.text == "hi"
