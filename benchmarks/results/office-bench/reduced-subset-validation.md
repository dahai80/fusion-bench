# Reduced office-bench subset validation (issue #119)

Offline analysis over historical logs — zero new engine time. Ships
`--subset reduced-v1` (10 tasks, one per op-type category) as a checked-in
CLI preset (`fusion_bench/office_bench/subsets.py`).

## Method

1. **Taxonomy** — the 32 core tasks partition into 10 op-type categories
   (finer than task_type/app): `xlsx-formula-existing`, `xlsx-formula-strict-create`,
   `xlsx-create-formula`, `xlsx-structure`, `docx-append-existing`,
   `docx-create-new`, `pptx-append`, `pptx-retitle`, `pptx-create`, `pptx-body`.
2. **Selection** — per category, the task whose historical mean score is
   closest to the full-suite mean (most-representative difficulty;
   deterministic tie-break by task id). Selection signal: the local 4B
   full-32 run (2026-12-01) + round-2 ab2 arms. Validation data (ab3) was
   NOT used for selection.
3. **Validation** — Spearman rank correlation between the subset mean and
   the full-suite mean across arms (each arm = one observation), on the
   22-task core universe all historical arms share.

## Historical data caveat

ab2/ab3 arms use the earlier 22-core layout (12 xlsx + 10 pptx + 10 boundary
probes). The docx core family exists only in the local 2026-12-01 full-32 run,
so the two docx categories have single-run evidence only (no cross-arm
Spearman possible): subset docx mean 1.00 vs docx family mean 1.00 on that
run — no discrimination information, recorded honestly. The best-of-N spike
(12-03) covered 3 tasks × 3 episodes — too small for arm-level statistics.

## Selected subset (reduced-v1)

| category | task | selection mean |
|---|---|---|
| xlsx-formula-existing | xlsx-total-formula | 0.80 |
| xlsx-formula-strict-create | xlsx-labels-only-strict | 1.00 |
| xlsx-create-formula | xlsx-quarter-workbook | 0.93 |
| xlsx-structure | xlsx-copy-structure | 0.80 |
| docx-append-existing | docx-add-section | 1.00 |
| docx-create-new | docx-create-meeting-notes | 1.00 |
| pptx-append | pptx-append-closing | 0.20 |
| pptx-retitle | pptx-retitle | 0.93 |
| pptx-create | pptx-new-deck | 1.00 |
| pptx-body | pptx-agenda-body | 0.20 |

## Validation results

| set | n | Spearman rho | p |
|---|---|---|---|
| pooled (ab2 4 arms + ab3 6 arms + local 4B), 22-task core | 11 | **0.924** | < 0.001 |
| ab3-only holdout (selection never saw it), 22-task core | 6 | **0.883** | 0.020 |

Per-arm pooled observations (subset vs full-22 mean):

| arm | subset | full |
|---|---|---|
| skills15-ab2/baseline-pre | 0.708 | 0.576 |
| skills15-ab2/baseline-post | 0.708 | 0.621 |
| skills15-ab2/skill-pre | 0.750 | 0.606 |
| skills15-ab2/skill-post | 0.750 | 0.636 |
| skills15-ab3/baseline-pre | 1.000 | 1.000 |
| skills15-ab3/baseline-post | 0.875 | 0.864 |
| skills15-ab3/baseline-post-r3a | 1.000 | 0.985 |
| skills15-ab3/skill-pre | 0.875 | 0.682 |
| skills15-ab3/skill-post | 0.938 | 0.750 |
| skills15-ab3/skill-post-r3a | 0.958 | 0.909 |
| local 4B 2026-12-01 | 0.750 | 0.727 |

## Acceptance (issue #119 criteria)

- High correlation: PASS (rho 0.924 pooled; 0.883 on the ab3-only holdout).
- No taxonomy category loses all coverage: PASS (1 representative per
  category, 10/10).

## Usage

```bash
fusion-bench office-bench --subset reduced-v1            # 10 tasks, ~1/3 cost
fusion-bench office-bench                                 # full 32-task gate
```

Note: `#120` coverage axes (work-continuation, requirement-discovery) are
future categories — they are not part of this taxonomy and not represented
in reduced-v1.
