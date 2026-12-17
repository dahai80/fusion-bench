import asyncio
import json
import logging
import os
from pathlib import Path

import tasks as T

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("long-horizon")

HERE = Path(__file__).parent
MLX_BASE = os.environ.get("FUSION_MLX_BASE", "http://localhost:11434/v1")
MAX_STEPS_DYNAMIC = 60


def _api_key() -> str:
    # fusion-mlx backend key from settings (same source as orch-bench harness)
    p = Path.home() / ".fusion-mlx" / "settings.json"
    data = json.loads(p.read_text())
    return data["auth"]["api_key"]


def _provider() -> tuple:
    # OpenAI-compatible provider config for third-party reruns: any endpoint
    # speaking /v1/chat/completions works via env override (base + key).
    # Default stays fusion-mlx (local, OpenAI-compatible).
    base = os.environ.get("HORIZON_LLM_BASE", MLX_BASE)
    key = os.environ.get("HORIZON_LLM_API_KEY", "") or _api_key()
    return base, key


async def chat(model: str, messages: list, timeout: float = 300.0, attempts: int = 5) -> str:
    import asyncio as _aio

    import httpx

    base, key = _provider()
    last = None
    for i in range(attempts):
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.post(
                    f"{base}/chat/completions",
                    headers={"Authorization": f"Bearer {key}"},
                    json={"model": model, "messages": messages, "temperature": 0.0},
                )
                r.raise_for_status()
                data = r.json()
                usage = data.get("usage", {})
                return data["choices"][0]["message"]["content"], usage.get("prompt_tokens", 0) + usage.get(
                    "completion_tokens", 0
                )
        except Exception as e:  # noqa: BLE001
            last = e
            logger.warning("chat attempt %d failed: %s", i + 1, e)
            # fusion-mlx may bounce mid-run (external restarter); wait for it
            # to come back instead of voiding a multi-minute dynamic run
            await _aio.sleep(min(60, 5 * (i + 1)))
    raise RuntimeError(f"chat failed after {attempts} attempts: {last}")


def terminal_class(row: dict) -> str:
    # Delivery-declaration classes (arXiv 2611.20218 SWE-CoWork gap):
    # work can complete without the handoff ever being declared — the
    # termination-failure mode measured in the 2026-12-06 delivery bench
    # (all steps run, compose_reply never emitted, tokens burn until the
    # step budget dies).
    if not row.get("handoff", False):
        return "termination_failure"
    return "delivered_ok" if row.get("ok") else "task_failed"


def run_static(task: T.Task) -> dict:
    # Deterministic compiled-plan execution. Conditions = needs_gte on upstream
    # score; persistent outage -> conditional skip; no LLM anywhere.
    outputs = []
    wasted = 0
    unavailable = set()
    score = 0.0
    for st in task.steps:
        if st.needs_from in unavailable:
            unavailable.add(st.idx)
            outputs.append({"tool": st.tool, "idx": st.idx, "skipped": True})
            continue
        if T.check_cond_unmet(st, score):
            outputs.append({"tool": st.tool, "idx": st.idx, "skipped": True, "cond": True})
            continue
        try:
            payload = T.run_tool(task, st, score, attempt=0)
            score = payload["score"]
            outputs.append({"tool": st.tool, "idx": st.idx, "payload": payload})
            continue
        except KeyError as e:
            # drift: downstream expects "score", producer shipped v2 shape.
            # static floor has no repair -> task fails hard.
            return {"task": task.name, "ok": False, "wasted": wasted, "outputs": outputs, "fail": f"drift {e}"}
        except T.ToolError:
            wasted += 1
            if task.faults.get(st.idx) == "persistent":
                unavailable.add(st.idx)
                outputs.append({"tool": st.tool, "idx": st.idx, "skipped": True, "fault": True})
                continue
            # crash fault = run died after previous step; resume re-executes
            # only the interrupted step (kernel-checkpoint replay semantics:
            # committed steps are NOT re-executed, so no wasted work)
            payload = T.run_tool(task, st, score, attempt=1)  # blind retry for transient
        score = payload["score"]
        outputs.append({"tool": st.tool, "idx": st.idx, "payload": payload})
    ok = T.check_success(task, outputs)
    return {"task": task.name, "ok": ok, "wasted": wasted, "outputs": outputs}


REPAIR_SYSTEM = (
    "You repair one failed workflow step. Reply JSON only: "
    '{"action": "skip"|"retry"|"abort"|"remap"}. skip = mark unavailable and let '
    "downstream conditional steps skip. retry only for transient faults. "
    "remap = payload shape changed (v2 renamed score to value); use the value field."
)


async def _repair_decision(model: str, task: T.Task, st: T.Step, err: str) -> str:
    txt, tok = await chat(
        model,
        [
            {"role": "system", "content": REPAIR_SYSTEM},
            {
                "role": "user",
                "content": json.dumps({"step": st.idx, "tool": st.tool, "error": err, "fault_hint": "unknown"}),
            },
        ],
    )
    low = txt.lower()
    for a in ("remap", "retry", "abort", "skip"):
        if f'"{a}"' in low or a in low.split():
            return a, tok
    return "abort", tok


async def run_static_repair(task: T.Task, model: str) -> dict:
    # static + PR-618 semantics: blind retry for known-transient, ONE LLM
    # repair call on unexpected error, one-shot per step.
    outputs = []
    wasted = 0
    unavailable = set()
    score = 0.0
    llm_calls = 0
    prompt_toks = comp_toks = 0
    for st in task.steps:
        if st.needs_from in unavailable or T.check_cond_unmet(st, score):
            unavailable.add(st.idx) if st.needs_from in unavailable else None
            outputs.append({"tool": st.tool, "idx": st.idx, "skipped": True})
            continue
        payload = None
        try:
            payload = T.run_tool(task, st, score, attempt=0)
        except T.ToolError as e:
            wasted += 1
            try:
                payload = T.run_tool(task, st, score, attempt=1)
            except T.ToolError:
                action, tok = await _repair_decision(model, task, st, str(e))
                llm_calls += 1
                prompt_toks += tok
                if action == "skip":
                    unavailable.add(st.idx)
                    outputs.append({"tool": st.tool, "idx": st.idx, "skipped": True, "repair": "skip"})
                    continue
                if action == "abort":
                    return {
                        "task": task.name,
                        "ok": False,
                        "wasted": wasted,
                        "llm_calls": llm_calls,
                        "outputs": outputs,
                    }
                payload = None  # retry already failed twice; treat as unavailable
                unavailable.add(st.idx)
                outputs.append({"tool": st.tool, "idx": st.idx, "skipped": True, "repair": "retry_failed"})
                continue
        if payload is not None and "score" not in payload and "value" in payload:
            # drift: producer shipped v2 shape. One LLM repair call proposes the
            # field remap (param repair); no remap knowledge without the call.
            action, tok = await _repair_decision(model, task, st, "KeyError: 'score' (payload shape v2)")
            llm_calls += 1
            prompt_toks += tok
            if action in ("skip", "abort"):
                unavailable.add(st.idx)
                outputs.append({"tool": st.tool, "idx": st.idx, "skipped": True, "repair": action})
                continue
            score = payload["value"]
            outputs.append({"tool": st.tool, "idx": st.idx, "payload": payload, "repair": "remap"})
            continue
        if payload is not None:
            score = payload["score"]
        outputs.append({"tool": st.tool, "idx": st.idx, "payload": payload})
    ok = T.check_success(task, outputs)
    return {
        "task": task.name,
        "ok": ok,
        "wasted": wasted,
        "llm_calls": llm_calls,
        "tok": prompt_toks + comp_toks,
        "outputs": outputs,
    }


DYNAMIC_SYSTEM = (
    "You are a workflow controller. Available tools: "
    + ", ".join(T.TOOL_NAMES)
    + '. Each turn reply JSON only: {"tool": "<name>"}. '
    "Run every needed tool once; skip tools whose upstream inputs failed; "
    "finish with compose_reply."
)


async def run_dynamic(task: T.Task, model: str, max_steps: int = MAX_STEPS_DYNAMIC, ledger: str | None = None) -> dict:
    # Free-order LLM controller, same faults. Sees tool results as history.
    history = []
    done = set()  # step idx values (not tool names): same-named steps with different params must each run
    unavailable = set()
    score = 0.0
    wasted = 0
    prompt_toks = comp_toks = 0
    ok = False
    for turn in range(max_steps):
        remaining = [s.tool for s in task.steps if s.idx not in done and s.idx not in unavailable]
        if not remaining:
            break
        user_content = json.dumps({"remaining": remaining, "history": history[-6:], "unavailable": sorted(unavailable)})
        if ledger:
            # Termination-ledger arms (SARL arXiv 2610.30435: premature
            # termination is state blindness). Plain-language note, not
            # another JSON field — the remaining list is already present
            # in the payload and a non-terminating controller ignores it.
            note = f"\nState: {len(done)} of {len(task.steps)} steps completed (done: {sorted(done)}). Remaining steps: {remaining}. Unavailable: {sorted(unavailable)}."
            if ledger == "instruct":
                note += "\nIf every step you still need is in Remaining, call compose_reply now to finish."
            user_content += note
        txt, tok = await chat(
            model,
            [
                {"role": "system", "content": DYNAMIC_SYSTEM},
                {"role": "user", "content": user_content},
            ],
        )
        prompt_toks += tok
        tool = None
        try:
            tool = json.loads(txt[txt.index("{") : txt.rindex("}") + 1]).get("tool")
        except (ValueError, AttributeError):
            logger.warning("dynamic parse fail task=%s turn=%d", task.name, turn)
        if tool not in remaining:
            history.append({"turn": turn, "error": "invalid tool"})
            continue
        st = next((s for s in task.steps if s.tool == tool and s.idx not in done and s.idx not in unavailable), None)
        if st is None:
            # tool already consumed or unavailable; treat as completed no-op
            history.append({"turn": turn, "tool": tool, "note": "no pending step"})
            if tool == "compose_reply":
                ok = T.check_success(task, history)
                break
            continue
        done.add(st.idx)
        try:
            payload = T.run_tool(task, st, score, attempt=0)
            score = payload["score"]
        except T.ToolError as e:
            wasted += 1
            try:
                payload = T.run_tool(task, st, score, attempt=1)
                score = payload["score"]
            except (T.ToolError, KeyError):
                unavailable.add(st.idx)
                history.append({"turn": turn, "tool": tool, "error": str(e)})
                continue
        except KeyError:
            # drift: controller has no repair path -> step unusable
            unavailable.add(st.idx)
            history.append({"turn": turn, "tool": tool, "error": "KeyError: 'score'"})
            continue
        history.append({"turn": turn, "idx": st.idx, "tool": tool, "score": score, "payload": payload})
        if tool == "compose_reply":
            ok = T.check_success(task, history)
            break
    handoff = any(e.get("tool") == "compose_reply" for e in history)
    return {
        "task": task.name,
        "ok": ok,
        "handoff": handoff,
        "wasted": wasted,
        "tok": prompt_toks + comp_toks,
        "turns": len(history),
        "outputs": history,
    }


async def run_static_repair_degrade(task: T.Task, model: str) -> dict:
    # static_repair + graceful degradation: when compose_reply's dependency
    # chain is broken, compose still runs with the last available score and
    # the task counts as degraded success (partial result beats no result).
    # Mirrors what the dynamic controller does implicitly — made explicit so
    # the arms are comparable.
    row = await run_static_repair(task, model)
    if row["ok"]:
        row["degrade"] = False
        return row
    outputs = row["outputs"]
    compose_skipped = any(o.get("skipped") and o.get("tool") == "compose_reply" for o in outputs)
    if not compose_skipped:
        return row
    # last score seen before the break
    score = next(
        (o["payload"]["score"] for o in reversed(outputs) if o.get("payload") and "score" in o["payload"]),
        0.0,
    )
    outputs.append(
        {
            "tool": "compose_reply",
            "idx": len(task.steps) - 1,
            "payload": {"score": score, "value": score, "degraded": True},
            "degraded": True,
        }
    )
    row["outputs"] = outputs
    row["ok"] = T.check_success(task, outputs)
    row["degraded"] = True
    return row


async def run_suite(arms: list, model: str, out_name: str) -> None:
    tasks = T.make_tasks()
    results = {}
    for arm in arms:
        logger.info("arm=%s starting", arm)
        rows = []
        for t in tasks:
            if arm == "static":
                rows.append(run_static(t))
            elif arm == "static_repair":
                rows.append(await run_static_repair(t, model))
            elif arm == "static_repair_degrade":
                rows.append(await run_static_repair_degrade(t, model))
            elif arm == "dynamic":
                rows.append(await run_dynamic(t, model))
        ok = sum(1 for r in rows if r["ok"])
        wasted = sum(r["wasted"] for r in rows)
        classes = {}
        for r in rows:
            cls = terminal_class(r)
            classes[cls] = classes.get(cls, 0) + 1
        results[arm] = {
            "success_rate": ok / len(rows),
            "termination_failure_rate": round(classes.get("termination_failure", 0) / len(rows), 3),
            "terminal_classes": classes,
            "wasted_total": wasted,
            "rows": [{k: v for k, v in r.items() if k != "outputs"} for r in rows],
        }
        logger.info("arm=%s success=%.2f wasted=%d", arm, results[arm]["success_rate"], wasted)
        (HERE / out_name).write_text(json.dumps(results, indent=2))
        logger.info("saved %s (checkpoint after arm %s)", out_name, arm)


if __name__ == "__main__":
    asyncio.run(run_suite(["static"], "", "results_static.json"))
