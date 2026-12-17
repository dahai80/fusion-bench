---
doc_id: fusion-bench/horizon-suite
product: fusion-bench
class: platform
entry: service
doc_type: readme
title: { zh: "fusion-horizon 长时程编排耐久性套件", en: "fusion-horizon orchestration durability suite" }
audience: engineer
status: stable
version: 0.1.0
updated: 2026-12-17
owner: "@dahai"
source_of_truth:
  - bench/horizon/README.md
---

# fusion-horizon

Hours-scale orchestration durability benchmark: 25-step tasks, five fault
classes, strict evidence-anchored scoring, and a compiled-workflow flywheel
(explore once → distill conditions → align vocabulary → replay statically)
that achieves **1.00 success on 200 held-out tasks at 0–264 tokens per task,
versus 0.60 ± 0.00 for free-order LLM orchestration at ~100× the token
cost**.

> Status: pre-release staging. Numbers are reproducible from the artifacts in
> `results/`; the public claim is gated on publication (see
> `docs/2026-11-28-fusion-horizon-transfer-playbook.md` §9 for the checklist).

## Why

Free-order LLM agents collapse on long horizons: on 25-step tasks with
injected faults, a 32B model succeeds 62.5% at ~24k tokens per task and a 4B
model never terminates (0% at ~31k tokens). Capability ordering by model size
**flips with horizon length** — at ~8 steps structure beats intelligence
(small model wins), at 25 steps only planning survives. Compiled workflows
sidestep the regime entirely: conditions distilled from one successful
exploration replay statically with 1–2 repair calls.

No public benchmark we are aware of injects mid-run faults and scores
recovery over a long horizon. fusion-horizon fills that lane.

## Layout

```
bench/horizon/
  harness.py           arms: static / static_repair / degrade / dynamic /
                       compiled replay; provider-agnostic chat (any
                       OpenAI-compatible endpoint via HORIZON_LLM_BASE +
                       HORIZON_LLM_API_KEY, default fusion-mlx)
  tasks.py             task family generator: 8 templates x 25 steps x 5
                       fault classes, seeded (structure / fault / vocabulary)
  plan_integrity.py    alignment bijection + vocabulary coverage validators
  validate_adapter.py  proof the chat path is OpenAI-endpoint-agnostic
  distill_v7.py        condition distillation + vocabulary alignment
  test_*.py            offline meta-tests (oracle contamination, delivery,
                       termination class/ledger, evidence contract, dedup)
results/               per-version results JSON (v4–v13) + the delivery and
                       termination bench outputs; full run logs live in the
                       research workspace
docs/                  technical report (transfer playbook, claim checklist)
```

## Headline results

| claim | number | artifact |
|---|---|---|
| structure axis (20 unseen structures × 5 held-out) | 100/100 strict, 78–208 tok/task | `results/results_v8.json` |
| fault-seed axis (20 × 10 fresh seeds) | 200/200 strict, 0 alignment failures | `results/results_v9.json` |
| dynamic comparator, 5 repeats (temp 0) | identical [3,3,3,3,3] — pass@1 = pass@5 = 0.60 | `results/results_v10.json` |
| real production vocabulary (24 nodes) | 10/10 strict, bijective alignment | `results/results_v11.json` |
| real workflow engine, end-to-end | replay 2/2 byte-verified, zero adaptation | `results/results_v13.json` |
| crash recovery (kernel receipts) | 9/9 replayed, 0 re-executed, wasted work 0.0 | resume arm (report §3) |

## Running

```bash
# any OpenAI-compatible endpoint; defaults to fusion-mlx on :11434
export HORIZON_LLM_BASE=http://localhost:11434/v1
export HORIZON_LLM_API_KEY=...

cd bench/horizon
python validate_adapter.py     # proves the endpoint path works (real calls)
python harness.py              # static floor, deterministic
python distill_v7.py           # distillation + alignment flywheel

# offline meta-tests (no endpoint needed)
pytest bench/horizon -q
```

Models: `mlx-community/Qwen3.5-4B-MLX-4bit`, `mlx-community/Qwen3-32B-4bit`
(download via `https://hf-mirror.com`). Cross-model-family reruns need only
the two env vars above.

## Scoring

Two predicates exist; **all claim-bearing numbers use the strict predicate**:

- *lenient* (historical): final-payload well-formedness — shown
  false-positive-prone (a plan executing zero real tools scores 5/5)
- *strict* (default): final compose must be grounded in ≥1 real upstream
  tool output AND score above the initial chain; errors and unscored drift
  payloads are not evidence

`plan_integrity.py` adds structural validation the output predicate cannot
do: an alignment remap must be injective, and the aligned plan must cover
the target vocabulary. Non-injective alignments fail loudly instead of
silently replaying 3 tools 18 times.

**Oracle-contamination meta-tests** (`test_oracle_contamination.py`,
8 cases, `pytest bench/horizon/test_oracle_contamination.py`): the success oracle is
part of the measurement, so it is pinned against known-bad states — compose-only
fabrication, unscored/None payloads, skipped/missing compose, v2 drift payloads
without a `score` key, error-only histories, all-contributors-skipped, and a
negative control (legitimate chain must pass). Any future predicate change that
reintroduces the v5 false-positive class fails the suite. Rationale: see the
research report "Oracle contamination in agent benchmarks" (2026-12-06,
factory-research workspace)
(a success oracle reading a channel inside the fault/agent surface is itself part
of error propagation).

**Delivery-completeness axis** (`delivery.py`, `test_delivery.py`,
4 cases, `pytest horizon/test_delivery.py`): following SWE-CoWork (arXiv
2611.20218) — leading agents pass ~63% of fail-to-pass tests but complete fewer
than 8% of full assignments — tasks may declare `Requirement`s revealed only by
specific steps' outputs (colleague sources) that must additionally be mentioned
in the `compose_reply` artifact. `delivered(task, outputs)` = task success AND
full requirement recovery AND reply mentions; `delivery_gaps` separates
`missing_recovery` (source never consulted) from `missing_in_reply` (recovered
but not handed off). `check_success` is unchanged; the axis is additive, so
existing arms keep their baselines.

**Terminal-class measurement** (`harness.terminal_class`, `test_termination_class.py`,
3 cases): dynamic-arm rows carry a `handoff` flag (compose_reply executed) and
`terminal_class` partitions outcomes into `delivered_ok` / `task_failed` /
`termination_failure` — the last being the 2026-12-06 delivery-bench mode where
ALL steps run correctly but the handoff is never declared (54 invalid picks,
~13.5K tokens, no compose_reply). `run_suite` aggregates a
`termination_failure_rate` per arm alongside `success_rate`, so the two axes
stop collapsing into one number.

**Termination state-ledger arms** (`run_dynamic(ledger=...)`,
`test_termination_ledger.py`, 3 cases, `results_termination_bench.json`):
additive per-turn state note — `state` (plain-language done/remaining
enumeration) and `instruct` (+ explicit stop instruction). On the delivery
bench (2 models x 2 seeds, temp 0): the state arm eliminates the llama-8B
non-terminating failure (2/2 termination_failure at 60 turns -> 2/2
delivered_ok at 12 turns, -72% tokens) while the instruct arm flips the same
model to premature termination (handoff on turn 1, nothing executed).
Descriptive state beats imperative nudges; both failure axes are real.

**Evidence contract on delivery claims** (`delivery.validate_claim_evidence`,
`test_evidence_contract.py`, 5 cases): a handoff claim is valid only when
every requirement cites a source step that executed BEFORE compose_reply AND
whose payload reveals it. Mechanical rejections: no evidence cited at all
(premature claim — the instruct-arm bench failure mode is rejected with
`no_executed_source`), fabricated refs (cited source does not reveal the
requirement), recovery after the reply, unclaimed requirements. Backstop for
arXiv 2610.09286 (No Trace, No Claim): claims must be checkable against
recorded state, not asserted.

## Honest limits

1. v4–v11 run a simulated tool layer (scored payloads); v12–v14 validate the
   real-engine path (linear + DAG, zero adaptation), but the 200/200 matrix
   is synthetic-payload based.
2. The validator enforces bijection, not semantic correctness — a wrong but
   injective mapping still passes.
3. Single hardware (Apple Silicon MLX) and model family (Qwen). Reruns on
   other providers are enabled but not yet measured.
4. Exploration cost (~24k tokens) is paid once per family and distilled
   away; ongoing-cost claims are per replayed task.

Full analysis, transfer matrix, and threats to validity:
`docs/2026-11-28-fusion-horizon-transfer-playbook.md`.

Proposal to bring fault-injected, recovery-scored tasks to the Terminal-Bench
ecosystem: [harbor-framework/terminal-bench-1#1481](https://github.com/harbor-framework/terminal-bench-1/issues/1481),
with two exemplar tasks ported into TB format as
[PR #1482](https://github.com/harbor-framework/terminal-bench-1/pull/1482)
(`flaky-api-pipeline`, `crash-resume-checkpoint` — both deterministic,
pytest-graded with evidence-anchored verifiers). Those two tasks are mirrored
in this repo under `tb_tasks/` (see `tb_tasks/README.md`); their offline
end-to-end grader tests run with `pytest bench/horizon/test_tb_tasks.py -q`.
