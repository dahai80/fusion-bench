import asyncio
import json

import harness
from tasks import Step, Task


def mk_task():
    return Task(
        name="t",
        steps=[
            Step(idx=0, tool="fetch_source_a", params={}),
            Step(idx=1, tool="fetch_source_b", params={}),
            Step(idx=2, tool="compose_reply", params={}),
        ],
        faults={},
    )


async def capture_messages(tools):
    calls = {"n": 0}
    seen = []

    async def fake_chat(model, messages):
        seen.append(json.dumps(messages[-1]["content"]))
        idx = min(calls["n"], len(tools) - 1)
        calls["n"] += 1
        return f'{{"tool": "{tools[idx]}"}}', 10

    old = harness.chat
    harness.chat = fake_chat
    try:
        await harness.run_dynamic(mk_task(), "m", ledger=LEDGER)
        return seen
    finally:
        harness.chat = old


LEDGER = None


def test_no_ledger_zero_change():
    globals()["LEDGER"] = None
    seen = asyncio.run(capture_messages(["fetch_source_a"]))
    assert all("State:" not in s for s in seen)


def test_state_ledger_enumerates_done_and_missing():
    globals()["LEDGER"] = "state"
    seen = asyncio.run(capture_messages(["fetch_source_a", "fetch_source_a"]))
    assert "State:" in seen[0]
    assert "0 of 3" in seen[0] and "fetch_source_a" in seen[0]
    assert "1 of 3" in seen[1] and "fetch_source_b" in seen[1]
    assert "compose_reply now" not in seen[1]


def test_instruct_ledger_carries_stop_instruction():
    globals()["LEDGER"] = "instruct"
    seen = asyncio.run(capture_messages(["fetch_source_a", "fetch_source_b"]))
    assert "compose_reply now" in seen[0]


if __name__ == "__main__":
    globals()["LEDGER"] = None
    test_no_ledger_zero_change()
    globals()["LEDGER"] = "state"
    test_state_ledger_enumerates_done_and_missing()
    globals()["LEDGER"] = "instruct"
    test_instruct_ledger_carries_stop_instruction()
    print("PASS")
