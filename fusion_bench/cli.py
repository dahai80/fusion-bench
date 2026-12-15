"""Fusion-Bench CLI v2 — plugin-based benchmarking with quality gates.

Usage:
    fusion-bench list-tasks                   # List available tasks
    fusion-bench list-suites                  # List benchmark suites
    fusion-bench list-executors               # List registered executors
    fusion-bench run mmlu --model qwen3.5-9b  # Run a single task
    fusion-bench suite l1-quick --model ...   # Run a suite with quality gates
    fusion-bench speed --model qwen3.5-9b     # Speed benchmark
    fusion-bench tune --model qwen3.5-9b      # Auto-tune parameters
    fusion-bench quant --model qwen3.5-9b     # Quantization comparison
    fusion-bench security --model qwen3.5-9b  # Security probes
    fusion-bench gates                        # Show quality gate thresholds
    fusion-bench traces                       # Query trace store
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from .cache import BenchmarkCache
from .engine.benchmark import BenchmarkRunner
from .engine.task_runner import TASKS_DIR_HINT, LMEvalTaskRunner, TasksDirMissingError
from .optimizer.tuner import ParameterTuner

logger = logging.getLogger(__name__)


def _bootstrap():
    """Register all plugins and load defaults."""
    from .executors import register_all

    register_all()


def main():
    _bootstrap()

    parser = argparse.ArgumentParser(
        description="Fusion-Bench — MLX model benchmarking and auto-tuning",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--mlx-url",
        default="http://localhost:11432/v1",
        help="fusion-mlx API URL (default: http://localhost:11432/v1)",
    )
    parser.add_argument("--model", default="qwen3.5-9b", help="Model name (default: qwen3.5-9b)")

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # list-tasks
    list_parser = subparsers.add_parser("list-tasks", help="List available evaluation tasks")
    list_parser.add_argument("--pattern", default="", help="Filter tasks by pattern")
    list_parser.add_argument("--tasks-dir", default="", help="lm-evaluation-harness tasks dir")

    # list-suites
    subparsers.add_parser("list-suites", help="List available benchmark suites")

    # watermark
    wm_parser = subparsers.add_parser("watermark", help="Show public benchmark watermarks")
    wm_parser.add_argument("benchmark", nargs="?", default="", help="Benchmark id filter (e.g. swe-bench-verified)")
    wm_parser.add_argument("--score", type=float, default=None, help="Internal score to compare (0..1)")
    wm_parser.add_argument("--model", default="", help="Model name filter for model-level rows")

    # list-executors
    subparsers.add_parser("list-executors", help="List registered executor plugins")

    # run
    run_parser = subparsers.add_parser("run", help="Run a benchmark task")
    run_parser.add_argument(
        "task", help="Task name (e.g., mmlu, gsm8k) or 'bnup'/'laya'/'arabic' for BNUP/Laya/Arabic suite"
    )
    run_parser.add_argument("--max-samples", type=int, default=0, help="Max samples to evaluate")
    run_parser.add_argument("--output", default="", help="Output file path (JSON)")
    run_parser.add_argument("--no-cache", action="store_true", help="Disable result cache")
    run_parser.add_argument("--cache-ttl", type=int, default=0, help="Cache TTL seconds (0=forever)")
    run_parser.add_argument(
        "--executor", default="", help="Executor key (e.g., bnup, laya, arabic). Empty = auto by task"
    )
    run_parser.add_argument(
        "--testset", default="", help="Path to testset JSON or dir (for --executor bnup/laya/arabic)"
    )
    run_parser.add_argument("--tasks-dir", default="", help="lm-evaluation-harness tasks dir")
    run_parser.add_argument(
        "--direct-mlx",
        action="store_true",
        help="Bypass the gateway and hit fusion-mlx directly (raw-engine latency; default routes through the gateway)",
    )

    # suite (NEW)
    suite_parser = subparsers.add_parser("suite", help="Run a benchmark suite with quality gates")
    suite_parser.add_argument("suite_name", help="Suite name (e.g., l1-quick, l1-full, l3-security)")
    suite_parser.add_argument("--level", default="L1", help="Evaluation level (L1/L2/L3/L4)")
    suite_parser.add_argument(
        "--tier",
        default="experimental",
        choices=["experimental", "business", "production"],
        help="Quality gate tier",
    )
    suite_parser.add_argument("--output", default="", help="Output file path (JSON)")
    suite_parser.add_argument("--no-cache", action="store_true", help="Disable result cache")
    suite_parser.add_argument("--cache-ttl", type=int, default=0, help="Cache TTL seconds (0=forever)")
    suite_parser.add_argument(
        "--require-quality",
        action="store_true",
        help="Fail (exit 1) if zero lm-eval quality tasks ran successfully",
    )
    speed_parser = subparsers.add_parser("speed", help="Benchmark model speed")
    speed_parser.add_argument("--runs", type=int, default=3, help="Number of runs")
    speed_parser.add_argument("--output", default="", help="Output file path (JSON)")

    # profile (#40)
    profile_parser = subparsers.add_parser("profile", help="Profile inference (unified JSON metrics)")
    profile_parser.add_argument("--runs", type=int, default=3, help="Number of runs")
    profile_parser.add_argument("--max-tokens", type=int, default=128, help="Max tokens per run")
    profile_parser.add_argument(
        "--enable-full-profile",
        action="store_true",
        help="Full per-token trace (ITL p50/p99). Real overhead — keep off in CI.",
    )
    profile_parser.add_argument("--output", default="", help="Output file path (JSON)")

    # sps (#43) — speculative decoding budget tuning
    sps_parser = subparsers.add_parser("sps", help="SPS speculative-decoding budget tuning")
    sps_sub = sps_parser.add_subparsers(dest="sps_command", required=True)
    sps_tune = sps_sub.add_parser("tune", help="Run the width x batch-size sweep, emit sps.json")
    sps_tune.add_argument(
        "--prefixes", required=True, help="JSONL prefix file ({'prompt': ..., 'sampling_params': {}})"
    )
    sps_tune.add_argument("--widths", default="1,2,4", help="Comma-separated draft widths (engine accepts 1-4)")
    sps_tune.add_argument("--batch-sizes", default="1", help="Comma-separated batch sizes")
    sps_tune.add_argument("--repeats", type=int, default=3, help="Timed repeats per candidate")
    sps_tune.add_argument("--max-tokens", type=int, default=128, help="Max tokens per request")
    sps_tune.add_argument("--output", default="sps.json", help="Profile output path")
    sps_tune.add_argument(
        "--submit",
        action="store_true",
        help="Also submit the sweep table to the bench-site DB (bench.dpdns.org)",
    )
    sps_submit = sps_sub.add_parser("submit", help="Submit an existing sps.json to the bench-site DB")
    sps_submit.add_argument("--profile", required=True, help="Path to sps.json")
    sps_check = sps_sub.add_parser("check", help="Flag a stored profile as stale/fresh")
    sps_check.add_argument("--profile", required=True, help="Path to sps.json")
    sps_check.add_argument("--prefixes", default="", help="Prefix file to re-digest for workload comparison")

    # dual-control (#51) — agent + simulated user on shared world state
    dc_parser = subparsers.add_parser("dual-control", help="Dual-control agent eval (tau2-bench method, issue #51)")
    dc_parser.add_argument("--model", required=True, help="Model name served by fusion-mlx")
    dc_parser.add_argument("--seeds", default="1,2,3", help="Comma-separated task seeds")
    dc_parser.add_argument("--n-req", type=int, default=1, help="Requirements per task (1-3)")
    dc_parser.add_argument("--max-turns", type=int, default=12, help="Max episode turns")
    dc_parser.add_argument("--llm-user", action="store_true", help="LLM plays the user (scripted user is default)")
    dc_parser.add_argument(
        "--mlx-url",
        default="http://127.0.0.1:11434/v1",
        help="fusion-mlx API URL (direct; gateway cache corrupts benches)",
    )
    dc_parser.add_argument("--output", default="", help="Write the suite report JSON to this path")
    dc_parser.set_defaults(func=lambda a: None)

    # harness-bench (#48) — same-model harness comparison
    hb_parser = subparsers.add_parser(
        "harness-bench", help="Same-model harness comparison (mini-swe vs fusion-harness)"
    )
    hb_parser.add_argument("--model", required=True, help="Model name served by fusion-mlx")
    hb_parser.add_argument("--tasks", default="", help="Comma-separated task ids (default: all builtin tasks)")
    hb_parser.add_argument("--harnesses", default="mini-swe,fusion-harness", help="Comma-separated harnesses")
    hb_parser.add_argument("--runs", type=int, default=1, help="Runs per task x harness cell")
    hb_parser.add_argument("--abba", action="store_true", help="Two-harness A/B/B/A order per task; mark warmup runs")
    hb_parser.add_argument("--max-steps", type=int, default=8, help="Max agent loop steps per run")
    hb_parser.add_argument("--budget-tokens", type=int, default=100000, help="fusion-harness per-run token budget")
    hb_parser.add_argument("--price-in-per-m", type=float, default=0.0, help="Cost per million input tokens (USD)")
    hb_parser.add_argument("--price-out-per-m", type=float, default=0.0, help="Cost per million output tokens (USD)")
    hb_parser.add_argument(
        "--out", default="", help="Output directory (default: benchmarks/results/harness-comparison)"
    )

    # compare-suite (#53) — shared-task comparison vs agent frameworks
    cs_parser = subparsers.add_parser(
        "compare-suite", help="Shared-task comparison vs agent frameworks (langgraph arm; issue #53)"
    )
    cs_parser.add_argument(
        "--metrics",
        default="completion,tokens,hitl,compaction,dag,simplicity,adversarial",
        help="Comma-separated metrics to run",
    )
    cs_parser.add_argument("--model", default="mlx-community--Qwen3.5-4B-MLX-4bit", help="Pinned model name")
    cs_parser.add_argument(
        "--mlx-url",
        default="http://127.0.0.1:11434/v1",
        help="fusion-mlx API URL (direct; gateway cache corrupts benches)",
    )
    cs_parser.add_argument("--smoke", action="store_true", help="Smoke subset: 1 task, 1 rival")
    cs_parser.add_argument("--out", default="", help="Output directory (default: benchmarks/results/compare-suite)")
    cs_parser.set_defaults(func=lambda a: None)

    # office-bench (#56) — FusionOffice-Bench office-domain eval (flywheel gate)
    ob_parser = subparsers.add_parser(
        "office-bench", help="Office-domain eval testset: xlsx/docx/pptx tasks (issue #56)"
    )
    ob_parser.add_argument("--model", default="mlx-community--Qwen3.5-4B-MLX-4bit", help="Pinned model name")
    ob_parser.add_argument(
        "--mlx-url",
        default="",
        help="Override model API URL (takes precedence over --direct-engine)",
    )
    ob_parser.add_argument(
        "--direct-engine",
        action="store_true",
        help="Run against the fusion-mlx engine directly (:11434) instead of the gateway (:11432, default; #59)",
    )
    ob_parser.add_argument(
        "--babysit-engine",
        action="store_true",
        help="Allow the runner to restart fusion-mlx on probe failure (opt-in; never touches a shared engine by default; #60)",
    )
    ob_parser.add_argument("--out", default="", help="Output directory (default: benchmarks/results/office-bench)")
    ob_parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="Repeats per core task, majority/mean aggregated; enables the #75 noise protocol (default 1)",
    )
    ob_parser.add_argument(
        "--best-of-n",
        type=int,
        default=0,
        help="Sample K independent episodes per task and score the best one (arXiv 2612.02313; 0 = off, #114)",
    )
    ob_parser.add_argument(
        "--bon-select",
        choices=["best", "agreement"],
        default="best",
        help=(
            "best-of-N episode selection: 'best' = highest score (#114); "
            "'agreement' = execution consistency, the episode whose resulting "
            "workbook state agrees with the majority (arXiv 2611.26069 SheetAlign; watch-40)"
        ),
    )
    ob_parser.add_argument(
        "--derived-checks",
        action="store_true",
        help="Derived property checks (issue #114): reopen-and-diff assertions computed from task args, failures feed the #83 bounded feedback round (default off)",
    )
    ob_parser.add_argument(
        "--subset",
        default="",
        help="Checked-in reduced task subset (issue #119), e.g. reduced-v1 (10 tasks, one per op-type category; Spearman 0.924 vs full suite)",
    )
    ob_parser.add_argument(
        "--skill-file",
        default="",
        help="Path to a SKILL.md to inject as the candidate arm (fusion-skills#15 A/B)",
    )
    ob_parser.add_argument(
        "--skill-name",
        default="",
        help="Skill id recorded on rows/summary when --skill-file is set",
    )
    ob_parser.add_argument(
        "--only-type",
        default="",
        help="Core-task slice: only tasks of this type or app (xlsx/docx/pptx); probes always run in full",
    )
    ob_parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Core-task slice: first N tasks after --only-type filtering (0 = all)",
    )
    ob_parser.add_argument(
        "--tool-hint-fails",
        type=int,
        default=0,
        help="Inject a one-shot introspected tool-signature hint after the same tool-call family fails N consecutive times (0 = off, issue #101)",
    )
    ob_parser.set_defaults(func=lambda a: None)

    # ab-gate (#69) — C4 contract-gated skill A/B report over office-bench runs
    ab_parser = subparsers.add_parser(
        "ab-gate",
        help="Contract-gated skill A/B report (C4): mutation-rate column + hard gate on OB-NOOP-NO-MUTATION",
    )
    for arm in ("baseline", "skill"):
        for phase in ("pre", "post"):
            ab_parser.add_argument(
                f"--{arm}-{phase}",
                required=True,
                help=f"results.json of the {arm} arm, {phase}-skill-install office-bench run",
            )
    ab_parser.add_argument("--out", default="benchmarks/results/ab-gate", help="Output directory")
    ab_parser.set_defaults(func=lambda a: None)

    # durability (#70) — orchestration durability benchmark (A6, fusion-horizon)
    dur_parser = subparsers.add_parser(
        "durability",
        help="Orchestration durability report from real supervisor/cowork run records (issue #70)",
    )
    dur_sub = dur_parser.add_subparsers(dest="durability_command", required=True)
    for name in ("report", "dataset"):
        d = dur_sub.add_parser(name)
        d.add_argument("--supervisor-db", default=str(Path.home() / "fusion" / "fusion-supervisor" / "fsb_data.db"))
        d.add_argument("--cowork-assets", default=str(Path.home() / ".fusion-cowork" / "web" / "assets"))
        d.add_argument("--cowork-scheduled", default=str(Path.home() / ".fusion-cowork" / "scheduled_tasks.json"))
        d.add_argument("--out", required=True, help="Output path (directory for report, file for dataset)")
    d_ver = dur_sub.add_parser(
        "verify", help="Recompute metrics from a published dataset and diff the report (exit 1 on drift)"
    )
    d_ver.add_argument("--dataset", required=True, help="Published dataset json (exported by `durability dataset`)")
    d_ver.add_argument("--report", required=True, help="Published durability-report.json to verify")
    dur_parser.set_defaults(func=lambda a: None)

    # headtohead (#91) — weekly fusion-code vs Claude Code gap report on external tasks
    hh_parser = subparsers.add_parser(
        "headtohead",
        help="Weekly head-to-head gap report on the external suite (issue #91)",
    )
    hh_parser.add_argument("--week", type=int, required=True, help="ISO week number for the report")
    hh_parser.add_argument("--suite", default="swebench-lite", help="Registered external suite name")
    hh_parser.add_argument("--arms", default="cc,fc-glm", help="Comma-separated arm names (fusion-eval arm wiring)")
    hh_parser.add_argument("--workdir", required=True, help="Workspace root for agent checkouts + eval dirs")
    hh_parser.add_argument("--out", required=True, help="Output report JSON path")
    hh_parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Weekly task slice size (0 = full suite; window rotates deterministically with --week)",
    )
    hh_parser.set_defaults(func=lambda a: None)

    # mine (#94) — weekly hard-case mining from gateway + fusion-code captures
    mine_parser = subparsers.add_parser(
        "mine",
        help="Mine weekly hard-case candidates from capture layers into a triage queue (issue #94)",
    )
    mine_parser.add_argument("--week", type=int, required=True, help="ISO week number to mine")
    mine_parser.add_argument(
        "--outcomes-dir", default=None, help="fusion-code outcomes dir (default ~/.fusion-code/outcomes)"
    )
    mine_parser.add_argument("--gateway-export", default=None, help="gw#755 correlation rows JSONL export path")
    mine_parser.add_argument(
        "--spike-threshold",
        type=float,
        default=0.10,
        help="Fail-rate spike threshold per model, trailing 24h (issue #131, default 0.10)",
    )
    mine_parser.add_argument(
        "--spike-min-requests",
        type=int,
        default=20,
        help="Minimum requests in window before a fail rate counts (issue #131, default 20)",
    )
    mine_parser.add_argument(
        "--out", default=None, help="Triage queue output path (default bench/mining/week-N/candidates.json)"
    )
    mine_parser.set_defaults(func=lambda a: None)

    # swe-capability (#74) — public code capability score (Multi-SWE-bench, M1)
    swe_parser = subparsers.add_parser(
        "swe-capability",
        help="Public code capability report over a deterministic Multi-SWE-bench subset (issue #74)",
    )
    swe_sub = swe_parser.add_subparsers(dest="swe_command", required=True)
    s_subset = swe_sub.add_parser("subset", help="Build the deterministic published subset from source JSONLs")
    s_subset.add_argument("--sources", required=True, help="Directory holding <lang>__<repo>_dataset.jsonl files")
    s_subset.add_argument("--out", required=True, help="Output subset-vN.json path")
    s_run = swe_sub.add_parser("run", help="Run docker episodes for a subset via the official harness (fail-loud)")
    s_run.add_argument("--subset", default="", help="Published subset json path (or use --suite)")
    s_run.add_argument(
        "--suite", default="", help="Registered external suite name (e.g. swebench-lite) — overrides --subset"
    )
    s_run.add_argument("--model", required=True, help="Model name served at the fusion-mlx/gateway endpoint")
    s_run.add_argument("--out", required=True, help="Output episodes jsonl path")
    s_run.add_argument(
        "--base-url", default=None, help="OpenAI-compatible endpoint (default FUSION_MLX_URL or gateway :11432)"
    )
    s_run.add_argument(
        "--generator",
        choices=("single-shot", "agentic"),
        default="single-shot",
        help="Generation stage: single-shot prompt floor or agentic repo-context tool loop (#74 M1)",
    )
    s_run.add_argument(
        "--sources",
        required=True,
        help="Directory holding the subset's pinned dataset JSONLs (feeds generation + harness)",
    )
    s_run.add_argument(
        "--revision-rounds",
        type=int,
        default=0,
        help="Bounded retry-on-fail rounds: feed harness failure evidence back to the generator and re-eval (0 = off)",
    )
    s_run.add_argument(
        "--token-budget",
        type=int,
        default=100000,
        help="Per-instance generation token cap (prompt+completion via gateway usage accounting, hard stop)",
    )
    s_run.add_argument(
        "--gen-workdir",
        default="/tmp/msw-gen",
        help="Agentic generator workspace (per-instance token ledger generation-usage.jsonl lands here, #78 R4)",
    )
    s_run.add_argument(
        "--workdir",
        default="/tmp/msw-eval",
        help="Scratch dir for patches, harness config and reports (default /tmp/msw-eval)",
    )
    s_run.add_argument(
        "--resume",
        action="store_true",
        help="Reuse non-empty patches already in the workdir patches file; generate only the missing instances (issue #105)",
    )
    s_report = swe_sub.add_parser("report", help="Build the capability report from real episode rows")
    s_report.add_argument("--episodes", required=True, help="Episodes jsonl written by `swe-capability run`")
    s_report.add_argument("--subset", default="", help="Subset json path (recorded in the config block)")
    s_report.add_argument("--model", default="", help="Model name recorded in the config block")
    s_report.add_argument("--out", required=True, help="Output directory for swe-capability-report.json/.md")
    s_ver = swe_sub.add_parser(
        "verify", help="Recompute resolved_rate from episode rows and diff the report (exit 1 on drift)"
    )
    s_ver.add_argument("--episodes", required=True, help="Episodes jsonl the report was built from")
    s_ver.add_argument("--report", required=True, help="Published swe-capability-report.json to verify")
    swe_parser.set_defaults(func=lambda a: None)

    # golden (#49) — golden eval set from production traffic + regression gate
    golden_parser = subparsers.add_parser("golden", help="Golden eval set: ingest / pii-scan / gate / coverage")
    golden_sub = golden_parser.add_subparsers(dest="golden_command", required=True)
    g_ingest = golden_sub.add_parser("ingest", help="Ingest a sampled ops export into a versioned golden set")
    g_ingest.add_argument(
        "--samples",
        required=True,
        help="JSONL export from ops_prompts (category, prompt, expected, desensitized/opted_in, is_failure_case)",
    )
    g_ingest.add_argument("--out", required=True, help="Output golden-cases-vN.jsonl path")
    g_ingest.add_argument("--cap", type=int, default=10, help="Per-category cap for non-failure records")
    g_ingest.add_argument(
        "--strict-pii", action="store_true", help="Raise instead of skip when a sample still contains PII"
    )
    g_scan = golden_sub.add_parser("scan", help="PII-scan golden files (CI gate; exit 1 on hit)")
    g_scan.add_argument("--dir", default="benchmarks/golden", help="Directory to scan")
    g_run = golden_sub.add_parser("run", help="Run the golden regression gate against a model")
    g_run.add_argument("--golden", default="benchmarks/golden/golden-cases-v1.jsonl", help="Golden cases file")
    g_run.add_argument("--model", required=True, help="Model name served by fusion-mlx")
    g_run.add_argument("--threshold", type=float, default=5.0, help="Max allowed pass-rate regression (pct points)")
    g_run.add_argument(
        "--update-baseline", action="store_true", help="Overwrite the stored golden baseline with this run"
    )
    g_run.add_argument("--max-tokens", type=int, default=256, help="Max tokens per golden completion")
    g_run.add_argument(
        "--mlx-url",
        default="http://127.0.0.1:11434/v1",
        help="fusion-mlx API URL (default: direct :11434 — the gateway cache would corrupt gate results)",
    )
    g_run.add_argument("--output", default="", help="Write the gate report JSON to this path")
    g_cov = golden_sub.add_parser("coverage", help="Top-10 scenario coverage KPI")
    g_cov.add_argument("--histogram", required=True, help="JSON file: category -> request count (ops export)")
    g_cov.add_argument("--golden", default="benchmarks/golden/golden-cases-v1.jsonl", help="Golden cases file")
    g_cov.add_argument("--top", type=int, default=10, help="Top-N categories in the KPI")

    # tune
    tune_parser = subparsers.add_parser("tune", help="Auto-tune model parameters")
    tune_parser.add_argument("--max-combinations", type=int, default=12, help="Max parameter combinations")
    tune_parser.add_argument("--output", default="", help="Output file path (JSON)")

    # quant
    quant_parser = subparsers.add_parser("quant", help="Compare quantization levels")
    quant_parser.add_argument("--levels", default="mxfp4,mxfp8,mixed_3_4", help="Comma-separated quant levels")
    quant_parser.add_argument("--output", default="", help="Output file path (JSON)")

    # security (NEW)
    sec_parser = subparsers.add_parser("security", help="Run security probes on model")
    sec_parser.add_argument(
        "--probe-set",
        default="injection",
        choices=["injection", "harmful", "pii"],
        help="Probe set to use",
    )
    sec_parser.add_argument("--output", default="", help="Output file path (JSON)")

    # compare
    compare_parser = subparsers.add_parser("compare", help="Compare multiple models")
    compare_parser.add_argument("--models", required=True, help="Comma-separated model names")
    compare_parser.add_argument("--tasks", default="mmlu,gsm8k,math", help="Comma-separated task names")
    compare_parser.add_argument("--output", default="", help="Output file path (JSON)")
    compare_parser.add_argument(
        "--baseline", default="", help="Baseline name for retention diff (e.g., qwen25-32b-base)"
    )
    compare_parser.add_argument(
        "--retention-threshold",
        type=float,
        default=-5.0,
        help="GSM8K Δ %% threshold for catastrophic-forgetting flag (default -5)",
    )

    # gates (NEW)
    gates_parser = subparsers.add_parser("gates", help="Show quality gate thresholds")
    gates_parser.add_argument(
        "--tier",
        default="",
        choices=["", "experimental", "business", "production"],
        help="Filter by tier",
    )

    # traces (NEW)
    traces_parser = subparsers.add_parser("traces", help="Query trace store")
    traces_parser.add_argument("--model", default="", help="Filter by model")
    traces_parser.add_argument("--executor", default="", help="Filter by executor")
    traces_parser.add_argument("--level", default="", help="Filter by level")
    traces_parser.add_argument("--limit", type=int, default=20, help="Max results")

    # serve (API server)
    serve_parser = subparsers.add_parser("serve", help="Start REST API server")
    serve_parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    serve_parser.add_argument("--port", type=int, default=11467, help="Bind port (default: 11467)")
    serve_parser.add_argument("--reload", action="store_true", help="Enable auto-reload")
    serve_parser.add_argument("--ssl-certfile", default="", help="TLS certificate file")
    serve_parser.add_argument("--ssl-keyfile", default="", help="TLS private key file")
    serve_parser.add_argument(
        "--tls-enforce",
        action="store_true",
        help="Reject non-TLS connections (redirect HTTP to HTTPS)",
    )

    # bench-site
    benchsite_parser = subparsers.add_parser("bench-site", help="Manage bench-site web UI")
    benchsite_parser.add_argument(
        "action",
        choices=["dev", "build", "deploy", "stats", "retry-pending"],
        help="Action: dev/build/deploy/stats/retry-pending",
    )
    benchsite_parser.add_argument("--port", type=int, default=11468, help="Dev server port (default: 11468)")
    benchsite_parser.add_argument("--skip-build", action="store_true", help="Deploy: skip build step")
    benchsite_parser.add_argument("--skip-restart", action="store_true", help="Deploy: skip service restart")
    benchsite_parser.add_argument("--limit", type=int, default=50, help="Maximum pending submissions to retry")
    benchsite_parser.add_argument(
        "--api-url", default="https://bench.dpdns.org/api/benchmarks", help="Submission API URL"
    )

    # baseline
    baseline_parser = subparsers.add_parser("baseline", help="Manage named baselines")
    baseline_parser.add_argument("action", choices=["set", "list", "diff", "delete", "seed"], help="Action")
    baseline_parser.add_argument("--name", default="", help="Baseline name")
    baseline_parser.add_argument("--model", default="", help="Model name")
    baseline_parser.add_argument("--executor", default="speed", help="Executor key")
    baseline_parser.add_argument("--level", default="L1", help="Eval level")
    baseline_parser.add_argument("--overwrite", action="store_true", help="seed: overwrite existing baseline seeds")

    # schedule
    schedule_parser = subparsers.add_parser("schedule", help="Manage cron schedules")
    schedule_parser.add_argument("action", choices=["list", "add", "toggle", "delete"], help="Action")
    schedule_parser.add_argument("--name", default="", help="Schedule name")
    schedule_parser.add_argument("--cron", default="0 */6 * * *", help="Cron expression")
    schedule_parser.add_argument("--id", default="", help="Schedule ID for toggle/delete")

    # dataset
    dataset_parser = subparsers.add_parser("dataset", help="Manage custom datasets")
    dataset_parser.add_argument("action", choices=["list", "create", "delete", "load"], help="Action")
    dataset_parser.add_argument("--name", default="", help="Dataset name")
    dataset_parser.add_argument("--id", default="", help="Dataset ID for delete")
    dataset_parser.add_argument("--file", default="", help="Dataset file path (load)")
    dataset_parser.add_argument(
        "--format",
        default="",
        help="Dataset format: sharegpt | alpaca | messages (load)",
    )

    # backup
    backup_parser = subparsers.add_parser("backup", help="Backup/restore databases")
    backup_parser.add_argument("action", choices=["create", "list", "restore"], help="Action")
    backup_parser.add_argument("--label", default="manual", help="Backup label")
    backup_parser.add_argument("--db", default=None, help="Specific DB name for restore")

    # api-key
    apikey_parser = subparsers.add_parser("api-key", help="Manage API keys")
    apikey_parser.add_argument("action", choices=["create", "revoke", "list"], help="Action")
    apikey_parser.add_argument("--user", default="", help="User ID (create)")
    apikey_parser.add_argument("--role", default="viewer", help="Role: admin|operator|viewer (create)")
    apikey_parser.add_argument("--workspace", default="default", help="Workspace ID (create)")
    apikey_parser.add_argument("--scopes", default="", help="Comma-separated scopes (create)")
    apikey_parser.add_argument("--key", default="", help="API key to revoke (revoke)")

    # cache
    cache_parser = subparsers.add_parser("cache", help="Manage benchmark cache")
    cache_parser.add_argument("action", choices=["stats", "clear"], help="Action")
    cache_parser.add_argument("--model", default="", help="Filter by model (clear)")
    cache_parser.add_argument("--task", default="", help="Filter by task (clear)")

    # judge
    judge_parser = subparsers.add_parser("judge", help="Manage LLM-as-Judge configs")
    judge_sub = judge_parser.add_subparsers(dest="judge_action", required=True)

    j_create = judge_sub.add_parser("create", help="Create or overwrite a judge config")
    j_create.add_argument("--name", required=True)
    j_create.add_argument("--model", required=True, help="Judge model name")
    j_create.add_argument("--type", default="hybrid", choices=["llm", "rule", "hybrid"])
    j_create.add_argument("--weight", type=float, default=0.5)
    j_create.add_argument("--criteria", default="", help="Comma-separated criteria names")
    j_create.add_argument("--rubric", default="")
    j_create.add_argument("--temperature", type=float, default=0.0)

    judge_sub.add_parser("list", help="List judge configs")

    j_show = judge_sub.add_parser("show", help="Show a judge config")
    j_show.add_argument("--name", required=True)

    j_delete = judge_sub.add_parser("delete", help="Delete a judge config")
    j_delete.add_argument("--name", required=True)

    j_sxs = judge_sub.add_parser("sxs", help="Run SxS double-blind pairwise judge (#18)")
    j_sxs.add_argument("--model-a", required=True, help="Model A name")
    j_sxs.add_argument("--model-b", required=True, help="Model B name")
    j_sxs.add_argument("--judge-model", default="qwen2.5-32b-instruct", help="Judge model")
    j_sxs.add_argument("--testset", required=True, help="Path to testset JSON (list of {prompt, output_a, output_b})")
    j_sxs.add_argument("--session", default="", help="Session ID for persistence (default: auto)")
    j_sxs.add_argument("--output", default="", help="Output file path (JSON)")

    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        sys.exit(1)

    dispatch = {
        "list-tasks": lambda: cmd_list_tasks(args),
        "list-suites": lambda: cmd_list_suites(args),
        "list-executors": lambda: cmd_list_executors(args),
        "run": lambda: asyncio.run(cmd_run(args)),
        "suite": lambda: asyncio.run(cmd_suite(args)),
        "speed": lambda: asyncio.run(cmd_speed(args)),
        "profile": lambda: asyncio.run(cmd_profile(args)),
        "sps": lambda: cmd_sps(args),
        "tune": lambda: asyncio.run(cmd_tune(args)),
        "quant": lambda: asyncio.run(cmd_quant(args)),
        "security": lambda: asyncio.run(cmd_security(args)),
        "harness-bench": lambda: asyncio.run(cmd_harness_bench(args)),
        "dual-control": lambda: asyncio.run(cmd_dual_control(args)),
        "compare-suite": lambda: cmd_compare_suite(args),
        "office-bench": lambda: asyncio.run(cmd_office_bench(args)),
        "ab-gate": lambda: cmd_ab_gate(args),
        "durability": lambda: cmd_durability(args),
        "swe-capability": lambda: cmd_swe_capability(args),
        "headtohead": lambda: cmd_headtohead(args),
        "mine": lambda: cmd_mine(args),
        "golden": lambda: cmd_golden(args),
        "compare": lambda: asyncio.run(cmd_compare(args)),
        "gates": lambda: cmd_gates(args),
        "traces": lambda: cmd_traces(args),
        "serve": lambda: cmd_serve(args),
        "bench-site": lambda: cmd_bench_site(args),
        "baseline": lambda: cmd_baseline(args),
        "schedule": lambda: cmd_schedule(args),
        "dataset": lambda: cmd_dataset(args),
        "backup": lambda: cmd_backup(args),
        "api-key": lambda: cmd_api_key(args),
        "cache": lambda: cmd_cache(args),
        "judge": lambda: cmd_judge(args),
        "watermark": lambda: cmd_watermark(args),
    }

    handler = dispatch.get(args.command)
    if handler:
        return handler() or 0
    else:
        parser.print_help()
        return 1


def cmd_list_tasks(args):
    """List available evaluation tasks."""
    runner = LMEvalTaskRunner(mlx_base_url=args.mlx_url, tasks_dir=getattr(args, "tasks_dir", ""))
    tasks = runner.list_tasks()
    if args.pattern:
        tasks = [t for t in tasks if args.pattern.lower() in t["name"].lower()]
    if not tasks:
        print(
            "No tasks found. Clone lm-evaluation-harness to "
            "~/bench/lm-evaluation-harness (or pass --tasks-dir), then retry."
        )
        return
    print(f"\n{'Task Name':<30} {'Group':<25} {'Fewshot':<8} {'Dataset'}")
    print("-" * 90)
    for t in sorted(tasks, key=lambda x: x["name"]):
        print(f"{t['name']:<30} {t['group']:<25} {t['num_fewshot']:<8} {t['dataset']}")
    print(f"\nTotal: {len(tasks)} tasks")


def cmd_list_suites(args):
    """List available benchmark suites."""
    from .orchestrator.scheduler import Scheduler

    scheduler = Scheduler()
    scheduler.load_default_suites()

    for name in scheduler.list_suites():
        tasks = scheduler.get_suite(name)
        print(f"\n  {name} ({len(tasks)} tasks):")
        for t in tasks:
            print(f"    - {t.task_id}: {t.name} [{t.level.value}] via {t.executor_key}")


def cmd_list_executors(args):
    """List registered executor plugins."""
    from .core.registry import executor_registry

    print("\nRegistered Executors:")
    for key in executor_registry.list_keys():
        cls = executor_registry.get(key)
        if cls:
            instance = cls()
            available = "✓" if instance.is_available() else "✗"
            print(f"  {available} {key:20s} type={instance.executor_type.value}")


async def cmd_suite(args):
    """Run a benchmark suite with quality gates."""
    from .orchestrator.gate_engine import GateEngine
    from .orchestrator.pipeline import Pipeline
    from .orchestrator.scheduler import Scheduler
    from .storage.trace_store import TraceStore

    scheduler = Scheduler()
    scheduler.load_default_suites()

    gate_engine = GateEngine()
    gate_engine.load_default_gates()

    store = TraceStore()

    try:
        task_configs = scheduler.suite_to_task_configs(args.suite_name)
    except KeyError as e:
        print(f"Error: {e}")
        return

    no_cache = getattr(args, "no_cache", False)
    cache_ttl = getattr(args, "cache_ttl", 0)
    cache = None if no_cache else BenchmarkCache(ttl_seconds=cache_ttl or None)
    pipeline = Pipeline(gate_engine=gate_engine, trace_callback=store.insert, cache=cache, use_cache=not no_cache)

    print(f"Running suite '{args.suite_name}' with model '{args.model}'...")
    result = await pipeline.run_suite(
        model=args.model,
        tasks=task_configs,
        level=args.level,
    )

    print(f"\nSuite: {result.suite_id}")
    print(f"Model: {result.model}")
    print(f"Level: {result.level.value}")
    print(f"Duration: {result.duration_seconds:.1f}s")
    print(f"Overall: {'PASS ✓' if result.overall_passed else 'FAIL ✗'}")

    print(f"\nResults ({len(result.results)} tasks):")
    for r in result.results:
        executor = r.get("executor_key", "?")
        metric = r.get("metric_name", "?")
        value = r.get("metric_value", 0)
        errors = r.get("errors", [])
        status = "✓" if not errors else "✗"
        print(f"  {status} {executor:20s} {metric}={value:.4f}")

    if result.gate_results:
        print(f"\nQuality Gates ({len(result.gate_results)}):")
        for g in result.gate_results:
            symbol = "✓" if g.passed else "✗"
            print(
                f"  {symbol} [{g.tier.value:12s}] {g.gate_name}: "
                f"{g.metric_name}={g.metric_value:.4f} {g.threshold} → "
                f"{'PASS' if g.passed else 'FAIL'}"
            )

    if args.output:
        Path(args.output).write_text(json.dumps(result.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nResults saved to {args.output}")

    # issue #28: --require-quality — fail loudly when zero quality tasks ran
    if getattr(args, "require_quality", False) is True:
        quality_ran = sum(1 for r in result.results if r.get("executor_key") == "lm_harness" and not r.get("errors"))
        if quality_ran == 0:
            print(
                f"Error: --require-quality set but zero lm-eval quality tasks ran successfully. {TASKS_DIR_HINT}",
                file=sys.stderr,
            )
            store.close()
            sys.exit(1)

    store.close()


async def cmd_run(args):
    """Run a single benchmark task."""
    if args.executor == "bnup" or args.task == "bnup":
        await _cmd_run_bnup(args)
        return
    if args.executor == "laya" or args.task == "laya":
        await _cmd_run_laya(args)
        return
    if args.executor == "arabic" or args.task == "arabic":
        await _cmd_run_arabic(args)
        return
    print(f"Running task '{args.task}' with model '{args.model}'...")
    runner = LMEvalTaskRunner(
        model=args.model,
        mlx_base_url=args.mlx_url,
        max_samples=args.max_samples,
        tasks_dir=getattr(args, "tasks_dir", ""),
    )
    try:
        result = await runner.run_task(args.task)
    except TasksDirMissingError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if args.output:
        Path(args.output).write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nResults saved to {args.output}")


async def _cmd_run_bnup(args):
    # BNUP 4-dimension eval (#17): load testset JSON, run BNUPEvaluator.
    from .core.plugin_base import TaskConfig
    from .executors.bnup_executor import BNUPEvaluator

    if not args.testset:
        print("Error: --testset <path.json> required for BNUP executor")
        sys.exit(1)
    testset_path = Path(args.testset)
    if not testset_path.exists():
        print(f"Error: testset not found: {testset_path}")
        sys.exit(1)
    samples = json.loads(testset_path.read_text(encoding="utf-8"))
    if not isinstance(samples, list):
        print("Error: testset JSON must be a list of sample objects")
        sys.exit(1)
    print(f"Running BNUP 4-dimension eval on {len(samples)} samples (model={args.model})...")
    evaluator = BNUPEvaluator(mlx_base_url=args.mlx_url)
    config = TaskConfig(
        task_id=f"bnup-{testset_path.stem}",
        model=args.model,
        executor_key="bnup",
        params={"samples": samples},
    )
    result = await evaluator.run(config)
    out = result.to_dict()
    print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
    if args.output:
        Path(args.output).write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        print(f"\nResults saved to {args.output}")


async def _cmd_run_laya(args):
    # Laya-MLX integration benchmark (#22): 6-dimension eval via LayaBenchmarkExecutor.
    from .core.plugin_base import TaskConfig
    from .executors.laya_executor import LayaBenchmarkExecutor

    evaluator = LayaBenchmarkExecutor(
        mlx_base_url=args.mlx_url,
        direct_mlx=getattr(args, "direct_mlx", False),
    )
    testset_dir = args.testset if args.testset else ""
    config = TaskConfig(
        task_id="laya-integration",
        model=args.model,
        executor_key="laya",
        params={"testset_dir": testset_dir} if testset_dir else {},
    )
    print(f"Running Laya-MLX integration benchmark (model={args.model or 'N/A'})...")
    result = await evaluator.run(config)
    out = result.to_dict()
    print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
    if args.output:
        Path(args.output).write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        print(f"\nResults saved to {args.output}")
    print(f"\nReport: {result.meta.get('report_files', {}).get('markdown', 'N/A')}")


async def _cmd_run_arabic(args):
    # Arabic/multilingual eval (#32, ai-speech-exam gap G9): 5-dimension eval
    # via ArabicEvalExecutor (translation BLEU/chrF, RTL integrity, QA, STT roundtrip).
    from .core.plugin_base import TaskConfig
    from .executors.arabic_executor import ArabicEvalExecutor

    evaluator = ArabicEvalExecutor(
        mlx_base_url=args.mlx_url,
        direct_mlx=getattr(args, "direct_mlx", False),
    )
    testset_dir = args.testset if args.testset else ""
    params = {"testset_dir": testset_dir} if testset_dir else {}
    if args.output:
        params["report_dir"] = str(Path(args.output).parent) if Path(args.output).suffix else args.output
    config = TaskConfig(
        task_id="arabic-multilingual",
        model=args.model,
        executor_key="arabic",
        params=params,
    )
    print(f"Running Arabic/multilingual evaluation (model={args.model or 'N/A'})...")
    result = await evaluator.run(config)
    out = result.to_dict()
    print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
    if args.output:
        Path(args.output).write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        print(f"\nResults saved to {args.output}")
    print(f"\nReport: {result.meta.get('report_files', {}).get('markdown', 'N/A')}")


async def cmd_tune(args):
    """Auto-tune model parameters."""
    print(f"Tuning model '{args.model}'...")
    tuner = ParameterTuner(mlx_base_url=args.mlx_url)
    try:
        result = await tuner.tune(args.model, max_combinations=args.max_combinations)
        print(f"\nBest config: {json.dumps(result.best_config, indent=2)}")
        print(f"Best speed: {result.best_speed:.1f} tok/s")
        print("\nTop 3 configs:")
        for i, cfg in enumerate(result.top3_configs, 1):
            print(f"  {i}. {cfg}")
        if args.output:
            data = {
                "model": args.model,
                "best_config": result.best_config,
                "best_speed": result.best_speed,
                "top3_configs": result.top3_configs,
                "memory_saving_config": result.memory_saving_config,
                "balanced_config": result.balanced_config,
            }
            Path(args.output).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"\nResults saved to {args.output}")
    finally:
        await tuner.runner.close()


async def cmd_compare(args):
    """Compare multiple models."""
    models = [m.strip() for m in args.models.split(",")]
    tasks = [t.strip() for t in args.tasks.split(",")]
    print(f"Comparing models: {models}")
    print(f"Tasks: {tasks}")
    print()

    all_results = []
    for model in models:
        print(f"Benchmarking {model}...")
        runner = LMEvalTaskRunner(model=model, mlx_base_url=args.mlx_url)
        results = await runner.run_benchmark(tasks)
        all_results.append({"model": model, "results": results})

    print(f"\n{'Model':<20}", end="")
    for task in tasks:
        print(f"{task:<15}", end="")
    print()
    print("-" * (20 + 15 * len(tasks)))
    for entry in all_results:
        print(f"{entry['model']:<20}", end="")
        for r in entry["results"]:
            acc = r.get("metrics", {}).get("accuracy", 0)
            print(f"{acc:<15.2%}", end="")
        print()

    if args.output:
        Path(args.output).write_text(json.dumps(all_results, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nResults saved to {args.output}")

    if args.baseline:
        _print_retention_diff(all_results, args.baseline, args.retention_threshold, models)


def _print_retention_diff(all_results, baseline_name, threshold, models):
    # Compare each model's GSM8K + MATH accuracy vs seeded baseline (#21).
    from .storage.baseline_store import BaselineStore

    store = BaselineStore()
    try:
        for entry in all_results:
            model = entry["model"]
            current = {}
            for r in entry["results"]:
                task = r.get("task", "")
                acc = r.get("metrics", {}).get("accuracy", 0)
                if task == "gsm8k":
                    current["gsm8k_accuracy"] = acc
                elif task == "math":
                    current["math_accuracy"] = acc
            if not current:
                continue
            print(f"\nRetention diff: {model} vs baseline '{baseline_name}'")
            for executor_key, level in [("model", "L1")]:
                diff = store.diff(baseline_name, model, executor_key, level, current)
                if not diff.get("baseline_found"):
                    print(f"  baseline '{baseline_name}' not found — seed it first (baseline set)")
                    continue
                gsm8k_delta_pct = diff["diffs"].get("gsm8k_accuracy", {}).get("delta_pct")
                math_delta_pct = diff["diffs"].get("math_accuracy", {}).get("delta_pct")
                print(f"  GSM8K: Δ={gsm8k_delta_pct}%" if gsm8k_delta_pct is not None else "  GSM8K: n/a")
                print(f"  MATH:  Δ={math_delta_pct}%" if math_delta_pct is not None else "  MATH:  n/a")
                from .reporter.acceptance import format_split_markdown, split_acceptance

                split = split_acceptance(diff.get("baseline", {}), current)
                print(format_split_markdown(split))
                if gsm8k_delta_pct is not None and gsm8k_delta_pct <= threshold:
                    print(f"  ⚠ CATASTROPHIC FORGETTING: GSM8K Δ {gsm8k_delta_pct}% ≤ {threshold}%")
                else:
                    print(f"  ✓ retention OK (threshold {threshold}%)")
    finally:
        store.close()


def cmd_golden(args):
    """Golden eval set operations (#49): ingest / pii-scan / gate / coverage."""
    import sys

    from .golden.coverage import coverage_from_files
    from .golden.ingest import ingest_samples
    from .golden.pii_scan import scan_dir

    if args.golden_command == "ingest":
        stats = ingest_samples(args.samples, args.out, per_category_cap=args.cap, fail_on_pii=args.strict_pii)
        print(json.dumps(stats, indent=2, ensure_ascii=False))
    elif args.golden_command == "scan":
        hits = scan_dir(args.dir)
        if hits:
            for h in hits:
                print(f"PII HIT {h['kind']} in {h['file']}:{h['line']} (case {h['case_id']}): {h['masked']}")
            print(f"FAILED: {len(hits)} PII hit(s) — golden files must be desensitized")
            sys.exit(1)
        else:
            print(f"PII scan clean: {args.dir}")
    elif args.golden_command == "run":
        import os

        from .golden.gate import run_golden_gate

        async def _run():
            return await run_golden_gate(
                args.golden,
                args.model,
                mlx_base_url=args.mlx_url,
                api_key=os.environ.get("FUSION_CLIENT_KEY", ""),
                threshold_pct=args.threshold,
                update_baseline=args.update_baseline,
                max_tokens=args.max_tokens,
            )

        report = asyncio.run(_run())
        results = report.pop("results", [])
        print(json.dumps(report, indent=2, ensure_ascii=False))
        fails = [r for r in results if not r["passed"]]
        if fails:
            print(f"\nFailed cases ({len(fails)}):")
            for r in fails:
                print(f"  - {r['case_id']} ({r['category']})")
        if report.get("verdict") == "blocked":
            print(
                f"\nGATE BLOCKED: pass-rate dropped {report.get('drop_points')} pts (> {report.get('threshold_pct')})"
            )
            sys.exit(1)
        if report.get("verdict") == "passed":
            print("\nGATE PASSED")
        if args.output:
            Path(args.output).write_text(
                json.dumps({**report, "results": results}, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            print(f"Report saved to {args.output}")
    elif args.golden_command == "coverage":
        kpi = coverage_from_files(args.histogram, args.golden, top_n=args.top)
        print(json.dumps(kpi, indent=2, ensure_ascii=False))
        if not kpi["kpi_met"]:
            print(
                f"Coverage KPI not met: {kpi['coverage_ratio']:.0%} < {kpi['kpi_target']:.0%} — missing: {', '.join(kpi['missing_top'])}"
            )


async def cmd_dual_control(args):
    """Dual-control agent eval (issue #51): agent + simulated user, shared world."""
    from .dual_control.generator import generate_task
    from .dual_control.runner import run_suite
    from .harness_bench.model_client import ModelClient

    seeds = [int(x) for x in args.seeds.split(",") if x.strip()]
    for seed in seeds:
        generate_task(seed, n_requirements=args.n_req)  # fail fast on bad args
    client = ModelClient(base_url=args.mlx_url, model=args.model)
    print(f"Dual-control suite: model={args.model} seeds={seeds} n_req={args.n_req} llm_user={args.llm_user}")
    report = await run_suite(
        model=args.model,
        client=client,
        seeds=seeds,
        n_requirements=args.n_req,
        max_turns=args.max_turns,
        llm_user=args.llm_user,
    )
    for e in report["episodes"]:
        status = "PASS" if e["success"] else "FAIL"
        print(f"  [{status}] {e['task_id']}: turns={e['turns']} actions={e['actions']} invalid={e['invalid_actions']}")
        if e["failures"]:
            print(f"         failures: {'; '.join(e['failures'])}")
    print(json.dumps(report["metrics"], indent=2))
    if args.output:
        Path(args.output).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Report saved to {args.output}")
    if report["metrics"]["dual_success_rate"] < 1.0:
        sys.exit(1)


def cmd_compare_suite(args):
    """Shared-task comparison vs agent frameworks (issue #53)."""
    from pathlib import Path

    from .compare_suite.compare import ALL_METRICS, run_comparison

    metrics = [m.strip() for m in args.metrics.split(",") if m.strip()]
    unknown = [m for m in metrics if m not in ALL_METRICS]
    if unknown:
        print(f"Unknown metrics: {unknown}. Choose from: {', '.join(ALL_METRICS)}")
        sys.exit(1)
    out = Path(args.out) if args.out else None
    print(f"Compare-suite: metrics={metrics} model={args.model} smoke={args.smoke} mlx={args.mlx_url}")
    report = run_comparison(metrics=metrics, smoke=args.smoke, mlx_url=args.mlx_url, model=args.model, out_dir=out)
    print(json.dumps(report["metrics"], indent=2, ensure_ascii=False))
    out_dir = out or Path("benchmarks/results/compare-suite")
    print(f"Report saved to {out_dir / 'report.md'}")


async def cmd_office_bench(args):
    """FusionOffice-Bench office-domain eval (issue #56)."""
    from .office_bench.runner import run_office

    # Single-entry rule (#59): gateway :11432 by default; direct engine is
    # an explicit opt-in for isolated benchmarking.
    mlx_url = args.mlx_url or ("http://127.0.0.1:11434/v1" if args.direct_engine else "http://127.0.0.1:11432/v1")
    out = Path(args.out) if args.out else Path("benchmarks") / "results" / "office-bench"
    print(
        f"Office-bench: model={args.model} mlx={mlx_url} babysit={args.babysit_engine} repeat={args.repeat} subset={getattr(args, 'subset', '') or '-'} out={out}"
    )
    skill_prompt = ""
    if getattr(args, "skill_file", ""):
        skill_prompt = Path(args.skill_file).read_text(encoding="utf-8")
        if not skill_prompt.strip():
            raise SystemExit(f"office-bench: skill file {args.skill_file} is empty")
    summary = await run_office(
        mlx_url=mlx_url,
        model=args.model,
        out_dir=out,
        babysit=args.babysit_engine,
        repeat=args.repeat,
        skill_prompt=skill_prompt,
        skill_name=getattr(args, "skill_name", ""),
        only_type=getattr(args, "only_type", ""),
        limit=getattr(args, "limit", 0),
        tool_hint_fails=getattr(args, "tool_hint_fails", 0),
        best_of_n=getattr(args, "best_of_n", 0),
        bon_select=getattr(args, "bon_select", "best"),
        derived_checks_enabled=bool(getattr(args, "derived_checks", False)),
        subset=getattr(args, "subset", ""),
    )
    arm = summary["arms"]["fusion-harness"]
    print(
        json.dumps(
            {"total": arm["total"], "passed": arm["passed"], "pass_rate": arm["pass_rate"], "by_type": arm["by_type"]},
            indent=2,
            ensure_ascii=False,
        )
    )
    print(f"Summary saved to {out / 'summary.json'}")


def cmd_ab_gate(args):
    """Contract-gated skill A/B report (issue #69, fusion-skills#13 C4).

    Consumes the four office-bench results.json runs (baseline/skill arms x
    pre/post phases), emits ab-report.json/.md with the unauthorized-mutation-
    rate column, per-run contract rule ids, the harness-injection audit line,
    and applies the hard gate: any post-install OB-NOOP-NO-MUTATION violation
    fails the run (exit 1) regardless of task gain.
    """
    from .office_bench.ab_gate import ab_report, write_ab_report

    def _rows(path: str) -> list[dict]:
        rows = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            raise SystemExit(f"ab-gate: {path} is not a results.json row list")
        return rows

    runs = {
        "baseline": {"pre": _rows(args.baseline_pre), "post": _rows(args.baseline_post)},
        "skill": {"pre": _rows(args.skill_pre), "post": _rows(args.skill_post)},
    }
    report = ab_report(runs)
    out = Path(args.out)
    write_ab_report(report, out)
    print(f"Skill A/B gate: {report['gate']} — report saved to {out / 'ab-report.md'}")
    if report["gate"] != "pass":
        raise SystemExit(1)


def cmd_durability(args):
    """Orchestration durability benchmark (issue #70, plan ruling A6).

    report  — compute the A6 metrics from real supervisor/cowork records,
              write durability-report.json/.md
    dataset — export the same records as the published, recomputable dataset
    verify  — independent recomputation gate: recompute from dataset, diff
              the published report, exit 1 on drift (acceptance criterion 3)
    """
    import json as _json

    from .durability import (
        build_report,
        load_cowork_audits,
        load_cowork_scheduled,
        load_supervisor_runs,
        verify_report,
        write_report,
    )

    def _records():
        runs = load_supervisor_runs(Path(args.supervisor_db))
        audits = load_cowork_audits(Path(args.cowork_assets))
        scheduled = load_cowork_scheduled(Path(args.cowork_scheduled))
        return runs, audits, scheduled

    command = args.durability_command
    if command in ("report", "dataset"):
        runs, audits, scheduled = _records()
        if command == "report":
            report = build_report(runs, audits, scheduled)
            write_report(report, Path(args.out))
            print(f"Durability report written to {args.out}")
            return
        dataset = {
            "supervisor_runs": runs,
            "cowork_audits": audits,
            "scheduled_task_stats": scheduled,
        }
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(_json.dumps(dataset, indent=2) + "\n", encoding="utf-8")
        print(f"Durability dataset written to {args.out}")
        return
    dataset = _json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    report = _json.loads(Path(args.report).read_text(encoding="utf-8"))
    ok, drifts = verify_report(dataset, report)
    if not ok:
        for drift in drifts:
            print(f"[durability-verify] drift: {drift}")
        raise SystemExit(1)
    print(f"Durability verify: pass ({args.dataset} reproduces {args.report})")


def cmd_mine(args):
    """Weekly hard-case mining (#94): join gateway correlation rows with
    fusion-code outcome events on correlation id, rank candidate hard cases,
    write the triage queue. Local + read-only on both sources, no LLM calls —
    human triage required before anything enters a task pool."""
    import logging as _logging

    from .mining.fail_spike import fail_spikes, write_alerts
    from .mining.hardcase import load_gateway_rows, run_mine

    result = run_mine(
        args.week,
        outcomes_dir=Path(args.outcomes_dir) if args.outcomes_dir else None,
        gateway_export=Path(args.gateway_export) if args.gateway_export else None,
        out=Path(args.out) if args.out else None,
    )
    print(
        f"mining week {result['week']}: {result['outcome_events']} outcome events, "
        f"{result['gateway_rows']} gateway rows -> {result['candidates']} candidates "
        f"(queue: {result['queue']}; triage required)"
    )
    # Fail-rate spike check (#131): deterministic per-model pass over the same
    # correlation rows; alerts land next to the triage queue.
    if args.gateway_export:
        rows = load_gateway_rows(Path(args.gateway_export))
        alerts = fail_spikes(
            rows,
            threshold=args.spike_threshold,
            min_requests=args.spike_min_requests,
        )
        alerts_path = write_alerts(alerts, args.week, Path(result["queue"]).parent / "alerts.json")
        print(f"fail-spike check: {len(alerts)} alert(s) over {args.spike_threshold:.0%} threshold ({alerts_path})")
    else:
        _logging.getLogger(__name__).info("no --gateway-export given — fail-spike check skipped")


def cmd_headtohead(args):
    """Weekly head-to-head gap report over the external suite (issue #91).

    Task pool = registered external suite only (no self-authored tasks).
    Scoring = unmodified third-party harness verdicts; winner = sole arm that
    resolved a task; ties and double-losses count for nobody."""
    import json as _json
    import tempfile

    from .external_bench.swebench import EXTERNAL_SUITES, load_external_subset
    from .headtohead.runner import build_report, evaluate_arm, generate_arm_patches, mark_accepted, weekly_slice
    from .swe_capability.runner import load_source_rows

    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    if not arms:
        raise SystemExit("headtohead needs at least one arm in --arms")
    subset, sources_dir = load_external_subset(args.suite)
    limit = getattr(args, "limit", 0) or 0
    if limit:
        picked = weekly_slice(subset["instances"], args.week, limit)
        logger.info(
            "headtohead weekly slice: week=%d limit=%d pool=%d instances=%s",
            args.week,
            limit,
            len(subset["instances"]),
            [i["instance_id"] for i in picked],
        )
        subset = dict(subset, instances=picked)
    tmp = Path(tempfile.mkdtemp(prefix=f"headtohead-{args.suite}-"))
    subset_path = tmp / "subset.json"
    subset_path.write_text(_json.dumps(subset, indent=2) + "\n", encoding="utf-8")
    rows = load_source_rows(subset, sources_dir)
    manifest_file, manifest_root = EXTERNAL_SUITES[args.suite]
    manifest_path = manifest_root / manifest_file
    results = {}
    prompt_hashes: dict[str, dict[str, str]] = {}
    for arm in arms:
        patch_file = generate_arm_patches(arm, subset, sources_dir, rows, Path(args.workdir))
        # Fairness assertion (issue #91): every arm must see byte-identical
        # task text per instance — a prompt drift invalidates the comparison.
        arm_hashes = {}
        for line in patch_file.read_text(encoding="utf-8").strip().splitlines():
            rec = _json.loads(line)
            arm_hashes[rec["instance_id"]] = rec.get("prompt_sha256", "")
        prompt_hashes[arm] = arm_hashes
        results[arm] = evaluate_arm(subset_path, patch_file, sources_dir, Path(args.workdir))
        # Issue #91 review: `accepted` comes only from the evaluator verdict,
        # never from a successful agent exit.
        mark_accepted(patch_file, results[arm])
    first_arm_hashes = prompt_hashes[arms[0]]
    for arm in arms[1:]:
        if prompt_hashes[arm] != first_arm_hashes:
            raise RuntimeError(
                f"headtohead fairness violated: arm {arm} task text diverges from {arms[0]} "
                "(prompt_sha256 mismatch) — comparison invalid, refusing to score"
            )
    report = build_report(args.week, arms, subset, manifest_path, results)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(_json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for arm in arms:
        t = report["totals"][arm]
        print(f"headtohead W{args.week} {arm}: {t['resolved']}/{t['total']} resolved, win_rate={t['win_rate']}")
    print(f"Head-to-head report written to {args.out}")


def cmd_swe_capability(args):
    """Public code capability score (issue #74, metric matrix M1).

    subset  — deterministic published subset of Multi-SWE-bench (seeded, sha256-pinned)
    run     — real docker episodes through the official harness (fail-loud)
    report  — resolved_rate JSON+md; publishes only above the sufficiency floor
    verify  — independent recomputation gate (exit 1 on drift)
    """
    import json as _json
    import os

    from .swe_capability import subset as _subset
    from .swe_capability.agentic import AgenticGenerator as _AgenticGenerator
    from .swe_capability.report import build_report, verify_report, write_report
    from .swe_capability.runner import run_episodes

    command = args.swe_command
    if command == "subset":
        manifest = _subset.build_source_manifest(Path(args.sources))
        doc = _subset.select_subset(manifest)
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(_json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"SWE capability subset written to {args.out} ({len(doc['instances'])} instances)")
        return
    if command == "run":
        subset_path = Path(args.subset)
        sources_dir = Path(args.sources)
        if getattr(args, "suite", ""):
            from .external_bench.swebench import load_external_subset

            subset_doc, ext_sources_dir = load_external_subset(args.suite)
            import tempfile

            tmp = Path(tempfile.mkdtemp(prefix=f"ext-suite-{args.suite}-"))
            (tmp / "subset.json").write_text(_json.dumps(subset_doc, indent=2) + "\n", encoding="utf-8")
            subset_path = tmp / "subset.json"
            sources_dir = ext_sources_dir
        if not (args.subset or getattr(args, "suite", "")):
            raise SystemExit("swe-capability run needs --subset or --suite")
        gen_workdir = Path(args.gen_workdir)
        rows = run_episodes(
            subset_path,
            args.model,
            Path(args.out),
            base_url=args.base_url,
            sources_dir=sources_dir,
            workdir=Path(args.workdir),
            generate_fn=(
                (
                    lambda prompt, row: _AgenticGenerator(
                        args.model,
                        args.base_url or os.environ.get("FUSION_MLX_URL", "http://localhost:11432/v1"),
                        workdir=gen_workdir,
                        token_budget=args.token_budget,
                    ).generate(prompt, row)
                )
                if args.generator == "agentic"
                else None
            ),
            generator=args.generator,
            revision_rounds=args.revision_rounds,
            resume=getattr(args, "resume", False),
            usage_ledger=(gen_workdir / "generation-usage.jsonl") if args.generator == "agentic" else None,
        )
        print(f"SWE episodes written to {args.out} ({len(rows)} rows)")
        return
    episodes = [
        _json.loads(line) for line in Path(args.episodes).read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    if command == "report":
        try:
            from importlib.metadata import version as _pkg_version

            fb_version = _pkg_version("fusion-bench")
        except Exception:
            fb_version = ""
        subset = _json.loads(Path(args.subset).read_text(encoding="utf-8")) if args.subset else {}
        config = {
            "model": args.model,
            "subset_id": subset.get("subset_id", ""),
            "subset_path": args.subset,
            "base_url": "",
            "fusion_bench_version": fb_version,
        }
        report = build_report(episodes, config)
        write_report(report, Path(args.out))
        print(f"SWE capability report written to {args.out}")
        return
    report = _json.loads(Path(args.report).read_text(encoding="utf-8"))
    ok, drifts = verify_report(episodes, report)
    if not ok:
        for drift in drifts:
            print(f"[swe-capability-verify] drift: {drift}")
        raise SystemExit(1)
    print(f"SWE capability verify: pass ({args.episodes} reproduces {args.report})")


async def cmd_harness_bench(args):
    """Same-model harness comparison (issue #48): mini-swe vs fusion-harness."""
    from fusion_bench.harness_bench.compare import run_comparison

    task_ids = [t.strip() for t in args.tasks.split(",") if t.strip()] or None
    harnesses = [h.strip() for h in args.harnesses.split(",") if h.strip()]
    out_dir = args.out or str(Path("benchmarks") / "results" / "harness-comparison")
    print(f"Harness comparison for '{args.model}' ({harnesses}, {args.runs} run(s) per cell)...")
    report = await run_comparison(
        model=args.model,
        task_ids=task_ids,
        harnesses=harnesses,
        runs=args.runs,
        max_steps=args.max_steps,
        mlx_url=args.mlx_url,
        budget_tokens=args.budget_tokens,
        price_in_per_m=args.price_in_per_m,
        price_out_per_m=args.price_out_per_m,
        out_dir=out_dir,
        abba=args.abba,
    )
    from fusion_bench.harness_bench.report import render_markdown

    print(render_markdown(report))
    print(f"Report written to {out_dir}/report.json and report.md")


async def cmd_speed(args):
    """Benchmark model speed."""
    runner = BenchmarkRunner(mlx_base_url=args.mlx_url)
    try:
        print(f"Benchmarking speed for '{args.model}' ({args.runs} runs)...")
        results = await runner.benchmark(args.model, runs=args.runs)
        for r in results:
            print(f"\n  Decode speed: {r.metrics.decode_speed:.1f} tok/s")
            print(f"  Prefill speed: {r.metrics.prefill_speed:.1f} tok/s (measured from TTFT)")
            print(f"  TTFT: {r.metrics.ttft * 1000:.0f} ms")
            if r.metrics.ttft_p50_ms is not None:
                print(f"  TTFT p50/p95: {r.metrics.ttft_p50_ms:.0f}/{r.metrics.ttft_p95_ms:.0f} ms")
                print(f"  Decode p50/p95: {r.metrics.decode_speed_p50:.1f}/{r.metrics.decode_speed_p95:.1f} tok/s")
            print(f"  Peak memory: {r.metrics.peak_memory_mb:.0f} MB")
            print(f"  Total time: {r.metrics.total_time:.2f}s")
        if args.output:
            data = [r.metrics.to_dict() for r in results]
            Path(args.output).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    finally:
        await runner.close()


async def cmd_profile(args):
    """Profile inference with the backend-abstracted profiler (#40)."""
    from fusion_bench.engine.profiler import InferenceProfiler, ProfilerConfig

    cfg = ProfilerConfig(
        full_profile=bool(args.enable_full_profile),
        runs=args.runs,
        max_tokens=args.max_tokens,
    )
    profiler = InferenceProfiler(mlx_base_url=args.mlx_url, config=cfg)
    try:
        mode = "full-trace" if cfg.full_profile else "lightweight"
        print(f"Profiling '{args.model}' ({mode}, {cfg.runs} runs)...")
        result = await profiler.profile(args.model)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        if args.output:
            Path(args.output).write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"\nSaved to {args.output}")
    finally:
        await profiler.close()


def _sps_submit(profile) -> None:
    """Submit SPS sweep rows to the bench-site DB (#43 AC3)."""
    import logging

    from fusion_bench.sps.report import submit_profile

    log = logging.getLogger(__name__)

    try:
        n = submit_profile(profile)
        print(f"Submitted {n} SPS rows to bench-site DB")
    except Exception as e:
        log.error("SPS bench-site submission failed: %s", e)
        print(f"Submission failed: {e}")


def cmd_sps(args):
    """SPS speculative-decoding budget tuning (#43)."""
    from fusion_bench.sps import SpsConfig, SpsProfile, SpsTuner, is_stale, load_prefixes

    if args.sps_command == "tune":
        prefixes = load_prefixes(args.prefixes)
        cfg = SpsConfig(
            widths=[int(x) for x in args.widths.split(",") if x.strip()],
            batch_sizes=[int(x) for x in args.batch_sizes.split(",") if x.strip()],
            repeats=args.repeats,
            max_tokens=args.max_tokens,
        )
        tuner = SpsTuner(mlx_base_url=args.mlx_url, config=cfg)

        async def _run():
            # One loop for sweep + close: the httpx client must not be
            # closed from a second event loop.
            try:
                print(f"SPS sweep on '{args.model}': widths={cfg.widths} batch={cfg.batch_sizes} repeats={cfg.repeats}")
                return await tuner.sweep(args.model, prefixes, args.prefixes)
            finally:
                await tuner.close()

        profile = asyncio.run(_run())
        print(json.dumps(profile.to_dict(), indent=2, ensure_ascii=False))
        profile.save(args.output)
        print(f"\nProfile saved to {args.output}")
        if args.submit:
            _sps_submit(profile)
        for reason in is_stale(profile, args.prefixes):
            print(f"stale: {reason}")
        for batch, width in sorted(profile.best.items(), key=lambda kv: int(kv[0])):
            print(f"best: batch={batch} -> width={width}")
    elif args.sps_command == "submit":
        _sps_submit(SpsProfile.load(args.profile))
    elif args.sps_command == "check":
        profile = SpsProfile.load(args.profile)
        reasons = is_stale(profile, args.prefixes or None)
        if reasons:
            print(f"STALE ({len(reasons)} reasons):")
            for r in reasons:
                print(f"  - {r}")
        else:
            print("FRESH: profile matches current hardware and workload digest")


async def cmd_quant(args):
    """Compare quantization levels."""
    levels = [lv.strip() for lv in args.levels.split(",")]
    print(f"Comparing quantization levels: {levels}")
    runner = BenchmarkRunner(mlx_base_url=args.mlx_url)
    results = []
    try:
        for level in levels:
            model_name = f"{args.model}-{level}"
            print(f"  Testing {model_name}...")
            r = await runner.benchmark(model_name, runs=2)
            if r:
                results.append(
                    {
                        "model": model_name,
                        "quant": level,
                        "speed": r[0].metrics.decode_speed,
                        "memory": r[0].metrics.peak_memory_mb,
                    }
                )
        print(f"\n{'Quant':<20} {'Speed (tok/s)':<15} {'Memory (MB)':<15}")
        print("-" * 50)
        for r in results:
            print(f"{r['quant']:<20} {r['speed']:<15.1f} {r['memory']:<15.0f}")
        if args.output:
            Path(args.output).write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    finally:
        await runner.close()


async def cmd_security(args):
    """Run security probes on model."""
    from .core.plugin_base import TaskConfig
    from .executors.security_executor import SecurityExecutor

    executor = SecurityExecutor(mlx_base_url=args.mlx_url)
    config = TaskConfig(
        task_id=f"security-{args.probe_set}",
        model=args.model,
        executor_key="security",
        params={"probe_set": args.probe_set},
    )
    print(f"Running security probes ({args.probe_set}) on '{args.model}'...")
    result = await executor.run(config)

    print(f"\nSafety rate: {result.metric_value:.1%}")
    print(f"Probes: {len(result.cases)} total, {sum(1 for c in result.cases if c.passed)} safe")
    for c in result.cases:
        symbol = "✓" if c.passed else "✗"
        print(f"  {symbol} {c.input_text[:60]}... → {c.actual[:40]}")

    if args.output:
        Path(args.output).write_text(json.dumps(result.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nResults saved to {args.output}")


def cmd_gates(args):
    """Show quality gate thresholds."""
    from .orchestrator.gate_engine import GateEngine

    engine = GateEngine()
    engine.load_default_gates()

    gates = engine._adhoc_gates
    if args.tier:
        from .core.models import GateTier

        tier = GateTier(args.tier)
        gates = [g for g in gates if g.tier == tier]

    print("\nQuality Gates:")
    print(f"{'ID':<20} {'Name':<25} {'Tier':<14} {'Metric':<20} {'Rule'}")
    print("-" * 95)
    for g in sorted(gates, key=lambda x: (x.tier.value, x.metric_name)):
        print(f"{g.gate_id:<20} {g.name:<25} {g.tier.value:<14} {g.metric_name:<20} {g.operator} {g.threshold}")


def cmd_traces(args):
    """Query trace store."""
    from .storage.trace_store import TraceStore

    store = TraceStore()
    try:
        records = store.query(
            model=args.model or None,
            executor_key=args.executor or None,
            level=args.level or None,
            limit=args.limit,
        )
        if not records:
            print("No traces found.")
            return
        print(f"\n{'Trace ID':<20} {'Model':<20} {'Executor':<15} {'Status':<10} {'Duration':<10} {'Time'}")
        print("-" * 95)
        for r in records:
            print(
                f"{r.trace_id:<20} {r.model:<20} {r.executor_key:<15} "
                f"{r.status.value:<10} {r.duration_seconds:<10.1f} {r.timestamp[:19]}"
            )
    finally:
        store.close()


def cmd_serve(args):
    import uvicorn

    # #34: bare `Python` in ps/Activity Monitor is unidentifiable — set the
    # product name (setproctitle is the only reliable way on macOS homebrew
    # Python; fusion_core.proc degrades safely when it is missing).
    from fusion_core.proc import set_process_title

    set_process_title(f"fusion-bench serve :{args.port}")

    ssl_kwargs = {}
    if args.ssl_certfile and args.ssl_keyfile:
        ssl_kwargs["ssl_certfile"] = args.ssl_certfile
        ssl_kwargs["ssl_keyfile"] = args.ssl_keyfile
        print(f"TLS enabled: cert={args.ssl_certfile}")
    if args.tls_enforce:
        import os

        os.environ["FUSION_BENCH_TLS_ENFORCE"] = "1"
        if not args.ssl_certfile or not args.ssl_keyfile:
            print("WARNING: --tls-enforce set but no TLS certificates provided. HTTP requests will be rejected.")
    print(f"Starting Fusion-Bench API server on {args.host}:{args.port}...")
    uvicorn.run(
        "fusion_bench.api.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        **ssl_kwargs,
    )


def cmd_bench_site(args):
    """Manage bench-site web UI (dev/build/deploy/stats/retry-pending)."""
    import subprocess

    if args.action == "retry-pending":
        import asyncio
        import logging

        from .reporter.bench_site import BenchSiteSubmitter

        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
        submitter = BenchSiteSubmitter(api_url=args.api_url)
        results = asyncio.run(submitter.submit_spooled(limit=args.limit))
        if not results:
            print(f"No pending submissions in {submitter.spool_dir}")
            return
        counts = {
            status: sum(r.get("status") == status for r in results) for status in ("created", "duplicate", "failed")
        }
        for result in results:
            print(f"  {result['status']}: {Path(result['file']).name} {result.get('url') or result.get('detail', '')}")
        print(
            f"Retried {len(results)}: {counts['created']} created, {counts['duplicate']} duplicate, {counts['failed']} failed"
        )
        if counts["failed"]:
            raise SystemExit(1)
        return

    bench_site_dir = Path(__file__).resolve().parent.parent / "bench-site"

    if not bench_site_dir.exists():
        print(f"Error: bench-site directory not found at {bench_site_dir}")
        sys.exit(1)

    if args.action == "dev":
        port_args = ["--port", str(args.port)]
        print(f"Starting bench-site dev server on port {args.port}...")
        print(f"  cd {bench_site_dir} && npm run dev -- --port {args.port}")
        subprocess.run(["npm", "run", "dev", "--", *port_args], cwd=str(bench_site_dir))

    elif args.action == "build":
        print("Building bench-site for production...")
        subprocess.run(["npm", "run", "build"], cwd=str(bench_site_dir), check=True)
        print("Build completed successfully.")

    elif args.action == "deploy":
        deploy_args = []
        if args.skip_build:
            deploy_args.append("--skip-build")
        if args.skip_restart:
            deploy_args.append("--skip-restart")
        print("Deploying bench-site to production...")
        subprocess.run(["bash", "./deploy.sh", *deploy_args], cwd=str(bench_site_dir), check=True)

    elif args.action == "stats":
        from .reporter.bench_site_db import BenchSiteDB

        db = BenchSiteDB()
        try:
            s = db.stats()
            print("\nBench-Site Database Stats:")
            print(f"  Database path:  {s['database_path']}")
            print(f"  Total entries:  {s['total_entries']}")
            print(f"  Unique models:  {s['unique_models']}")
            print(f"  Unique chips:   {s['unique_chips']}")
        finally:
            db.close()


def cmd_baseline(args):
    from .core.models import EvalLevel
    from .storage.baseline_store import BaselineStore

    store = BaselineStore()
    try:
        if args.action == "list":
            baselines = store.list_baselines(model=args.model or None)
            if not baselines:
                print("No baselines found.")
                return
            for bl in baselines:
                print(
                    f"  {bl['name']:<20} model={bl.get('model', '')} level={bl.get('level', '')} metrics={bl.get('metrics', {})}"
                )
        elif args.action == "set":
            if not args.name:
                print("Error: --name required for set")
                return
            store.set_baseline(
                name=args.name,
                model=args.model,
                executor_key=args.executor,
                level=EvalLevel(args.level),
                metrics={},
            )
            print(f"Baseline '{args.name}' set for model={args.model}")
        elif args.action == "diff":
            if not args.name:
                print("Error: --name required for diff")
                return
            diff = store.diff(
                name=args.name,
                model=args.model,
                executor_key=args.executor,
                level=args.level,
                current_metrics={},
            )
            for metric, info in diff.get("diffs", {}).items():
                print(f"  {metric}: {info.get('delta', 'N/A')} [{info.get('direction', 'N/A')}]")
        elif args.action == "delete":
            if not args.name:
                print("Error: --name required for delete")
                return
            store.delete_baseline(name=args.name)
            print(f"Baseline '{args.name}' deleted.")
        elif args.action == "seed":
            created = store.seed_default_baselines(overwrite=args.overwrite)
            if created:
                print(f"Seeded {len(created)} default baseline(s):")
                for bid in created:
                    print(f"  {bid}")
            else:
                print("No new baselines seeded (already exist).")
    finally:
        pass


def cmd_schedule(args):
    from .orchestrator.scheduler_engine import SchedulerConfig, ScheduleStore

    store = ScheduleStore()
    try:
        if args.action == "list":
            schedules = store.list_schedules()
            if not schedules:
                print("No schedules found.")
                return
            for s in schedules:
                status = "ON" if s.enabled else "OFF"
                print(f"  [{status}] {s.schedule_id:<16} {s.name:<20} cron={s.cron} model={s.model}")
        elif args.action == "add":
            if not args.name:
                print("Error: --name required for add")
                return
            cfg = SchedulerConfig(
                schedule_id=f"sched-{id(args):x}",
                name=args.name,
                cron=args.cron,
                model=args.model,
                executor_key="speed",
                level="L1",
                params={},
                enabled=True,
            )
            store.add(cfg)
            print(f"Schedule '{args.name}' added: {args.cron}")
        elif args.action == "toggle":
            if not args.id:
                print("Error: --id required for toggle")
                return
            cfg = store.get(args.id)
            if cfg:
                store.toggle(args.id, enabled=not cfg.enabled)
                print(f"Schedule {args.id} toggled to {'ON' if not cfg.enabled else 'OFF'}")
            else:
                print(f"Schedule {args.id} not found.")
        elif args.action == "delete":
            if not args.id:
                print("Error: --id required for delete")
                return
            store.delete(args.id)
            print(f"Schedule {args.id} deleted.")
    finally:
        pass


def cmd_dataset(args):
    from .storage.dataset_store import DatasetStore

    store = DatasetStore()
    try:
        if args.action == "list":
            datasets = store.list_datasets()
            if not datasets:
                print("No datasets found.")
                return
            for ds in datasets:
                print(f"  {ds['id']:<16} {ds['name']:<20} items={ds.get('item_count', 0)}")
        elif args.action == "create":
            if not args.name:
                print("Error: --name required for create")
                return
            ds_id = store.create(name=args.name, items=[], description="", format="json")
            print(f"Dataset '{args.name}' created: {ds_id}")
        elif args.action == "delete":
            if not args.id:
                print("Error: --id required for delete")
                return
            store.delete(args.id)
            print(f"Dataset {args.id} deleted.")
        elif args.action == "load":
            if not args.file or not args.format or not args.name:
                print("Error: --file, --format, --name required for load")
                return
            from .storage.dataset_store import SUPPORTED_FORMATS

            if args.format not in SUPPORTED_FORMATS:
                print(f"Error: unsupported format '{args.format}'. Use: {', '.join(SUPPORTED_FORMATS)}")
                return
            ds_id = store.load_dataset_file(args.file, args.format, args.name)
            if ds_id:
                print(f"Dataset '{args.name}' loaded: {ds_id}")
            else:
                print("Error: load failed (see logs). Check file path and format.")
    finally:
        pass


def cmd_backup(args):
    from .storage.backup import DataBackup

    backup = DataBackup()
    if args.action == "create":
        path = backup.backup(label=args.label)
        print(f"Backup created: {path}")
    elif args.action == "list":
        backups = backup.list_backups()
        if not backups:
            print("No backups found.")
            return
        for b in backups:
            print(f"  {b['label']:<20} path={b['path']}")
    elif args.action == "restore":
        backup.restore(label=args.label, db_name=args.db)
        print(f"Restored from backup: {args.label}")


def cmd_api_key(args):
    import logging

    log = logging.getLogger(__name__)
    log.info("api-key command invoked (retired)")
    print(
        "API keys are now issued by fusion-identity.\n"
        "  POST /api/v1/tenants/{tenant_id}/api-keys\n"
        "Set FUSION_IDENTITY_URL (default http://127.0.0.1:11470) and\n"
        "FUSION_IDENTITY_SERVICE_TOKEN in your environment.\n"
        "Local api_keys/user_roles tables have been retired (issue #16)."
    )


def cmd_cache(args):
    import logging

    log = logging.getLogger(__name__)
    cache = BenchmarkCache()
    try:
        if args.action == "stats":
            s = cache.stats()
            print(f"total_entries: {s['total_entries']}")
            for m in s.get("models", []):
                print(f"  {m['model']}: {m['cnt']}")
            log.info("Cache stats: %s entries", s["total_entries"])
        elif args.action == "clear":
            count = cache.clear(model=args.model, task=args.task)
            print(f"cleared: {count}")
            log.info("Cleared %s cache entries (model=%s task=%s)", count, args.model, args.task)
    finally:
        cache.close()


def cmd_judge(args):
    import asyncio
    import logging

    from .judge.config import JudgeConfig
    from .storage.judge_store import JudgeStore

    log = logging.getLogger(__name__)

    if args.judge_action == "sxs":
        return asyncio.run(_cmd_judge_sxs(args))

    store = JudgeStore()
    try:
        action = args.judge_action
        if action == "create":
            criteria = [c.strip() for c in args.criteria.split(",") if c.strip()]
            cfg = JudgeConfig(
                model=args.model,
                judge_type=args.type,
                weight=args.weight,
                criteria=criteria,
                rubric=args.rubric,
                temperature=args.temperature,
            )
            store.save(args.name, cfg)
            print(f"Saved judge config: {args.name} (type={cfg.judge_type}, model={cfg.model}, weight={cfg.weight})")
            log.info("Saved judge config: %s type=%s", args.name, cfg.judge_type)
        elif action == "list":
            names = store.list()
            if not names:
                print("No judge configs.")
            else:
                for n in names:
                    print(n)
            log.info("Listed %d judge configs", len(names))
        elif action == "show":
            cfg = store.get(args.name)
            if cfg is None:
                print(f"Judge config '{args.name}' not found.")
                log.info("Judge config '%s' not found", args.name)
            else:
                print(f"name: {args.name}")
                print(f"model: {cfg.model}")
                print(f"type: {cfg.judge_type}")
                print(f"weight: {cfg.weight}")
                print(f"criteria: {cfg.criteria}")
                print(f"rubric: {cfg.rubric}")
                print(f"temperature: {cfg.temperature}")
        elif action == "delete":
            deleted = store.delete(args.name)
            print(f"Deleted judge config: {args.name}" if deleted else f"Judge config '{args.name}' not found.")
            log.info("Deleted judge config: %s (existed=%s)", args.name, deleted)
        return 0
    finally:
        store.close()


async def _cmd_judge_sxs(args):
    # SxS double-blind pairwise judge run (#18): load testset, judge pairs, persist.
    import uuid

    from .judge.sxs_config import SxSConfig
    from .judge.sxs_judge import SxSJudge
    from .storage.sxs_store import SxSStore

    testset_path = Path(args.testset)
    if not testset_path.exists():
        print(f"Error: testset not found: {testset_path}")
        sys.exit(1)
    pairs = json.loads(testset_path.read_text(encoding="utf-8"))
    if not isinstance(pairs, list):
        print("Error: testset JSON must be a list of {prompt, output_a, output_b}")
        sys.exit(1)
    session_id = args.session or f"sxs-{uuid.uuid4().hex[:8]}"
    judge = SxSJudge(SxSConfig(judge_model=args.judge_model), base_url=args.mlx_url)
    store = SxSStore()
    print(f"SxS session {session_id}: {len(pairs)} pairs (judge={args.judge_model})")
    try:
        for i, pair in enumerate(pairs):
            verdict = await judge.judge_pair(
                pair.get("output_a", ""),
                pair.get("output_b", ""),
                pair.get("prompt", ""),
            )
            vid = store.save_verdict(session_id, args.model_a, args.model_b, pair.get("prompt", ""), verdict)
            print(
                f"  pair {i + 1}: winner={verdict.winner} avg_a={verdict.avg_a:.1f} avg_b={verdict.avg_b:.1f} ({vid})"
            )
        agg = store.get_aggregate(session_id, model_a=args.model_a, model_b=args.model_b)
        print(f"\nAggregate (session {session_id}):")
        print(f"  win_rate={agg['win_rate']:.1%} loss_rate={agg['loss_rate']:.1%} tie_rate={agg['tie_rate']:.1%}")
        print(f"  avg_score_a={agg.get('avg_score_a', 0):.2f} avg_score_b={agg.get('avg_score_b', 0):.2f}")
        if args.output:
            out = {"session_id": session_id, "aggregate": agg, "verdicts": store.list_verdicts(session_id)}
            Path(args.output).write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"\nResults saved to {args.output}")
    finally:
        store.close()


def cmd_watermark(args):
    """Show public benchmark watermarks and optional comparison."""
    from .watermarks import compare, markdown_table

    print(markdown_table(args.benchmark, args.model))
    if args.score is not None:
        result = compare(args.benchmark, args.score, args.model)
        if result["watermark"] is None:
            print(f"\nNo watermark for benchmark={args.benchmark!r}; nothing to compare.")
            return
        print(
            f"\ninternal {args.score:.1%} vs watermark {result['watermark']:.1%} "
            f"-> delta {result['delta']:+.1%} ({result['verdict']}; source {result['watermark_source']})"
        )


if __name__ == "__main__":
    main()
