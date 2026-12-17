import asyncio

import harness
from tasks import Step, Task


def mk_repeat_task():
    # Two same-named steps with different params: "query the same channel
    # twice" must be expressible (SWE-CoWork organizational shape).
    return Task(
        name="repeat",
        steps=[
            Step(idx=0, tool="fetch_source", params={"page": 1}),
            Step(idx=1, tool="fetch_source", params={"page": 2}),
            Step(idx=2, tool="compose_reply", params={}),
        ],
        faults={},
    )


def run_with_scripted_tools(tools):
    calls = {"n": 0}

    async def fake_chat(model, messages):
        idx = min(calls["n"], len(tools) - 1)
        calls["n"] += 1
        return f'{{"tool": "{tools[idx]}"}}', 10

    harness.chat = fake_chat
    try:
        return asyncio.run(harness.run_dynamic(mk_repeat_task(), "test-model"))
    finally:
        harness.chat = harness.__dict__.get("_orig_chat", harness.chat)


def test_same_named_steps_both_execute():
    out = run_with_scripted_tools(["fetch_source", "fetch_source", "compose_reply"])
    idxs = [e.get("idx") for e in out["outputs"] if e.get("idx") is not None]
    assert idxs == [0, 1, 2], f"expected steps 0,1,2 executed, got {idxs}"
    assert out["ok"] is True


if __name__ == "__main__":
    test_same_named_steps_both_execute()
    print("PASS")
