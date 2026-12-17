"""Signed L2 gate-report producer for fusion-gateway (issue #153).

Optional integration: submits quality-gate results to the gateway's
authenticated ingestion surface (POST /gateway/v1/bench/l2/reports).
Completely separate from the anonymous POST /api/benchmarks upload path.
Signing envelope: HMAC-SHA256 over
  ASCII("FUSION-BENCH-L2-V1\n") || timestamp || "\\n" || nonce || "\\n" || raw_body
"""

import hashlib
import hmac
import json
import logging
import os
import secrets
import time

import httpx

logger = logging.getLogger(__name__)

SIGNING_PREFIX = b"FUSION-BENCH-L2-V1\n"
DEFAULT_ENDPOINT = "http://localhost:11432/gateway/v1/bench/l2/reports"


class GatewayL2Error(RuntimeError):
    def __init__(self, status: int, detail: str):
        super().__init__(f"gateway L2 report rejected: status={status} detail={detail}")
        self.status = status
        self.detail = detail


def _config() -> tuple[str, str, str]:
    secret = os.environ.get("FG_BENCH_L2_HMAC_SECRET", "")
    endpoint = os.environ.get("FG_BENCH_L2_ENDPOINT", DEFAULT_ENDPOINT)
    gateway_key = os.environ.get("FG_BENCH_L2_GATEWAY_KEY", "")
    return secret, endpoint, gateway_key


def sign_request(secret: str, timestamp: str, nonce: str, body: bytes) -> str:
    mac = hmac.new(
        secret.encode("utf-8"),
        SIGNING_PREFIX + timestamp.encode("ascii") + b"\n" + nonce.encode("ascii") + b"\n" + body,
        hashlib.sha256,
    )
    return "hmac-sha256=" + mac.hexdigest()


def _validate_report(report: dict) -> None:
    if not isinstance(report, dict):
        raise GatewayL2Error(0, "report must be a JSON object")
    if not isinstance(report.get("report_id"), str) or not report.get("report_id"):
        raise GatewayL2Error(0, "report_id must be a nonempty string")
    if not isinstance(report.get("verdict"), str) or not report.get("verdict"):
        raise GatewayL2Error(0, "verdict must be a nonempty string")


async def submit_l2_report(report: dict, timeout: float = 10.0) -> dict:
    secret, endpoint, gateway_key = _config()
    if not secret:
        logger.info("L2 gateway reporting disabled: FG_BENCH_L2_HMAC_SECRET not set")
        return {"status": "disabled"}
    _validate_report(report)
    body = json.dumps(report, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(time.time()))
    nonce = secrets.token_hex(16)
    headers = {
        "Content-Type": "application/json",
        "X-Fusion-Bench-Timestamp": timestamp,
        "X-Fusion-Bench-Nonce": nonce,
        "X-Fusion-Bench-Signature": sign_request(secret, timestamp, nonce, body),
    }
    if gateway_key:
        headers["Authorization"] = "Bearer " + gateway_key
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(endpoint, content=body, headers=headers)
    except httpx.HTTPError as exc:
        logger.error("L2 gateway report transport failure: %s", exc)
        raise GatewayL2Error(0, f"transport error: {exc}") from exc
    if resp.status_code >= 300:
        logger.error(
            "L2 gateway report rejected: report_id=%s status=%d body=%s",
            report.get("report_id"),
            resp.status_code,
            resp.text[:500],
        )
        raise GatewayL2Error(resp.status_code, resp.text[:500])
    logger.info(
        "L2 gateway report accepted: report_id=%s status=%d",
        report.get("report_id"),
        resp.status_code,
    )
    return {"status": "accepted", "report_id": report.get("report_id"), "http_status": resp.status_code}


def build_gate_report(suite_id: str, model: str, overall_passed: bool, gate_results: list) -> dict:
    return {
        "report_id": f"fusion-bench-{suite_id}",
        "verdict": "pass" if overall_passed else "fail",
        "producer": "fusion-bench",
        "model": model,
        "suite_id": suite_id,
        "gates": [
            {
                "gate_id": g.gate_id,
                "gate_name": g.gate_name,
                "passed": g.passed,
                "metric_value": g.metric_value,
                "threshold": g.threshold,
            }
            for g in gate_results
        ],
        "ts": int(time.time()),
    }
