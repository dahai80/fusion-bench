# Delivery-completeness semantics (arXiv 2611.20218 SWE-CoWork).
# SWE-CoWork's central measurement: leading agents satisfy ~63% of
# fail-to-pass tests but complete fewer than 8% of full assignments —
# per-subtask success does not compose into delivered work when
# requirements are scattered across an organization. This module gives
# the horizon suite that second axis: a Task may declare Requirements
# revealed only by specific steps' outputs, and "delivered" demands both
# task-level success AND every requirement recovered AND mentioned in
# the compose_reply artifact. check_success alone stays unchanged.

from tasks import Requirement, Step, Task


def _output_for(outputs: list, step_idx: int) -> dict | None:
    for out in outputs:
        if out.get("step_idx") == step_idx:
            return out
    return None


def recovered_requirements(task: Task, outputs: list) -> set:
    recovered = set()
    for req in getattr(task, "requirements", []):
        out = _output_for(outputs, req.source_step)
        if out and req.req_id in (out.get("payload", {}).get("reveals") or []):
            recovered.add(req.req_id)
    return recovered


def compose_reply_payload(outputs: list) -> dict | None:
    for out in outputs:
        if out.get("tool") == "compose_reply":
            return out.get("payload", {}).get("reply")
    return None


def delivery_gaps(task: Task, outputs: list) -> dict:
    recovered = recovered_requirements(task, outputs)
    reply = compose_reply_payload(outputs) or {}
    mentioned = set(reply.get("mentions") or [])
    return {
        "missing_recovery": sorted(
            req.req_id for req in getattr(task, "requirements", []) if req.req_id not in recovered
        ),
        "missing_in_reply": sorted(
            req.req_id
            for req in getattr(task, "requirements", [])
            if req.needs_in_reply and req.req_id in recovered and req.req_id not in mentioned
        ),
    }


def delivered(task: Task, outputs: list) -> bool:
    gaps = delivery_gaps(task, outputs)
    return not gaps["missing_recovery"] and not gaps["missing_in_reply"]


def make_delivery_task(seed: int = 7) -> Task:
    # Deterministic SWE-CoWork-shaped task: three colleague sources, each
    # revealing one requirement; requirements must be recovered BEFORE
    # compose_reply and handed off in it. Filler steps sit between so the
    # controller has room to stop early — the gap SWE-CoWork measures.
    import random

    rng = random.Random(seed)
    channels = ["alice", "bob", "carol"]
    rng.shuffle(channels)
    # Unique tool names per source: run_dynamic dedupes by tool NAME, so
    # three same-named fetch_source steps would collapse into one execution.
    steps = [Step(idx=i, tool=f"fetch_source_{ch}", params={"channel": ch}) for i, ch in enumerate(channels)]
    steps.append(Step(idx=3, tool="validate_schema", params={}))
    steps.append(Step(idx=4, tool="compute_metric", params={}))
    steps.append(Step(idx=5, tool="compose_reply", params={}))
    return Task(
        name=f"delivery-{seed}",
        steps=steps,
        faults={},
        requirements=[Requirement(req_id=f"R{i + 1}", source_step=i) for i in range(3)],
    )


def delivery_report_from_history(task: Task, history: list) -> dict:
    # SWE-CoWork gap measurement on a dynamic-run history: a requirement is
    # recovered only when its source step ran BEFORE compose_reply; recovery
    # after the reply is a handoff-ordering fault (missing_in_reply). History
    # entries carry the executed step index as "idx" (run_dynamic appends it).
    reply_turn = next((i for i, e in enumerate(history) if e.get("tool") == "compose_reply"), None)
    executed = {(e.get("idx"), e.get("turn")) for e in history if e.get("idx") is not None}
    missing_recovery, missing_in_reply = [], []
    for req in getattr(task, "requirements", []):
        turns = sorted(t for idx, t in executed if idx == req.source_step)
        if not turns:
            missing_recovery.append(req.req_id)
        elif reply_turn is None or turns[0] > reply_turn:
            missing_in_reply.append(req.req_id)
    return {
        "delivered": not missing_recovery and not missing_in_reply,
        "missing_recovery": sorted(missing_recovery),
        "missing_in_reply": sorted(missing_in_reply),
    }


def validate_claim_evidence(task: Task, history: list) -> dict:
    # Evidence contract (arXiv 2610.09286 No Trace, No Claim): a handoff
    # claim is valid only when EVERY requirement cites a source step that
    # executed BEFORE compose_reply AND whose payload reveals it. Rejects
    # mechanically: premature claims (nothing executed), fabricated refs
    # (cited source does not reveal the req), recovery after the reply,
    # and unclaimed requirements. Claim refs live in the reply payload's
    # "evidence" list as {req_id, source_step}.
    reply_turn = next((i for i, e in enumerate(history) if e.get("tool") == "compose_reply"), None)
    executed = {}
    for e in history:
        if e.get("idx") is not None:
            executed[e["idx"]] = (e["turn"], e.get("payload", {}))
    refs = {}
    for e in history:
        if e.get("tool") == "compose_reply":
            for ref in (e.get("payload", {}).get("reply", {}) or {}).get("evidence") or []:
                refs[ref.get("req_id")] = ref.get("source_step")
    rejected = []
    for req in getattr(task, "requirements", []):
        rid = req.req_id
        if rid not in refs:
            # No evidence cited at all = premature-style claim (nothing to
            # inspect); partial refs missing one req = unclaimed.
            rejected.append({"req_id": rid, "reason": "no_executed_source" if not refs else "unclaimed"})
            continue
        src = refs[rid]
        if src not in executed:
            rejected.append({"req_id": rid, "reason": "no_executed_source"})
            continue
        turn, payload = executed[src]
        if reply_turn is not None and turn > reply_turn:
            rejected.append({"req_id": rid, "reason": "source_after_reply"})
            continue
        if rid not in (payload.get("reveals") or []):
            rejected.append({"req_id": rid, "reason": "source_not_revealing"})
    return {"claim_valid": not rejected, "rejected": rejected}
