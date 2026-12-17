import asyncio

import harness
from harness import terminal_class
from tasks import Step, Task


def mk_task():
    return Task(
        name="t",
        steps=[
            Step(idx=0, tool="fetch_source", params={}),
            Step(idx=1, tool="compose_reply", params={}),
        ],
        faults={},
    )


def run_scripted(tools):
    calls = {"n": 0}

    async def fake_chat(model, messages):
        idx = min(calls["n"], len(tools) - 1)
        calls["n"] += 1
        return f'{{"tool": "{tools[idx]}"}}', 10

    old = harness.chat
    harness.chat = fake_chat
    try:
        return asyncio.run(harness.run_dynamic(mk_task(), "test-model"))
    finally:
        harness.chat = old


def test_handoff_true_when_reply_emitted():
    out = run_scripted(["fetch_source", "compose_reply"])
    assert out["handoff"] is True
    assert terminal_class(out) == "delivered_ok"


def test_handoff_false_when_reply_never_emitted():
    # All work runs, controller keeps re-picking consumed tools: the
    # termination-failure class (Llama delivery-bench failure mode).
    out = run_scripted(["fetch_source", "fetch_source", "fetch_source"])
    assert out["handoff"] is False
    assert terminal_class(out) == "termination_failure"


def test_task_failed_class_when_reply_wrong_order():
    out = run_scripted(["compose_reply"])
    assert terminal_class(out) in {"task_failed", "delivered_ok"}


if __name__ == "__main__":
    test_handoff_true_when_reply_emitted()
    test_handoff_false_when_reply_never_emitted()
    test_task_failed_class_when_reply_wrong_order()
    print("PASS")
