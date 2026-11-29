---
doc_id: fusion-bench/swe-capability-spec
product: fusion-bench
class: platform
entry: service
doc_type: architecture
title: { zh: "公开代码能力基准规范", en: "Public Code Capability Score Spec" }
audience: engineer
status: draft
version: 1
updated: 2026-11-29
owner: "@dahai"
source_of_truth:
  - fusion_bench/swe_capability/subset.py
  - fusion_bench/swe_capability/runner.py
  - fusion_bench/swe_capability/report.py
---

# Public Code Capability Score — Metric Matrix M1 (issue #74)

## Intent

Publish a defensible public code-capability score for models served by
fusion-mlx, answering "can this model actually deliver code in real repos —
not toy prompts?" with the same honesty contract as the durability report
(issue #70): real runs only, `insufficient` over estimation, third-party
verifiable.

## Dataset and subset

- **Source dataset**: `ByteDance-Seed/Multi-SWE-bench` (per-repo JSONLs;
  Java/Go/Rust — matches non-Python delivery templates). Downloaded via
  `https://hf-mirror.com` (mirror policy).
- **Published subset**: `bench/swe-capability/subset-v1.json` — 100 instances,
  deterministic selection: per-language proportional allocation with
  largest-remainder rounding (pool: go 31, java 48, rust 107 → go 17,
  java 26, rust 57), seeded shuffle (`seed: 74`) over the sorted instance
  list. Every source file is pinned by sha256 in the manifest; CI recomputes
  the subset from re-downloaded sources and fails on drift.
- Instance patches are **not** committed — only instance ids, repo, language,
  and source-file provenance.

## Metric

- **resolved_rate** — fraction of subset episodes marked `resolved` by the
  **official Multi-SWE-bench docker harness** (ByteDance-Seed/Multi-SWE-bench).
  fusion-bench never reimplements SWE-bench evaluation semantics; the runner
  (`fusion_bench/swe_capability/runner.py`) is fail-loud: missing harness,
  missing docker daemon, harness exit error, or unparseable verdict all raise.
- **Sufficiency floor**: `MIN_EPISODES = 5`. Below the floor the metric
  publishes as `insufficient` (`value: null`) — never estimated. Per-language
  rollups inherit the same floor.

## Execution model (two stages, per #76)

The upstream harness is an **evaluation** harness only — it applies
pre-generated patches in docker and reports resolved/unresolved. Generation
is ours:

1. **Generation**: per-instance prompt built from the pinned dataset row's
   issue text, sent to the model via the gateway; patches land in upstream
   `patch_files` format (`{org, repo, number, fix_patch}`). Default is a
   single-shot generator (an honest, weak floor); `generate_fn` accepts an
   agentic replacement.
2. **Evaluation**: `python -m multi_swe_bench.harness.run_evaluation
   --config <json>` in the checkout (`FUSION_MSW_HARNESS`, now the
   `multi-swe-bench` org — the old `ByteDance-Seed` URL is stale); verdicts
   come from the harness's own `final_report.json` (`resolved_ids`), never
   stdout scraping. Any subset instance missing from `submitted_ids` is a
   loud error, not a zero.

## Baselines

Planned arms, re-run monthly:

1. Local 27B MLX model (e.g. Qwen3.8-27B-4bit) via fusion-mlx gateway (:11432).
2. One cloud model via the same gateway path.

Both arms must run real docker episodes. Until the first full run completes,
the report publishes `resolved_rate` as `insufficient` with the episode
denominator visible — the report never ships a synthetic water level.

## Report

`bench/swe-capability/swe-capability-report.json` + `.md`, same shape as the
durability report: config block (model, harness, subset id/path, version,
date) + metrics block (`resolved_rate`, `per_language`). The verify gate
(`fusion-bench swe-capability verify --episodes <jsonl> --report <json>`)
recomputes from the episode rows and exits 1 on drift (tolerance 1e-9).

## Cadence

- `scripts/swe-monthly.sh` (data-owner machine): re-download sources via
  mirror, rebuild the subset, verify sha256 against the committed manifest,
  run episodes when a harness checkout is configured, verify the report,
  optionally `COMMIT=1` to push refreshed artifacts.
- `.github/workflows/swe-capability.yml` (public CI, monthly): subset
  reproducibility gate — re-download, rebuild, diff against the committed
  subset. Episode runs stay local (docker + model access).

## CLI

```
fusion-bench swe-capability subset --sources <dir> --out bench/swe-capability/subset-v1.json
fusion-bench swe-capability run --subset bench/swe-capability/subset-v1.json --model <model> --sources <dir> --out episodes.jsonl
fusion-bench swe-capability report --episodes episodes.jsonl --subset bench/swe-capability/subset-v1.json --model <model> --out bench/swe-capability
fusion-bench swe-capability verify --episodes episodes.jsonl --report bench/swe-capability/swe-capability-report.json
```
