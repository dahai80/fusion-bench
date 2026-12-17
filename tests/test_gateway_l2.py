import hashlib
import hmac as hmac_mod
import json

import httpx
import pytest

from fusion_bench.reporter.gateway_l2 import (
    SIGNING_PREFIX,
    GatewayL2Error,
    build_gate_report,
    sign_request,
    submit_l2_report,
)


class _Resp:
    def __init__(self, status_code=200, text="ok"):
        self.status_code = status_code
        self.text = text


class _CaptureClient:
    calls = []

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, content=None, headers=None):
        _CaptureClient.calls.append({"url": url, "content": content, "headers": headers})
        return _Resp()


def test_sign_request_envelope():
    body = b'{"a":1}'
    sig = sign_request("sekrit", "1234", "abcd", body)
    expected = hmac_mod.new(
        b"sekrit",
        b"FUSION-BENCH-L2-V1\n1234\nabcd\n" + body,
        hashlib.sha256,
    ).hexdigest()
    assert sig == "hmac-sha256=" + expected
    assert SIGNING_PREFIX == b"FUSION-BENCH-L2-V1\n"


async def test_submit_disabled_without_secret(monkeypatch):
    monkeypatch.delenv("FG_BENCH_L2_HMAC_SECRET", raising=False)
    result = await submit_l2_report({"report_id": "r1", "verdict": "pass"})
    assert result == {"status": "disabled"}


async def test_submit_rejects_invalid_report(monkeypatch):
    monkeypatch.setenv("FG_BENCH_L2_HMAC_SECRET", "sekrit")
    with pytest.raises(GatewayL2Error):
        await submit_l2_report({"verdict": "pass"})
    with pytest.raises(GatewayL2Error):
        await submit_l2_report({"report_id": "r1"})
    with pytest.raises(GatewayL2Error):
        await submit_l2_report("not-a-dict")


async def test_submit_signs_exact_bytes(monkeypatch):
    _CaptureClient.calls = []
    monkeypatch.setenv("FG_BENCH_L2_HMAC_SECRET", "sekrit")
    monkeypatch.setenv("FG_BENCH_L2_ENDPOINT", "http://gw.test/l2")
    monkeypatch.setattr(httpx, "AsyncClient", _CaptureClient)
    report = {"report_id": "r1", "verdict": "pass", "n": 1}
    result = await submit_l2_report(report)
    assert result["status"] == "accepted"
    call = _CaptureClient.calls[0]
    assert call["url"] == "http://gw.test/l2"
    body = call["content"]
    assert json.loads(body)["report_id"] == "r1"
    headers = call["headers"]
    expected = hmac_mod.new(
        b"sekrit",
        SIGNING_PREFIX
        + headers["X-Fusion-Bench-Timestamp"].encode("ascii")
        + b"\n"
        + headers["X-Fusion-Bench-Nonce"].encode("ascii")
        + b"\n"
        + body,
        hashlib.sha256,
    ).hexdigest()
    assert headers["X-Fusion-Bench-Signature"] == "hmac-sha256=" + expected
    assert "Authorization" not in headers
    ts = headers["X-Fusion-Bench-Timestamp"]
    assert ts.isdigit()
    nonce = headers["X-Fusion-Bench-Nonce"]
    assert 1 <= len(nonce) <= 128 and " " not in nonce and nonce.isprintable()


async def test_submit_fresh_nonce_per_call(monkeypatch):
    _CaptureClient.calls = []
    monkeypatch.setenv("FG_BENCH_L2_HMAC_SECRET", "sekrit")
    monkeypatch.setattr(httpx, "AsyncClient", _CaptureClient)
    report = {"report_id": "r1", "verdict": "pass"}
    await submit_l2_report(report)
    await submit_l2_report(report)
    n1 = _CaptureClient.calls[0]["headers"]["X-Fusion-Bench-Nonce"]
    n2 = _CaptureClient.calls[1]["headers"]["X-Fusion-Bench-Nonce"]
    assert n1 != n2


async def test_submit_sends_gateway_key(monkeypatch):
    _CaptureClient.calls = []
    monkeypatch.setenv("FG_BENCH_L2_HMAC_SECRET", "sekrit")
    monkeypatch.setenv("FG_BENCH_L2_GATEWAY_KEY", "gwk")
    monkeypatch.setattr(httpx, "AsyncClient", _CaptureClient)
    await submit_l2_report({"report_id": "r1", "verdict": "pass"})
    assert _CaptureClient.calls[0]["headers"]["Authorization"] == "Bearer gwk"


async def test_submit_surfaces_non_2xx(monkeypatch):
    class _FailClient(_CaptureClient):
        async def post(self, url, content=None, headers=None):
            return _Resp(status_code=401, text="bad signature")

    monkeypatch.setenv("FG_BENCH_L2_HMAC_SECRET", "sekrit")
    monkeypatch.setattr(httpx, "AsyncClient", _FailClient)
    with pytest.raises(GatewayL2Error) as exc_info:
        await submit_l2_report({"report_id": "r1", "verdict": "pass"})
    assert exc_info.value.status == 401


def test_build_gate_report_shape():
    gates = [
        type("G", (), {"gate_id": "g1", "gate_name": "acc", "passed": True, "metric_value": 0.9, "threshold": 0.8})()
    ]
    report = build_gate_report("s1", "m1", True, gates)
    assert report["report_id"] == "fusion-bench-s1"
    assert report["verdict"] == "pass"
    assert report["gates"][0]["gate_id"] == "g1"
