"""Tests for Fusion-Bench bench-site integration."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fusion_bench.engine.benchmark import BenchmarkResult, SpeedMetrics
from fusion_bench.reporter.bench_site import (
    BenchSiteEntry,
    BenchSiteReporter,
    BenchSiteSubmitter,
)


class TestBenchSiteEntry:
    def test_defaults(self):
        e = BenchSiteEntry()
        assert e.chip_name == ""
        assert e.submission_group == "fusion-bench"

    def test_to_dict_minimal(self):
        e = BenchSiteEntry(
            chip_name="M5 Max",
            memory_gb=128,
            gpu_cores=40,
            model_name="qwen3.5-9b",
            quantization="mxfp8",
            context_length=4096,
            pp_tps=500.0,
            tg_tps=25.0,
        )
        d = e.to_dict()
        assert d["chip_name"] == "M5 Max"
        assert d["pp_tps"] == 500.0
        assert d["tg_tps"] == 25.0
        assert "ttft_ms" not in d  # None values are excluded

    def test_to_dict_full(self):
        e = BenchSiteEntry(
            chip_name="M5 Max",
            memory_gb=128,
            gpu_cores=40,
            model_name="qwen3.5-9b",
            quantization="mxfp4",
            context_length=8192,
            pp_tps=800.0,
            tg_tps=35.0,
            ttft_ms=50.0,
            peak_memory_gb=12.5,
            owner_hash="abc123",
        )
        d = e.to_dict()
        assert d["ttft_ms"] == 50.0
        assert d["peak_memory_gb"] == 12.5
        assert d["owner_hash"] == "abc123"


class TestBenchSiteReporter:
    def test_detect_hardware(self):
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"SPDisplaysDataType": [{"sppci_model": "Apple M2 Pro", "sppci_cores": 16}]})
        with (
            patch("fusion_bench.reporter.bench_site.subprocess.run", return_value=mock_result),
            patch("fusion_bench.reporter.bench_site.platform") as mock_plat,
        ):
            mock_plat.mac_ver.return_value = ("14.0", "", "")
            info = BenchSiteReporter.detect_hardware()
        assert "chip_name" in info
        assert "memory_gb" in info
        assert "gpu_cores" in info

    def test_from_speed_metrics(self):
        metrics = SpeedMetrics(
            prefill_speed=500.0,
            decode_speed=25.0,
            prefill_time=0.1,
            peak_memory_mb=4096,
        )
        entry = BenchSiteReporter.from_speed_metrics(
            metrics=metrics,
            model_name="qwen3.5-9b",
            quantization="mxfp4",
            context_length=8192,
        )
        assert entry.model_name == "qwen3.5-9b"
        assert entry.quantization == "mxfp4"
        assert entry.tg_tps == 25.0
        assert entry.pp_tps == 500.0
        assert entry.peak_memory_gb == 4.0  # 4096 MB / 1024

    def test_from_speed_metrics_zero_memory(self):
        metrics = SpeedMetrics(decode_speed=20.0, peak_memory_mb=0)
        entry = BenchSiteReporter.from_speed_metrics(
            metrics=metrics,
            model_name="test",
        )
        assert entry.peak_memory_gb is None

    def test_from_benchmark_result(self):
        result = BenchmarkResult(
            model="qwen3.5-9b-mxfp4",
            config={"max_tokens": 8192},
            metrics=SpeedMetrics(decode_speed=30.0, prefill_speed=600.0, peak_memory_mb=8192),
        )
        entry = BenchSiteReporter.from_benchmark_result(result)
        assert entry.quantization == "mxfp4"
        assert entry.model_name == "qwen3.5-9b"
        assert entry.context_length == 8192


class TestBenchSiteSubmitter:
    @pytest.mark.asyncio
    async def test_submit_success(self):
        submitter = BenchSiteSubmitter(api_url="http://localhost:19999/api/benchmarks")
        entry = BenchSiteEntry(
            chip_name="M5",
            memory_gb=64,
            gpu_cores=32,
            model_name="test",
            quantization="mxfp8",
            context_length=4096,
            pp_tps=100.0,
            tg_tps=10.0,
        )
        with patch("httpx.AsyncClient.post", new=AsyncMock()) as mock_post:
            mock_resp = MagicMock()
            mock_resp.status_code = 201
            mock_resp.json.return_value = {
                "id": 123,
                "url": "http://bench.dpdns.org/benchmarks/123",
            }
            mock_post.return_value = mock_resp
            result = await submitter.submit(entry)
            assert result["status"] == "created"
            assert result["id"] == 123

    @pytest.mark.asyncio
    async def test_submit_duplicate(self):
        submitter = BenchSiteSubmitter(api_url="http://localhost:19999/api/benchmarks")
        entry = BenchSiteEntry(
            chip_name="M5",
            memory_gb=64,
            gpu_cores=32,
            model_name="test",
            quantization="mxfp8",
            context_length=4096,
            pp_tps=100.0,
            tg_tps=10.0,
        )
        with patch("httpx.AsyncClient.post", new=AsyncMock()) as mock_post:
            mock_resp = MagicMock()
            mock_resp.status_code = 409
            mock_resp.json.return_value = {
                "existing_id": 456,
                "existing_url": "http://bench.dpdns.org/benchmarks/456",
            }
            mock_post.return_value = mock_resp
            result = await submitter.submit(entry)
            assert result["status"] == "duplicate"
            assert result["existing_id"] == 456

    @pytest.mark.asyncio
    async def test_submit_error(self, tmp_path):
        submitter = BenchSiteSubmitter(
            api_url="http://localhost:19999/api/benchmarks",
            max_attempts=2,
            backoff_base_s=0.0,
            spool_dir=tmp_path / "spool",
        )
        entry = BenchSiteEntry(
            chip_name="M5",
            memory_gb=64,
            gpu_cores=32,
            model_name="test",
            quantization="mxfp8",
            context_length=4096,
            pp_tps=100.0,
            tg_tps=10.0,
        )
        with patch("httpx.AsyncClient.post", new=AsyncMock()) as mock_post:
            mock_post.side_effect = RuntimeError("connection failed")
            result = await submitter.submit(entry)
            assert result["status"] == "spooled"
            assert "connection failed" in result["detail"]

    @pytest.mark.asyncio
    async def test_submit_batch(self):
        submitter = BenchSiteSubmitter(api_url="http://localhost:19999/api/benchmarks")
        entries = [
            BenchSiteEntry(
                chip_name="M5",
                memory_gb=64,
                gpu_cores=32,
                model_name="m1",
                quantization="mxfp8",
                context_length=4096,
                pp_tps=100.0,
                tg_tps=10.0,
            ),
            BenchSiteEntry(
                chip_name="M5",
                memory_gb=64,
                gpu_cores=32,
                model_name="m2",
                quantization="mxfp4",
                context_length=4096,
                pp_tps=200.0,
                tg_tps=20.0,
            ),
        ]
        with patch("httpx.AsyncClient.post", new=AsyncMock()) as mock_post:
            mock_resp = MagicMock()
            mock_resp.status_code = 201
            mock_resp.json.return_value = {
                "id": 789,
                "url": "http://bench.dpdns.org/benchmarks/789",
            }
            mock_post.return_value = mock_resp
            results = await submitter.submit_batch(entries)
            assert len(results) == 2
            assert results[0]["status"] == "created"


def _make_entry(**kw) -> BenchSiteEntry:
    defaults = dict(
        chip_name="M5",
        memory_gb=64,
        gpu_cores=32,
        model_name="test",
        quantization="mxfp8",
        context_length=4096,
        pp_tps=100.0,
        tg_tps=10.0,
        detail={"power_state": "ac"},
    )
    defaults.update(kw)
    return BenchSiteEntry(**defaults)


def _resp(status: int, body: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = body or {}
    resp.text = json.dumps(body or {})
    return resp


class TestSubmitRetryAndSpool:
    async def test_retry_on_transient_then_created(self, tmp_path):
        submitter = BenchSiteSubmitter(
            api_url="http://localhost:19999/api/benchmarks",
            backoff_base_s=0.0,
            spool_dir=tmp_path / "spool",
        )
        responses = [_resp(503), _resp(429), _resp(201, {"id": 7, "url": "u"})]
        with patch("httpx.AsyncClient.post", new=AsyncMock(side_effect=responses)) as mock_post:
            result = await submitter.submit(_make_entry())
        assert result["status"] == "created"
        assert result["id"] == 7
        assert mock_post.await_count == 3

    async def test_spool_after_persistent_transient(self, tmp_path):
        spool_dir = tmp_path / "spool"
        submitter = BenchSiteSubmitter(
            api_url="http://localhost:19999/api/benchmarks",
            max_attempts=2,
            backoff_base_s=0.0,
            spool_dir=spool_dir,
        )
        with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=_resp(503))):
            result = await submitter.submit(_make_entry())
        assert result["status"] == "spooled"
        files = list(spool_dir.glob("*.json"))
        assert len(files) == 1
        record = json.loads(files[0].read_text())
        assert record["payload"]["model_name"] == "test"
        assert record["payload"]["detail"]  # detail serialized as JSON string

    async def test_no_retry_on_client_error(self, tmp_path):
        spool_dir = tmp_path / "spool"
        submitter = BenchSiteSubmitter(
            api_url="http://localhost:19999/api/benchmarks",
            backoff_base_s=0.0,
            spool_dir=spool_dir,
        )
        with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=_resp(400))) as mock_post:
            result = await submitter.submit(_make_entry())
        assert mock_post.await_count == 1
        assert result["status"] == "spooled"  # 400 is a real failure → spooled too

    async def test_spooled_replay_deletes_on_success(self, tmp_path):
        spool_dir = tmp_path / "spool"
        submitter = BenchSiteSubmitter(
            api_url="http://localhost:19999/api/benchmarks",
            backoff_base_s=0.0,
            spool_dir=spool_dir,
        )
        with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=_resp(503))):
            await submitter.submit(_make_entry())
        files = list(spool_dir.glob("*.json"))
        assert len(files) == 1
        with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=_resp(201, {"id": 9, "url": "u"}))):
            results = await submitter.submit_spooled()
        assert results[0]["status"] == "created"
        assert list(spool_dir.glob("*.json")) == []

    async def test_replay_keeps_still_failing(self, tmp_path):
        spool_dir = tmp_path / "spool"
        submitter = BenchSiteSubmitter(
            api_url="http://localhost:19999/api/benchmarks",
            backoff_base_s=0.0,
            spool_dir=spool_dir,
        )
        with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=_resp(503))):
            await submitter.submit(_make_entry())
        with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=_resp(503))):
            results = await submitter.submit_spooled()
        assert results[0]["status"] == "failed"
        assert len(list(spool_dir.glob("*.json"))) == 1

    async def test_unreadable_spool_file_removed(self, tmp_path):
        spool_dir = tmp_path / "spool"
        spool_dir.mkdir()
        bad = spool_dir / "broken.json"
        bad.write_text("{not json")
        submitter = BenchSiteSubmitter(
            api_url="http://localhost:19999/api/benchmarks",
            backoff_base_s=0.0,
            spool_dir=spool_dir,
        )
        results = await submitter.submit_spooled()
        assert results == []
        assert not bad.exists()

    async def test_entry_roundtrip(self):
        entry = _make_entry(
            chip_variant="ultra",
            ttft_ms=42.5,
            peak_memory_gb=7.1,
            owner_hash="abc123",
            batching_results=[{"run": 1}],
        )
        assert BenchSiteEntry.from_dict(entry.to_dict()) == entry
        assert BenchSiteEntry.from_dict({}) == BenchSiteEntry()
