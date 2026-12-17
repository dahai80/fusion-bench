---
doc_id: fusion-bench/horizon-tb-proposal
product: fusion-bench
class: platform
entry: service
doc_type: guide
title: { zh: "终端基准长时程故障任务提案", en: "Terminal-Bench long-horizon fault task proposal" }
audience: engineer
status: stable
version: 0.1.0
updated: 2026-12-17
owner: "@dahai"
source_of_truth:
  - bench/horizon/docs/PROPOSAL-terminal-bench-long-horizon-faults.md
---

# Proposal: Fault-Injected Long-Horizon Tasks for Terminal-Bench / Harbor

**To**: laude-institute/terminal-bench maintainers and community
**From**: the fusion-horizon team (local-first AI software factory research)
**Date**: 2026-11-28
**Status**: draft for community feedback — no claim is public yet

## Summary

Terminal-Bench measures agents on terminal tasks with anti-reward-hacking
verifiers, but the current task set scores a single episode per task: nothing
injects faults mid-run, and nothing scores recovery over a long horizon. We
built and validated a benchmark lane for exactly that — **fusion-horizon**:
25-step tasks, five fault classes injected mid-run (transient failure,
persistent outage, payload drift, crash/kill, threshold drift), strict
evidence-anchored scoring, and seeded held-out splits on every axis
(structure, fault placement, tool vocabulary).

We would like to propose this as a task family / sister suite for the
Terminal-Bench ecosystem (Harbor-runnable), and are opening this proposal
for feedback before publishing.

## The gap

On the current board (4.1, 66 tasks, 8h flat timeout), an agent either
finishes the task or does not — there is no notion of "the environment broke
halfway through." Real agentic work is exactly that: APIs flake, files drift,
processes crash, and the value an agent delivers is dominated by how it
detects and recovers. METR's horizon work shows task-length doubling every
~6 months; fault recovery over that horizon is unmeasured publicly.

## What fusion-horizon adds

1. **Mid-run fault injection, five classes** — transient failures, persistent
   outages, payload drift (shape breaks downstream consumers), hard crashes
   with checkpoint-resume semantics, and threshold drift.
2. **Strict, evidence-anchored scoring** — a well-formed final answer is not
   success. The final deliverable must be grounded in real upstream tool
   outputs; error entries and unscored payloads do not count. We show the
   lenient alternative produces 5/5 "successes" on plans that execute zero
   real tools — the same reward-hacking surface TB's verifiers already fight.
3. **Plan-integrity validation** — beyond the output predicate: an agent
   that merges 24 tool invocations onto 3 (silently skipping 21) fails the
   structural check even when its outputs look grounded.
4. **Held-out everything** — task structures, fault placements, and tool
   vocabularies are seeded and split; evaluation runs on data the agent
   (and any distillation/compilation pipeline) never saw.
5. **Recovery metrics** — re-executed-after-crash count, wasted-work ratio,
   receipts-replayed ratio, not just end-state success.

## Headline findings (to be validated by the community)

- Free-order LLM orchestration collapses at this horizon: 0.60 ± 0.00
  (deterministic across 5 repeats at temp 0, 1050 real calls) on held-out
  tasks, at ~24k tokens/task; a 4B model never terminates (0%).
- A compiled workflow — explore once, distill per-step conditions, replay
  statically with 1–2 repair calls — scores **1.00 on 200 held-out tasks
  (20 structures × 10 fault seeds) at 0–264 tokens per task**, ~100× cheaper.
- The transfer boundary is **tool naming, not task structure**: one ~1.5k-token
  vocabulary-alignment call crosses it. DAG shape transfers for free.
- Full matrix, threats to validity, and artifacts:
  https://github.com/dahai80/fusion-horizon.

## What we are asking

1. **Feedback on fit**: does a fault-injected, recovery-scored task family
   belong in Terminal-Bench proper, as a Harbor sister suite, or as a
   separate continuous benchmark with a linked leaderboard?
2. **Verifier standards**: our strict predicate is evidence-anchored; we
   would welcome scrutiny and alignment with TB's anti-reward-hacking
   verifier patterns (we believe the two approaches compose: theirs checks
   the terminal state, ours checks the work path).
3. **Task contribution path**: we are prepared to port the harness into
   Harbor-compatible tasks (the port is mechanical, ~4 files) and to adapt
   to whatever run/verifier interface the maintainers prefer.
4. **Cross-model validation**: our numbers are single-family (Qwen on MLX,
   local Apple Silicon) with an OpenAI-compatible rerun path; we want
   third-party reruns on frontier models before treating the compiled-vs-
   dynamic gap as a community watermark.

## Artifacts

- Benchmark code, results (per-version JSON + logs), and the technical
  report: https://github.com/dahai80/fusion-horizon
- Reproducibility: any OpenAI-compatible endpoint via two env vars;
  models via the HF mirror; compiled arms deterministic at temp 0
- Contact: dahai80 (GitHub) — issues on the fusion-horizon repo

*Nothing in this proposal has been publicly claimed yet; all numbers ship
with artifacts and are open to third-party rerun.*
