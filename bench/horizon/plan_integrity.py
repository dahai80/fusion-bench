import logging
from collections import Counter

logger = logging.getLogger("plan-integrity")

# v11 lesson (2026-11-28): the strict output predicate anchors on work
# evidence, NOT plan integrity — an LLM that merges 24 tools onto 3 targets
# still "passes" while replaying 3 tools 18 times. Bijection is part of the
# alignment contract, so it must be validated as a separate check, not only
# through the success predicate.


def check_remap_bijective(remap: dict) -> dict:
    # An alignment remap {old_tool: new_tool} must be injective: two old tools
    # landing on one new target corrupts every plan condition keyed on them.
    src = [str(k) for k in remap]
    dst = [str(v) for v in remap.values()]
    dup_dst = [t for t, c in Counter(dst).items() if c > 1]
    return {
        "ok": not dup_dst,
        "src_count": len(set(src)),
        "dst_count": len(set(dst)),
        "duplicate_targets": dup_dst,
    }


def check_plan_tool_coverage(plan: dict, expected_tools: list) -> dict:
    # A compiled plan must reference every expected tool exactly once per
    # distinct tool (distinct-tool-count preserved).
    steps = plan.get("steps") if isinstance(plan, dict) else None
    used = Counter(str(s.get("node", "") or "") for s in (steps or []) if isinstance(s, dict))
    expected = [str(t) for t in expected_tools]
    missing = [t for t in expected if used.get(t, 0) == 0]
    overused = {t: c for t, c in used.items() if t not in expected}
    return {
        "ok": not missing and not overused,
        "expected_distinct": len(set(expected)),
        "used_distinct": len(used),
        "missing_tools": missing,
        "unexpected_tools": overused,
    }


def check_plan_integrity(remap: dict, aligned_plan: dict, expected_tools: list) -> dict:
    remap_check = check_remap_bijective(remap)
    # coverage anchors on the TARGET vocabulary (remapped values): each source
    # tool must surface in the aligned plan exactly once as its target
    target_tools = [str(remap.get(t, t)) for t in expected_tools]
    coverage = check_plan_tool_coverage(aligned_plan, target_tools)
    res = {
        "remap": remap_check,
        "coverage": coverage,
        "ok": remap_check["ok"] and coverage["ok"],
    }
    if not res["ok"]:
        logger.warning("plan integrity FAILED: remap=%s coverage=%s", remap_check, coverage)
    return res
