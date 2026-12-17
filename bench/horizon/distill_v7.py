import asyncio
import json
import logging
import random
import re
from pathlib import Path

import harness
import tasks as T
from distill_v3 import run_compiled

logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("distill-v7")

HERE = Path(__file__).parent
MODEL = "mlx-community/Qwen3-32B-4bit"

ALIGN_SYSTEM = (
    "You align a workflow plan written for one tool vocabulary onto a target "
    "system's tool vocabulary. Reply JSON only: "
    '{"remap": {"<old_tool>": "<new_tool>"}}. '
    "Map every plan step to the target tool with the same function, guided by "
    "the target tool descriptions. The mapping MUST be one-to-one: the number "
    "of distinct old tools equals the number of distinct target tools, and "
    "each target tool is used for exactly one old tool (plans key conditions "
    "on unique tool ids, so merging two old tools onto one target corrupts "
    "the plan). Never map anything to compose_reply; it keeps its name."
)


def base_of(tool: str) -> str:
    # "fetch_source_0" / "x_fetch_source_0" -> "fetch_source"
    name = re.sub(r"^x_", "", tool)
    return re.sub(r"_\d+$", "", name)


async def align_plan(model: str, plan: dict, target_tools: list) -> tuple:
    """One LLM call: old plan tool names -> target vocabulary. Returns
    (remapped_plan, tokens). when-var prefixes are rewritten too.
    target_tools: [{'tool': name, 'function': semantic-base}] — callers own
    the descriptions; scrambled names carry none in the name itself."""
    mapping_hint = target_tools
    txt, tok = await harness.chat(
        model,
        [
            {"role": "system", "content": ALIGN_SYSTEM},
            {"role": "user", "content": json.dumps({"plan": plan["steps"], "target_tools": mapping_hint})},
        ],
    )
    remap = json.loads(txt[txt.index("{") : txt.rindex("}") + 1]).get("remap") or {}
    remap["compose_reply"] = "compose_reply"
    # v11 lesson: bijection is part of the alignment contract — an LLM that
    # merges tools onto one target corrupts the plan silently (the strict
    # output predicate does NOT catch it). Fail loudly instead.
    from plan_integrity import check_remap_bijective

    integrity = check_remap_bijective(remap)
    if not integrity["ok"]:
        raise ValueError(
            f"alignment remap not injective: duplicate targets {integrity['duplicate_targets']} "
            f"({integrity['src_count']} src -> {integrity['dst_count']} dst)"
        )
    steps = []
    for s in plan["steps"]:
        ns = dict(s)
        old = ns.get("tool", "")
        ns["tool"] = remap.get(old, old)
        when = ns.get("when")
        if isinstance(when, dict) and when.get("var"):
            vt, _, vk = when["var"].partition(".")
            ns["when"] = {
                "var": remap.get(vt, vt) + ("." + vk if vk else ""),
                **{k: v for k, v in when.items() if k != "var"},
            }
        steps.append(ns)
    return {"steps": steps}, tok


def scramble_family(family: list, seed: int = 99) -> tuple:
    """Rename every non-compose tool to a random id; descriptions (the base
    function) survive only in the alignment hint, not in the name."""
    rng = random.Random(seed)
    words = ["zephyr", "quill", "moss", "tundra", "cobalt", "ember", "opal", "ridge", "flint", "drift"]
    mapping = {}
    for t in family:
        for s in t.steps:
            if s.tool == "compose_reply" or s.tool in mapping:
                continue
            mapping[s.tool] = f"{rng.choice(words)}_{rng.choice(words)}_{rng.randrange(100)}"
    for t in family:
        for s in t.steps:
            s.tool = mapping.get(s.tool, s.tool)
    return family, mapping


async def run_arm(name: str, fam_heldout: list, plan: dict) -> dict:
    rows = []
    for t in fam_heldout:
        r = await run_compiled(plan, t, MODEL)
        unknown = sum(1 for o in (r.get("outputs") or []) if o.get("skipped") and o.get("unknown"))
        rows.append(
            {
                "task": t.name,
                "ok": r["ok"],
                "strict": T.check_success(t, r["outputs"]),
                "unknown": unknown,
                "tok": r["tok"],
                "llm_calls": r["llm_calls"],
                "degraded": r.get("degraded", False),
            }
        )
        logger.warning(
            "%s %s ok=%s strict=%s unknown=%d tok=%d", name, t.name, r["ok"], rows[-1]["strict"], unknown, r["tok"]
        )
    n = len(rows)
    return {
        "arm": name,
        "lenient_ok": sum(1 for r in rows if r["ok"]) / n,
        "strict_ok": sum(1 for r in rows if r["strict"]) / n,
        "avg_unknown": sum(r["unknown"] for r in rows) / n,
        "rows": rows,
    }


async def main():
    plan_a = json.loads((HERE / "results_v4_consensus_plan.json").read_text())["plan"]
    fam_b2 = T.make_family(structure_seed=8, tool_prefix="x_")
    heldout = fam_b2[5:]
    b2_tools = [s.tool for s in fam_b2[0].steps]

    # arm 1: mechanical vocabulary (x_ prefix), one alignment call; the base
    # function is derivable from the name itself
    hint_direct = [{"tool": t, "function": base_of(t)} for t in b2_tools if t != "compose_reply"]
    plan_aligned, tok_align1 = await align_plan(MODEL, plan_a, hint_direct)
    logger.warning("align direct: %d remaps in %d tok", len(plan_aligned["steps"]), tok_align1)
    direct = await run_arm("direct", heldout, plan_aligned)

    # arm 2: scrambled vocabulary — names carry no semantics; the alignment
    # hint carries the true function, recovered from the pre-scramble names
    fam_scr = T.make_family(structure_seed=8, tool_prefix="x_")
    fam_scr, mapping = scramble_family(fam_scr)
    heldout_scr = fam_scr[5:]
    hint_scr = [{"tool": new, "function": base_of(orig)} for orig, new in mapping.items()]
    plan_scr, tok_align2 = await align_plan(MODEL, plan_a, hint_scr)
    logger.warning("align scrambled: %d remaps in %d tok", len(plan_scr["steps"]), tok_align2)
    scrambled = await run_arm("scrambled", heldout_scr, plan_scr)

    res = {
        "model": MODEL,
        "align_direct_tokens": tok_align1,
        "align_scrambled_tokens": tok_align2,
        "direct": direct,
        "scrambled": scrambled,
    }
    (HERE / "results_v7.json").write_text(json.dumps(res, indent=2))
    logger.warning(
        "v7 vocab alignment: direct strict %.2f, scrambled strict %.2f (v6 no-align strict was 0.0)",
        direct["strict_ok"],
        scrambled["strict_ok"],
    )


if __name__ == "__main__":
    asyncio.run(main())
