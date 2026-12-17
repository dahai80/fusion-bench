import asyncio
import json
import logging

import delivery
import harness
from harness import terminal_class

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", filename="termination_bench_run.log"
)

MODELS = ["mlx-community/Qwen3.5-4B-MLX-4bit", "mlx-community/Llama-3.1-8B-Instruct-4bit"]
ARMS = [None, "state", "instruct"]
SEEDS = [7, 11]


async def main():
    rows = []
    for model in MODELS:
        for seed in SEEDS:
            task = delivery.make_delivery_task(seed)
            for arm in ARMS:
                out = await harness.run_dynamic(task, model, ledger=arm)
                rep = delivery.delivery_report_from_history(
                    task, out["history"] if "history" in out else out["outputs"]
                )
                rows.append(
                    {
                        "model": model.split("/")[-1],
                        "seed": seed,
                        "arm": arm or "baseline",
                        "ok": out["ok"],
                        "handoff": out["handoff"],
                        "turns": out["turns"],
                        "tok": out["tok"],
                        "terminal_class": terminal_class(out),
                        "delivered_report": rep,
                    }
                )
                logging.info(
                    "row model=%s seed=%d arm=%s class=%s turns=%d",
                    rows[-1]["model"],
                    seed,
                    arm,
                    rows[-1]["terminal_class"],
                    out["turns"],
                )
                print(
                    rows[-1]["model"],
                    seed,
                    rows[-1]["arm"],
                    rows[-1]["terminal_class"],
                    "turns",
                    out["turns"],
                    "tok",
                    out["tok"],
                )
    with open("results_termination_bench.json", "w") as f:
        json.dump(rows, f, indent=2)
    for model in {r["model"] for r in rows}:
        for arm in [r["arm"] for r in rows]:
            sel = [r for r in rows if r["model"] == model and r["arm"] == arm]
            tf = sum(1 for r in sel if r["terminal_class"] == "termination_failure")
            dv = sum(1 for r in sel if r["terminal_class"] == "delivered_ok")
            logging.info(
                "agg model=%s arm=%s n=%d delivered_ok=%d termination_failure=%d", model, arm, len(sel), dv, tf
            )


if __name__ == "__main__":
    asyncio.run(main())
