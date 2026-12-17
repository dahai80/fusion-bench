# SWE-CoWork delivery-gap measurement on the horizon dynamic arm.
# Question: do small local controllers consult every requirement-bearing
# colleague source BEFORE composing the reply, or stop early (the gap
# arXiv 2611.20218 measures: 63% of tests pass, <8% of assignments deliver)?
#
# Run: python run_delivery_bench.py   (2 delivery tasks x 2 models, real mlx)

import asyncio
import json
import logging

import harness
from delivery import delivery_report_from_history, make_delivery_task

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("horizon.delivery-bench")

MODELS = {
    "qwen4b": "mlx-community/Qwen3.5-4B-MLX-4bit",
    "llama8b": "mlx-community/Llama-3.1-8B-Instruct-4bit",
}
SEEDS = [7, 11]


async def main():
    runs = []
    for m_name, model in MODELS.items():
        for seed in SEEDS:
            task = make_delivery_task(seed)
            out = await harness.run_dynamic(task, model)
            rep = delivery_report_from_history(task, out["outputs"])
            runs.append(
                {
                    "model": m_name,
                    "seed": seed,
                    "ok": out["ok"],
                    "turns": out["turns"],
                    "tokens": out["tok"],
                    **rep,
                    "executed": [e.get("tool") for e in out["outputs"]],
                }
            )
            logger.info(
                "%s seed=%d ok=%s delivered=%s missing_recovery=%s missing_in_reply=%s",
                m_name,
                seed,
                out["ok"],
                rep["delivered"],
                rep["missing_recovery"],
                rep["missing_in_reply"],
            )

    res = {"models": MODELS, "seeds": SEEDS, "runs": runs}
    for m_name in MODELS:
        sub = [r for r in runs if r["model"] == m_name]
        res[f"{m_name}_delivery_rate"] = round(sum(1 for r in sub if r["delivered"]) / len(sub), 3) if sub else None
    print(json.dumps(res, indent=2))
    with open("results_delivery_bench.json", "w") as fh:
        json.dump(res, fh, indent=2)
    logger.info("results written to results_delivery_bench.json")


if __name__ == "__main__":
    asyncio.run(main())
