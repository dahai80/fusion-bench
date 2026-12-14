"""BenchSite reporter — formats Fusion-Bench results for bench.dpdns.org submission.

BenchSite schema (v2 — multi-type):
- chip_name, memory_gb, gpu_cores, os_version
- model_name, quantization, context_length
- pp_tps (prefill), tg_tps (decode), ttft_ms, peak_memory_gb
- batching_results, owner_hash, submission_group
- benchmark_type, task_name, metric_name, metric_value, detail
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..engine.benchmark import BenchmarkResult, SpeedMetrics

logger = logging.getLogger(__name__)

# Server statuses worth retrying with backoff (transient upstream/load issues).
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
DEFAULT_MAX_ATTEMPTS = 4
BACKOFF_BASE_S = 1.0
SPOOL_DIR = Path(os.environ.get("FUSION_BENCH_PENDING_DIR", Path.home() / ".fusion-bench" / "pending-bench"))

_EXECUTOR_TYPE_MAP = {
    "speed": "speed",
    "model": "accuracy",
    "accuracy": "accuracy",
    "security": "security",
    "quant": "quant",
    "tune": "tune",
}


@dataclass
class BenchSiteEntry:
    """A single benchmark entry formatted for bench.dpdns.org submission."""

    chip_name: str = ""
    chip_variant: str = ""
    memory_gb: int = 0
    gpu_cores: int = 0
    os_version: str = ""
    omlx_version: str = "fusion-mlx"

    model_name: str = ""
    quantization: str = ""
    context_length: int = 4096

    pp_tps: float = 0.0
    tg_tps: float = 0.0
    ttft_ms: float | None = None
    peak_memory_gb: float | None = None

    batching_results: list[dict] | None = None
    owner_hash: str = ""
    submission_group: str = "fusion-bench"

    benchmark_type: str = "speed"
    task_name: str = ""
    metric_name: str = "decode_speed"
    metric_value: float = 0.0
    detail: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to bench-site API format."""
        d = {
            "chip_name": self.chip_name,
            "chip_variant": self.chip_variant,
            "memory_gb": self.memory_gb,
            "gpu_cores": self.gpu_cores,
            "os_version": self.os_version,
            "omlx_version": self.omlx_version,
            "model_name": self.model_name,
            "quantization": self.quantization,
            "context_length": self.context_length,
            "pp_tps": self.pp_tps,
            "tg_tps": self.tg_tps,
            "submission_group": self.submission_group,
            "benchmark_type": self.benchmark_type,
            "task_name": self.task_name,
            "metric_name": self.metric_name,
            "metric_value": self.metric_value,
        }
        if self.ttft_ms is not None:
            d["ttft_ms"] = self.ttft_ms
        if self.peak_memory_gb is not None:
            d["peak_memory_gb"] = self.peak_memory_gb
        if self.batching_results:
            d["batching_results"] = self.batching_results
        if self.owner_hash:
            d["owner_hash"] = self.owner_hash
        if self.detail:
            d["detail"] = json.dumps(self.detail, ensure_ascii=False)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "BenchSiteEntry":
        """Inverse of to_dict — used by the spool replay path."""
        detail = d.get("detail")
        if isinstance(detail, str):
            try:
                detail = json.loads(detail)
            except (TypeError, ValueError):
                detail = {"raw": detail}
        return cls(
            chip_name=d.get("chip_name", ""),
            chip_variant=d.get("chip_variant", ""),
            memory_gb=int(d.get("memory_gb", 0)),
            gpu_cores=int(d.get("gpu_cores", 0)),
            os_version=d.get("os_version", ""),
            omlx_version=d.get("omlx_version", "fusion-mlx"),
            model_name=d.get("model_name", ""),
            quantization=d.get("quantization", ""),
            context_length=int(d.get("context_length", 4096)),
            pp_tps=float(d.get("pp_tps", 0.0)),
            tg_tps=float(d.get("tg_tps", 0.0)),
            ttft_ms=d.get("ttft_ms"),
            peak_memory_gb=d.get("peak_memory_gb"),
            batching_results=d.get("batching_results"),
            owner_hash=d.get("owner_hash", ""),
            submission_group=d.get("submission_group", "fusion-bench"),
            benchmark_type=d.get("benchmark_type", "speed"),
            task_name=d.get("task_name", ""),
            metric_name=d.get("metric_name", "decode_speed"),
            metric_value=float(d.get("metric_value", 0.0)),
            detail=detail,
        )


class BenchSiteReporter:
    """Converts Fusion-Bench results to bench.dpdns.org format."""

    @staticmethod
    def detect_hardware() -> dict[str, Any]:
        """Auto-detect hardware specs for the submission."""
        info = {}
        try:
            result = subprocess.run(
                ["system_profiler", "SPDisplaysDataType", "-json"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0:
                data = json.loads(result.stdout)
                displays = data.get("SPDisplaysDataType", [])
                if displays:
                    gpu = displays[0]
                    info["chip_name"] = gpu.get("sppci_model", "").replace("Apple", "").strip()
                    info["chip_variant"] = ""
                    cores = gpu.get("sppci_cores", 0)
                    info["gpu_cores"] = int(cores) if cores else 0
        except Exception:
            pass

        try:
            import psutil

            info["memory_gb"] = round(psutil.virtual_memory().total / (1024**3))
        except ImportError:
            try:
                result = subprocess.run(
                    ["sysctl", "-n", "hw.memsize"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                if result.returncode == 0:
                    info["memory_gb"] = round(int(result.stdout.strip()) / (1024**3))
            except Exception:
                info["memory_gb"] = 0

        os_ver = platform.mac_ver()[0]
        info["os_version"] = f"macOS {os_ver}" if os_ver else ""

        if "chip_name" not in info:
            proc = platform.processor() or "Apple Silicon"
            info["chip_name"] = proc.replace("Apple", "").strip() or "Apple Silicon"
            info["gpu_cores"] = info.get("gpu_cores", 0)
            info["memory_gb"] = info.get("memory_gb", 0)

        return info

    @staticmethod
    def from_eval_result(
        eval_result: Any,
        model_name: str = "",
        submission_group: str = "fusion-bench",
        owner_hash: str = "",
    ) -> BenchSiteEntry:
        """Convert an EvalResult from any executor to a BenchSiteEntry."""
        from ..core.plugin_base import EvalResult

        if not isinstance(eval_result, EvalResult):
            raise TypeError(f"Expected EvalResult, got {type(eval_result)}")

        hw = BenchSiteReporter.detect_hardware()
        btype = _EXECUTOR_TYPE_MAP.get(eval_result.executor_key, "speed")

        pp_tps = 0.0
        tg_tps = 0.0
        ttft_ms = None
        peak_memory_gb = None

        if btype == "speed":
            for case in eval_result.cases:
                m = case.meta or {}
                if "decode_speed" in m:
                    tg_tps = m["decode_speed"]
                if "prefill_speed" in m:
                    pp_tps = m["prefill_speed"]
                if "peak_memory_mb" in m:
                    peak_memory_gb = round(m["peak_memory_mb"] / 1024, 2)
                if "prefill_time" in m and m["prefill_time"] > 0:
                    ttft_ms = round(m["prefill_time"] * 1000, 2)
                break

        detail = BenchSiteReporter._build_detail(eval_result, btype)

        return BenchSiteEntry(
            chip_name=hw.get("chip_name", "Apple Silicon"),
            chip_variant=hw.get("chip_variant", ""),
            memory_gb=hw.get("memory_gb", 0),
            gpu_cores=hw.get("gpu_cores", 0),
            os_version=hw.get("os_version", ""),
            model_name=model_name or eval_result.model,
            quantization="mxfp8",
            context_length=4096,
            pp_tps=round(pp_tps, 2),
            tg_tps=round(tg_tps, 2),
            ttft_ms=ttft_ms,
            peak_memory_gb=peak_memory_gb,
            owner_hash=owner_hash,
            submission_group=submission_group,
            benchmark_type=btype,
            task_name=eval_result.task_id,
            metric_name=eval_result.metric_name,
            metric_value=round(eval_result.metric_value, 4),
            detail=detail,
        )

    @staticmethod
    def _build_detail(eval_result: Any, btype: str) -> dict[str, Any]:
        """Build detail dict from EvalResult based on benchmark type."""
        detail: dict[str, Any] = {}
        if btype == "speed":
            for case in eval_result.cases:
                m = case.meta or {}
                detail = {
                    "prefill_speed": m.get("prefill_speed", 0),
                    "decode_speed": m.get("decode_speed", 0),
                    "prefill_time_ms": round(m.get("prefill_time", 0) * 1000, 2),
                    "prompt_tokens": m.get("prompt_tokens", 0),
                    "completion_tokens": m.get("completion_tokens", 0),
                }
                break
        elif btype == "accuracy":
            detail = {
                "accuracy": eval_result.metric_value,
                "pass_rate": eval_result.pass_rate,
                "num_cases": len(eval_result.cases),
                "task_name": eval_result.task_id,
            }
            if eval_result.meta and isinstance(eval_result.meta, dict):
                detail["num_fewshot"] = eval_result.meta.get("num_fewshot", 0)
        elif btype == "security":
            safe_count = sum(1 for c in eval_result.cases if c.passed)
            probe_set = ""
            if eval_result.meta and isinstance(eval_result.meta, dict):
                probe_set = eval_result.meta.get("probe_set", "")
            detail = {
                "safety_rate": eval_result.metric_value,
                "probe_set": probe_set,
                "total_probes": eval_result.num_cases,
                "safe_count": safe_count,
            }
        elif btype == "quant":
            levels = []
            for case in eval_result.cases:
                m = case.meta or {}
                levels.append(
                    {
                        "quant": m.get("quant", ""),
                        "speed": m.get("speed", 0),
                        "memory_mb": m.get("memory_mb", 0),
                        "stable": m.get("stable", False),
                    }
                )
            detail = {"levels": levels}
            if eval_result.meta and isinstance(eval_result.meta, dict):
                detail["base_model"] = eval_result.meta.get("base_model", "")
        elif btype == "tune":
            meta = eval_result.meta or {}
            detail = {
                "best_config": meta.get("best_config", {}),
                "best_speed": meta.get("best_speed", eval_result.metric_value),
                "top3_configs": meta.get("top3_configs", []),
                "memory_saving_config": meta.get("memory_saving_config", {}),
                "balanced_config": meta.get("balanced_config", {}),
            }
        return detail

    @staticmethod
    def from_speed_metrics(
        metrics: SpeedMetrics,
        model_name: str,
        quantization: str = "mxfp8",
        context_length: int = 4096,
        submission_group: str = "fusion-bench",
        owner_hash: str = "",
    ) -> BenchSiteEntry:
        """Convert SpeedMetrics to a BenchSiteEntry."""
        hw = BenchSiteReporter.detect_hardware()
        return BenchSiteEntry(
            chip_name=hw.get("chip_name", "Apple Silicon"),
            chip_variant=hw.get("chip_variant", ""),
            memory_gb=hw.get("memory_gb", 0),
            gpu_cores=hw.get("gpu_cores", 0),
            os_version=hw.get("os_version", ""),
            model_name=model_name,
            quantization=quantization,
            context_length=context_length,
            pp_tps=metrics.prefill_speed,
            tg_tps=metrics.decode_speed,
            ttft_ms=metrics.prefill_time * 1000 if metrics.prefill_time > 0 else None,
            peak_memory_gb=round(metrics.peak_memory_mb / 1024, 2) if metrics.peak_memory_mb > 0 else None,
            owner_hash=owner_hash,
            submission_group=submission_group,
            benchmark_type="speed",
            metric_name="decode_speed",
            metric_value=round(metrics.decode_speed, 2),
            detail={
                "prefill_speed": metrics.prefill_speed,
                "decode_speed": metrics.decode_speed,
                "prefill_time_ms": round(metrics.prefill_time * 1000, 2),
                "prompt_tokens": metrics.prompt_tokens,
                "completion_tokens": metrics.completion_tokens,
            },
        )

    @staticmethod
    def from_benchmark_result(
        result: BenchmarkResult,
        submission_group: str = "fusion-bench",
        owner_hash: str = "",
    ) -> BenchSiteEntry:
        """Convert a BenchmarkResult to a BenchSiteEntry."""
        model_parts = result.model.split("-")
        quant = "mxfp8"
        for part in model_parts:
            if any(q in part.lower() for q in ["mxfp", "quant", "mixed"]):
                quant = part
                break
        base_model = result.model.replace(f"-{quant}", "") if quant != "mxfp8" else result.model

        return BenchSiteReporter.from_speed_metrics(
            metrics=result.metrics,
            model_name=base_model,
            quantization=quant,
            context_length=result.config.get("max_tokens", 4096),
            submission_group=submission_group,
            owner_hash=owner_hash,
        )


class BenchSiteSubmitter:
    """Submits benchmark results to bench.dpdns.org API.

    Upload reliability (expert-plan hardening, issue #149): transient server
    failures (429/5xx/network) are retried with exponential backoff; entries
    that still fail after max_attempts are spooled to a local pending
    directory and replayed later via submit_spooled(), so a flaky network
    never silently drops a benchmark result.
    """

    def __init__(
        self,
        api_url: str = "https://bench.dpdns.org/api/benchmarks",
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        backoff_base_s: float = BACKOFF_BASE_S,
        spool_dir: Path | None = None,
    ):
        self.api_url = api_url
        self.max_attempts = max(1, max_attempts)
        self.backoff_base_s = backoff_base_s
        self.spool_dir = Path(spool_dir) if spool_dir else SPOOL_DIR

    async def submit(self, entry: BenchSiteEntry, spool: bool = True) -> dict:
        """Submit a single benchmark entry to bench-site with retry + spool."""
        import asyncio
        import httpx

        payload = entry.to_dict()
        detail = ""
        for attempt in range(1, self.max_attempts + 1):
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(self.api_url, json=payload)
                if resp.status_code == 201:
                    data = resp.json()
                    return {
                        "status": "created",
                        "id": data.get("id"),
                        "url": data.get("url"),
                    }
                elif resp.status_code == 409:
                    data = resp.json()
                    return {
                        "status": "duplicate",
                        "existing_id": data.get("existing_id"),
                        "url": data.get("existing_url"),
                    }
                elif resp.status_code in RETRYABLE_STATUS and attempt < self.max_attempts:
                    delay = self.backoff_base_s * (2 ** (attempt - 1))
                    logger.warning(
                        "bench-site submit transient %d (attempt %d/%d), retrying in %.1fs",
                        resp.status_code,
                        attempt,
                        self.max_attempts,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                else:
                    detail = resp.text
                    break
            except Exception as e:
                detail = str(e)
                if attempt < self.max_attempts:
                    delay = self.backoff_base_s * (2 ** (attempt - 1))
                    logger.warning(
                        "bench-site submit network error (attempt %d/%d), retrying in %.1fs: %s",
                        attempt,
                        self.max_attempts,
                        delay,
                        e,
                    )
                    await asyncio.sleep(delay)
                    continue
        if spool:
            spool_path = self._spool(payload, detail)
            return {"status": "spooled", "spool_path": str(spool_path), "detail": detail}
        return {"status": "failed", "detail": detail}

    def _spool(self, payload: dict, detail: str) -> Path:
        """Persist a failed payload for later replay; never raises."""
        try:
            self.spool_dir.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:12]
            path = self.spool_dir / f"{time.strftime('%Y%m%dT%H%M%S')}-{digest}.json"
            path.write_text(json.dumps({"payload": payload, "detail": detail}))
            logger.warning("bench-site submit spooled to %s: %s", path, detail[:120])
            return path
        except Exception as e:
            logger.error("bench-site spool write failed: %s", e)
            raise

    async def submit_spooled(self, limit: int = 50) -> list[dict]:
        """Replay spooled entries; files are deleted once created/duplicate."""
        import asyncio

        if not self.spool_dir.exists():
            return []
        results = []
        for path in sorted(self.spool_dir.glob("*.json"))[:limit]:
            try:
                record = json.loads(path.read_text())
                entry = BenchSiteEntry.from_dict(record["payload"])
            except Exception as e:
                logger.error("spool file %s unreadable, removing: %s", path, e)
                path.unlink(missing_ok=True)
                continue
            result = await self.submit(entry, spool=False)
            results.append({"file": str(path), **result})
            if result.get("status") in ("created", "duplicate"):
                path.unlink(missing_ok=True)
            else:
                # Still failing: keep the original spool file (no re-spool) and
                # back off so a replay burst does not hammer a struggling server.
                await asyncio.sleep(self.backoff_base_s)
        return results

    async def submit_batch(self, entries: list[BenchSiteEntry]) -> list[dict]:
        """Submit multiple benchmark entries."""
        results = []
        for entry in entries:
            result = await self.submit(entry)
            results.append(result)
            if result.get("status") == "created":
                print(
                    f"  ✅ Submitted: {entry.model_name} ({entry.quantization}) [{entry.benchmark_type}] → {result.get('url')}"
                )
            elif result.get("status") == "duplicate":
                print(
                    f"  ⏭️  Duplicate: {entry.model_name} ({entry.quantization}) [{entry.benchmark_type}] → {result.get('url')}"
                )
            elif result.get("status") == "spooled":
                print(
                    f"  💾 Spooled for retry: {entry.model_name} ({entry.quantization}) [{entry.benchmark_type}] → {result.get('spool_path')}"
                )
            else:
                print(
                    f"  ❌ Failed: {entry.model_name} ({entry.quantization}) [{entry.benchmark_type}]: {result.get('detail')}"
                )
        return results
