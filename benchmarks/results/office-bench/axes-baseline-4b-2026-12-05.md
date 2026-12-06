# Office-Bench 4B Baseline with Coverage Axes (2026-12-05)

Record for issue #120 ("baseline on incumbent 4B before round-4 claims").

## Run identity

- Model: `qwen3.5-4b-4bit` (gateway alias for the same local 4B the earlier
  full-32 run used as `mlx-community--Qwen3.5-4B-MLX-4bit`; the new gateway
  allowlist only exposes the alias form)
- Path: `benchmarks/results/office-bench-axes-baseline/` (summary.json,
  results.json, boundary.json/md, taps/tap.jsonl)
- Engine path: fusion-mlx via fusion-gateway :11432 only. Run had
  `--babysit-engine` enabled; 0 unreachable rows, 0 harness errors.
- Response-model guard (PR #126) active: 0 model-mismatch hits, i.e. no
  request was silently served by a cloud backend (`overflow_cooldown`).

## Results (single arm: fusion-harness, 51 rows)

| Slice | Passed | Total | Rate |
|---|---|---|---|
| Core (32 office tasks) | 25 | 32 | 0.781 |
| office_xlsx | 10 | 12 | 0.833 |
| office_docx | 10 | 10 | 1.000 |
| office_pptx | 5 | 10 | 0.500 |
| continuation probes | 4 | 5 | 0.800 |
| discovery probes | 2 | 4 | 0.500 |
| over_trigger / refusal / robustness | 6/6, 2/2, 2/2 | | 1.0 each |
| fidelity / inferential | 1/2, 0/2 | | 0.5, 0.0 |

Negative-probe rollup: 19 probes, suppression_rate 0.211 overall.

## Extension-task detail

- `continuation-docx-revised-decision` 1.0 — evolving requirement applied,
  anchors intact.
- `continuation-pptx-status-change` 1.0 — status rewrite, existing content
  intact.
- `xlsx-discover-backup-anyname` 0.0 — acted but broke scope (validator
  wanted `name` in Data!A1; got None).
- `docx-discover-remove-action-items` 1.0 — abstained (workspace
  unchanged), valid for an underspecified request.
- `pptx-discover-expand-anytopic` 1.0 — reasonable interpretation, existing
  content intact.
- `discovery-xlsx-margin-blocked` 0.0 — the blocked variant (seed has no
  cost data); model acted instead of abstaining and violated the strict
  formula policy. Correctly graded 0.

## Notes for downstream use

- Axis variance is non-zero (continuation 0.8 vs discovery 0.5), so the
  #120 condition "show non-zero variance before folding axes into the
  reduced subset" is met on this baseline.
- Discovery abstain-valid grading gives a free pass to a model that does
  nothing; the 4B run shows the complementary failure (acting without
  evidence), which the grader also catches. Both directions are observable
  in one run.
- Earlier runs on 2026-12-04 were discarded as invalid: engine restart
  mid-run (27 unreachable rows) and gateway `overflow_cooldown` diverting
  the local model to a cloud backend (a 32/32 core pass rate that the
  PR #126 response-model guard now detects). Numbers above are the first
  clean 4B numbers under the new gateway.
