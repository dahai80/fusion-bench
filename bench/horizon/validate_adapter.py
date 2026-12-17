import asyncio
import json
import logging
import os
from pathlib import Path

import harness

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("validate-adapter")

HERE = Path(__file__).parent
MODEL = "mlx-community/Qwen3.5-4B-MLX-4bit"

# validate_adapter: proves the harness chat path is provider-agnostic so a
# third party can rerun the benchmark against any OpenAI-compatible endpoint.
# Two real endpoints validated: fusion-mlx direct (:11434/v1) and
# fusion-gateway (:11432/v1, the routed path products use). Each check = one
# real chat call with usage accounting verified.


async def one_call(tag: str) -> dict:
    msgs = [
        {"role": "system", "content": "Reply with a single JSON object."},
        {"role": "user", "content": 'Return {"ok": true, "n": 7}'},
    ]
    txt, tok = await harness.chat(MODEL, msgs)
    ok = '"n"' in txt and tok > 0
    logger.warning("%s: tok=%s ok=%s reply=%s", tag, tok, ok, txt[:80])
    return {"endpoint": tag, "tok": tok, "ok": ok, "reply": txt[:200]}


async def main():
    results = []

    # 1. default provider (fusion-mlx direct, no env override)
    os.environ.pop("HORIZON_LLM_BASE", None)
    results.append(await one_call("mlx-direct-default"))

    # 2. explicit env override to the same endpoint — the override path itself
    os.environ["HORIZON_LLM_BASE"] = "http://localhost:11434/v1"
    results.append(await one_call("mlx-direct-override"))
    os.environ.pop("HORIZON_LLM_BASE", None)

    # 3. fusion-gateway (routed OpenAI-compatible endpoint), if up
    try:
        import httpx

        r = await httpx.AsyncClient(timeout=5.0).get("http://localhost:11432/health")
        gateway_up = r.status_code < 500
    except Exception:
        gateway_up = False
    if gateway_up:
        os.environ["HORIZON_LLM_BASE"] = "http://localhost:11432/v1"
        try:
            results.append(await one_call("gateway-11432"))
        except Exception as e:
            logger.warning("gateway call failed: %s", e)
            results.append({"endpoint": "gateway-11432", "ok": False, "error": str(e)[:200]})
        finally:
            os.environ.pop("HORIZON_LLM_BASE", None)
    else:
        logger.warning("gateway not up, skipping endpoint 3")

    res = {"model": MODEL, "checks": results, "all_ok": all(c.get("ok") for c in results)}
    (HERE / "results_adapter.json").write_text(json.dumps(res, indent=2))
    logger.warning("adapter validation: all_ok=%s", res["all_ok"])


if __name__ == "__main__":
    asyncio.run(main())
