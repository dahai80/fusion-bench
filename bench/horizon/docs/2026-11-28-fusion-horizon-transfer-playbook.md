---
doc_id: fusion-bench/horizon-transfer-playbook
product: fusion-bench
class: platform
entry: service
doc_type: architecture
title: { zh: "fusion-horizon 迁移手册", en: "fusion-horizon transfer playbook" }
audience: engineer
status: stable
version: 0.1.0
updated: 2026-12-17
owner: "@dahai"
source_of_truth:
  - bench/horizon/docs/2026-11-28-fusion-horizon-transfer-playbook.md
---

# fusion-horizon: Compiled Orchestration at Hour Scale — Transfer Playbook and Public-Claim Draft

**Status**: DRAFT for the public watermark claim. Publication gated on the agreed trigger (public claim + third-party rerun demand). All numbers below are from reproducible artifacts in `factory-software/experiments/long-horizon/` unless marked otherwise.

**Date**: 2026-11-28

## 1. Executive summary

Long-horizon orchestration (25-step tasks, hours-scale, five fault classes) is where free-order LLM agents collapse — and where compiled workflows win decisively. Across 200+ held-out tasks on a real local model stack (MLX on Apple Silicon), the compiled flywheel (explore once → distill conditions → align vocabulary → replay statically) delivers **1.00 strict success at 0–264 tokens/task versus 0.60±0.00 for free-order orchestration at ~24,000 tokens/task — two orders of magnitude cheaper, fully transferable, and reproducible run-to-run**. No public benchmark we are aware of injects mid-run faults and scores recovery over a long horizon (see the watermark scan, `2026-11-27-terminal-bench-long-horizon-watermark.md`); this report is the claim draft for that lane.

## 2. Benchmark design

**fusion-horizon** (`experiments/long-horizon/`): 8 task templates × 25 steps × 5 fault classes (transient failure, persistent outage, payload drift, crash/kill, threshold drift). Task family generators are seeded; every structure, fault placement, and vocabulary used for evaluation is held out from the one used for exploration. Two validation predicates:

- *Lenient* (initial): final-payload well-formedness. **Shown false-positive-prone in v6** — a plan that executes zero real tools still scores 5/5.
- *Strict* (default since v6): the final compose must be grounded in at least one real upstream tool output AND score above the initial chain; error entries and unscored drift payloads do not count as evidence.

All post-v6 numbers use the strict predicate. A plan-integrity validator (`plan_integrity.py`) additionally enforces alignment bijection — work evidence alone does not prove the intended work happened (v11 lesson).

## 3. Core results

| arm (25-step, strict) | success | tokens/task | notes |
|---|---|---|---|
| static floor | 0.12 | 0 | drift kills task, no repair path |
| static + 1-shot repair | 0.375 (4B) / 0.25 (32B) | ~100 | repair-decision inversion by model |
| static + repair + degrade | **0.875** (4B) | ~100 | explicit degrade beats dynamic on success AND cost |
| dynamic (free-order, 60-step cap) | **0.00** (4B) / 0.625 (32B) | 24k–31k | 4B cannot terminate; every run burns the cap |
| **compiled (this work)** | **1.00** | **0–264** | replay + 1–2 repairs |

**Capability inversion flips with horizon.** At ~8 steps (orch-bench), a 4B model with free-order control beats a 32B (83% vs 25%) — structure beats intelligence. At 25 steps the ordering reverses (32B 62.5%, 4B 0%) — weak models cannot terminate long plans. Orchestration strategy must switch regimes with horizon length.

**Repeated-run statistics (v10, TB methodology)**: the dynamic comparator is deterministic at temperature 0 — 5 repeats produced identical results [3,3,3,3,3] over 1050 real chat calls; pass@1 = pass@5 = 0.60. Failures are structural (termination fragility), not sampling luck. The compiled arm is deterministic by construction.

**Crash recovery (resume arm)**: on the real fusion-cowork engine with kernel checkpoint receipts, a crash after the 9th committed node resumes to 9/9 replayed from receipts — `reexecuted_after_crash = 0`, `wasted_work_ratio = 0.0`, final predicate identical to the uninterrupted run.

## 4. Transfer matrix (the playbook)

The full transfer pipeline, each stage validated on held-out data:

```
explore once (dynamic, ~24k tok, 120-step budget)
  → distill conditions (one ~1.5k-tok LLM call per trajectory family)
  → align vocabulary (one ~1.5k-tok LLM call per target system)
  → replay statically (~130–260 tok/task, indefinite reuse)
```

| axis | experiment | result |
|---|---|---|
| same structure, unseen faults | v4 | 5/5 held-out, ~128 tok |
| unseen structure, shared vocabulary | v5 | 5/5, transfer_gap 0.00 — **boundary is vocabulary, not DAG shape** |
| disjoint vocabulary, no alignment | v6 | 0/5 strict — hard boundary |
| disjoint vocabulary, ONE alignment call | v7/v7b | 5/5 + 20/20 sweep — **boundary is tool NAMES, not semantics** (~1.5k tok crosses it) |
| 20 unseen structures × scrambled vocabularies | v8 | **100/100** strict, 0 alignment failures, 78–208 tok |
| 20 structures × 10 fresh fault seeds (200–209) | v9 | **200/200** strict, 0 alignment failures, 0–264 tok |
| real cowork registry vocabulary (24 nodes, production descriptions) | v11 | 10/10 strict, alignment bijective at 2640 tok |

The v8+v9 numbers meet the pre-registered public-claim bar (≥20 structures × 10 fault seeds × strict predicate) on both axes. Alignment is seed-stable and bijection-enforced (structural validator, not just output predicate).

## 5. Real-system validation

Synthetic-payload results transfer to the real product stack (fusion-cowork `WorkflowEngine` + real registry nodes over real files):

- **v12**: full flywheel on the real engine (`file_input → filter → file_output`) — explore 3/3 recorded by the production `TrajectoryRecorder`, one real MLX condition-extraction call, held-out replay 2/2 byte-verified.
- **v13**: real fan-out/fan-in DAG (`file_input → filter + loop → merge → file_output`) after the #638 fix — the recorded DAG shape (instance ids + upstream lists) survives compile; replay 2/2 byte-verified.
- **v14**: compile-side deterministic port routing (recorded input bindings, not LLM-inferred) — the experiment-side port adapter was deleted and replay still passes 2/2. Zero experiment-only code remains on the replay path.

Two real product gaps were found by this validation and fixed upstream in fusion-cowork (issues/PRs #638 → #639, #646, #649): DAG linearization in `plan_to_workflow`, and instance-identity collapse in trajectory records. Validation-grade benchmarks that run the real product path pay for themselves in product bugs.

## 6. Productization

The compiled flywheel is productized in fusion-cowork (all merged, CI-verified):

- `trajectory/cond_distill.py` — condition-DSL extraction + `plan_to_workflow` (DAG shape, instance identity, port routing, skip_if inversion)
- `trajectory/compile.py` — `steps_from_jsonl` / `steps_from_snapshot` / `compile_workflow`
- Compile surfaces: engine API, `POST /api/trajectory/compile` (#628), DeskRPC `desk.workflow.compile` (#633), web UI entry (#636)
- Kernel checkpoint receipts give crash-resume replay semantics (#470 line)
- Full suite 3536 passed at time of writing; deterministic port routing validated end-to-end (v14)

## 7. Reproducibility

- **Models**: real local inference only — mlx-community Qwen3.5-4B and Qwen3-32B-4bit via fusion-mlx (`:11434`, OpenAI-compatible). No mocked LLM anywhere in the numbers above.
- **Third-party reruns**: the harness chat path is provider-agnostic — any OpenAI-compatible endpoint works via `HORIZON_LLM_BASE` / `HORIZON_LLM_API_KEY` env (`validate_adapter.py`, validated with real calls against fusion-mlx direct and the fusion-gateway routed endpoint). Download models via `https://hf-mirror.com`.
- **Artifacts** (kept, not cleaned): `results_v2…v13.json`, `logs_v*.log`, `traj_v12/`, `traj_v13/`, `real_node_catalog.tsv`, `results_adapter.json`.
- **Determinism**: compiled arms are deterministic at temperature 0; dynamic arms measured with repeated-run statistics (v10).
- Suite port to fusion-bench `suites/horizon/` is a mechanical move (~4 files), gated on the publication trigger; the plan-integrity validator ships with it.

## 8. Threats to validity

1. **Synthetic payload semantics**: v4–v11 execute a simulated tool layer (scored payloads). v12–v14 close this for the linear and DAG real-engine paths, but the 200/200 v9 matrix is synthetic-payload based. State this explicitly in any public claim.
2. **Injective-but-wrong alignment**: the structural validator enforces bijection, not semantic correctness — a wrong-but-injective mapping still passes (v11 residual limit). A semantic check is future work.
3. **Lenient-predicate history**: result tables before v6 used the lenient predicate; numbers are comparable only within a table. All claim-bearing numbers are strict.
4. **Single hardware/model family**: MLX on Apple Silicon, Qwen family. Cross-model-family reruns are enabled by the adapter but not yet measured.
5. **Exploration cost amortization**: the ~24k-token exploration is paid once per family and distilled away; claims about ongoing cost must say "per replayed task".

## 9. Public-claim checklist

| item | status |
|---|---|
| ≥20 structures × 10 fault seeds, strict predicate (both axes) | ✅ v8 + v9 (100/100 + 200/200) |
| repeated-run statistics for the comparator | ✅ v10 (deterministic, pass@1 = pass@5) |
| real-vocabulary validation | ✅ v11 (24 production nodes, bijective) |
| real-engine end-to-end (linear + DAG, zero adaptation) | ✅ v12–v14 |
| third-party rerun-ability (OpenAI-compatible adapter) | ✅ validate_adapter.py, 3 real calls |
| plan-integrity validator | ✅ plan_integrity.py |
| productization merged (compile surfaces) | ✅ #618/#620/#622/#625/#628/#633/#636/#639/#646/#649 |
| suite port to fusion-bench | ⏳ gated on publication trigger (mechanical, ~1 session) |
| cross-model-family rerun measurement | ⏳ optional, adapter enables it |

**Claim sentence this licenses (draft)**: "On a 25-step fault-injected orchestration benchmark with strict evidence-anchored scoring, compiled workflows (explore once, distill, align, replay) achieve 1.00 success on 200 held-out tasks at 0–264 tokens per task, versus 0.60 ± 0.00 for free-order LLM orchestration at ~100× the token cost — with the boundary of transferability being tool naming, crossed by a single ~1.5k-token alignment call, and the full chain validated end-to-end on a real workflow engine."
