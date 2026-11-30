---
doc_id: fusion-bench/swe-capability-report
product: fusion-bench
class: platform
entry: service
doc_type: guide
title: { zh: "公共代码能力基准报告", en: "Public Code Capability Report" }
audience: engineer
status: draft
version: 1
updated: 2026-11-29
owner: "@dahai"
source_of_truth:
  - bench/swe-capability/pilot-smoke/agentic/swe-capability-report.json
  - fusion_bench/swe_capability/report.py
---

# Public code capability report (M1, issue #74)

Generated: 2026-11-29T22:37:14.962185+00:00

Model: `mlx-community--Qwen3-32B-4bit` — harness: https://github.com/multi-swe-bench/multi-swe-bench — subset: msw-v1-pilot-smoke. All numbers come from real docker episodes run by the official Multi-SWE-bench harness; `insufficient` marks metrics whose episode count is below the published sufficiency floor — never estimated.

| metric | value | num/den | status |
|---|---|---|---|
| resolved_rate | n/a | 0/4 | insufficient |
| resolved_rate[java] | n/a | 0/2 | insufficient |
| resolved_rate[rust] | n/a | 0/2 | insufficient |

Metric definition and sufficiency floor: docs/swe-capability-spec-74.md.
Recompute: `fusion-bench swe-capability verify --episodes <episodes.jsonl> --report <this file's json>`.
