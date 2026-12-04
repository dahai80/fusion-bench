"""Reduced office-bench subsets (issue #119).

The 32 core tasks cluster into op-type categories (finer than the
task_type/app pair): tasks inside one category exercise the same document
operation (formula insert, sheet restructure, slide retitle, ...). A reduced
subset keeps one representative per category so small engines can run the
flywheel gate at ~1/3 cost without losing taxonomy coverage.

Selection and validation (reduced-v1) were done offline over historical
logs: selection signal = local 4B full-32 run (2026-12-01) + round-2 ab2
arms; validation = Spearman rank correlation of subset-mean vs full-suite
mean across 11 arms (ab2 + ab3 + local) = rho 0.924 (p < 0.001), ab3-only
holdout rho 0.883 (p = 0.020). See
benchmarks/results/office-bench/reduced-subset-validation.md.
"""

from __future__ import annotations

import logging

from .tasks import OFFICE_TASKS, OfficeTask

logger = logging.getLogger(__name__)

# Op-type taxonomy over the 32 core tasks. Partition is asserted by tests.
OFFICE_OP_TAXONOMY: dict[str, list[str]] = {
    "xlsx-formula-existing": [
        "xlsx-total-formula",
        "xlsx-average-formula",
        "xlsx-count-formula",
        "xlsx-append-row-formula",
    ],
    "xlsx-formula-strict-create": ["xlsx-strict-formula", "xlsx-labels-only-strict"],
    "xlsx-create-formula": ["xlsx-two-sheets-formulas", "xlsx-quarter-workbook"],
    "xlsx-structure": [
        "xlsx-rename-sheet",
        "xlsx-add-summary-sheet",
        "xlsx-copy-structure",
        "xlsx-new-workbook-two-sheets",
    ],
    "docx-append-existing": [
        "docx-add-section",
        "docx-append-summary",
        "docx-conclusion-section",
        "docx-merge-content",
        "docx-two-sections",
        "docx-both-edits",
        "docx-title-heading",
    ],
    "docx-create-new": ["docx-create-meeting-notes", "docx-new-multi-section", "docx-create-status-notes"],
    "pptx-append": ["pptx-add-slide", "pptx-append-closing", "pptx-four-slides", "pptx-five-slides"],
    "pptx-retitle": ["pptx-retitle", "pptx-retitle-and-add"],
    "pptx-create": ["pptx-new-deck", "pptx-new-two-section-deck"],
    "pptx-body": ["pptx-agenda-body", "pptx-body-content"],
}

# reduced-v1 (issue #119): one representative per category, chosen as the
# task whose historical mean score is closest to the full-suite mean
# (most-representative difficulty, deterministic tie-break by task id).
REDUCED_V1: list[str] = [
    "xlsx-total-formula",
    "xlsx-labels-only-strict",
    "xlsx-quarter-workbook",
    "xlsx-copy-structure",
    "docx-add-section",
    "docx-create-meeting-notes",
    "pptx-append-closing",
    "pptx-retitle",
    "pptx-new-deck",
    "pptx-agenda-body",
]

SUBSETS: dict[str, list[str]] = {"reduced-v1": REDUCED_V1}


def select_subset(name: str) -> list[OfficeTask]:
    """Return the named checked-in subset as a task list. Unknown names fail
    loudly — a typo must never silently run the full suite."""
    if name not in SUBSETS:
        raise ValueError(f"unknown office-bench subset {name!r}; available: {sorted(SUBSETS)}")
    wanted = set(SUBSETS[name])
    tasks = [t for t in OFFICE_TASKS if t.task_id in wanted]
    missing = wanted - {t.task_id for t in tasks}
    if missing:
        raise ValueError(f"subset {name!r} references unknown task ids: {sorted(missing)}")
    covered = {cat for cat, ids in OFFICE_OP_TAXONOMY.items() if wanted & set(ids)}
    uncovered = set(OFFICE_OP_TAXONOMY) - covered
    if uncovered:
        logger.warning("subset %s leaves categories without coverage: %s", name, sorted(uncovered))
    logger.info(
        "subset %s: %d tasks, %d/%d taxonomy categories covered",
        name,
        len(tasks),
        len(covered),
        len(OFFICE_OP_TAXONOMY),
    )
    return tasks
