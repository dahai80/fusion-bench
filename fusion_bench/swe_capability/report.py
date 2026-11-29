"""Public code-capability report build/render/verify (issue #74).

Same contract as the durability report (#70): every number comes from real
docker episodes; the resolution rate publishes only above the sufficiency
floor and renders as "insufficient" otherwise — never estimated.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

VERIFY_TOLERANCE = 1e-9
MIN_EPISODES = 5


def compute_metrics(episodes: list[dict]) -> dict:
    """resolved_rate over episode rows; per-language rollups inherit the floor."""
    total = len(episodes)
    resolved = sum(1 for e in episodes if e.get("resolved") is True)
    rate = {
        "value": resolved / total if total >= MIN_EPISODES else None,
        "num": resolved,
        "den": total,
        "sufficient": total >= MIN_EPISODES,
    }
    per_language = {}
    for lang in sorted({e.get("lang", "unknown") for e in episodes}):
        rows = [e for e in episodes if e.get("lang") == lang]
        ok = sum(1 for e in rows if e.get("resolved") is True)
        per_language[lang] = {
            "value": ok / len(rows) if len(rows) >= MIN_EPISODES else None,
            "num": ok,
            "den": len(rows),
            "sufficient": len(rows) >= MIN_EPISODES,
        }
    return {"resolved_rate": rate, "per_language": per_language}


def build_report(episodes: list[dict], config: dict) -> dict:
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "spec": "docs/swe-capability-spec-74.md",
        "issue": "dahai80/fusion-bench#74 (metric matrix M1, public code capability)",
        "config": {
            "model": config.get("model", ""),
            "harness": config.get("harness", "https://github.com/multi-swe-bench/multi-swe-bench"),
            "subset_id": config.get("subset_id", ""),
            "subset_path": config.get("subset_path", ""),
            "base_url": config.get("base_url", ""),
            "fusion_bench_version": config.get("fusion_bench_version", ""),
        },
        "metrics": compute_metrics(episodes),
    }


def render_markdown(report: dict) -> str:
    m = report["metrics"]
    cfg = report["config"]
    generated_date = str(report["generated_at"])[:10]
    lines = [
        "---",
        "doc_id: fusion-bench/swe-capability-report",
        "product: fusion-bench",
        "class: platform",
        "entry: service",
        "doc_type: guide",
        'title: { zh: "公共代码能力基准报告", en: "Public Code Capability Report" }',
        "audience: engineer",
        "status: draft",
        "version: 1",
        f"updated: {generated_date}",
        'owner: "@dahai"',
        "source_of_truth:",
        "  - bench/swe-capability/swe-capability-report.json",
        "  - fusion_bench/swe_capability/report.py",
        "---",
        "",
        "# Public code capability report (M1, issue #74)",
        "",
        f"Generated: {report['generated_at']}",
        "",
        f"Model: `{cfg['model'] or 'n/a'}` — harness: {cfg['harness']} — subset: {cfg['subset_id'] or 'n/a'}. "
        "All numbers come from real docker episodes run by the official Multi-SWE-bench harness; "
        "`insufficient` marks metrics whose episode count is below the published sufficiency "
        "floor — never estimated.",
        "",
        "| metric | value | num/den | status |",
        "|---|---|---|---|",
    ]
    rate = m["resolved_rate"]
    value = rate["value"] if rate["value"] is not None else "n/a"
    status = "ok" if rate["sufficient"] else "insufficient"
    lines.append(f"| resolved_rate | {value} | {rate['num']}/{rate['den']} | {status} |")
    for lang, met in m["per_language"].items():
        lvalue = met["value"] if met["value"] is not None else "n/a"
        lstatus = "ok" if met["sufficient"] else "insufficient"
        lines.append(f"| resolved_rate[{lang}] | {lvalue} | {met['num']}/{met['den']} | {lstatus} |")
    lines.append("")
    lines.append("Metric definition and sufficiency floor: docs/swe-capability-spec-74.md.")
    lines.append(
        "Recompute: `fusion-bench swe-capability verify --episodes <episodes.jsonl> --report <this file's json>`."
    )
    return "\n".join(lines)


def verify_report(episodes: list[dict], report: dict, tolerance: float = VERIFY_TOLERANCE) -> tuple[bool, list[str]]:
    """Independent recomputation gate: recompute resolved_rate from the episode
    rows and diff against the report."""
    recomputed = compute_metrics(episodes)
    drifts = []
    for field in ("value", "num", "den", "sufficient"):
        want, got = report["metrics"]["resolved_rate"].get(field), recomputed["resolved_rate"].get(field)
        if isinstance(want, float) and isinstance(got, float):
            if abs(want - got) > tolerance:
                drifts.append(f"resolved_rate.{field}: report={want} recomputed={got}")
        elif want != got:
            drifts.append(f"resolved_rate.{field}: report={want} recomputed={got}")
    if report["metrics"].get("per_language") != recomputed["per_language"]:
        drifts.append(
            f"per_language: report={report['metrics'].get('per_language')} recomputed={recomputed['per_language']}"
        )
    logger.info("swe-capability verify: %s (%d drift(s))", "pass" if not drifts else "FAIL", len(drifts))
    return not drifts, drifts


def write_report(report: dict, out_dir: Path) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "swe-capability-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out_dir / "swe-capability-report.md").write_text(render_markdown(report) + "\n", encoding="utf-8")
    logger.info("swe-capability report written to %s", out_dir)
