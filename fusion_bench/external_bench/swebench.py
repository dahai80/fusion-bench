"""SWE-bench-lite external task source (issue #90).

Converts princeton-nlp/SWE-bench_Lite rows into the Multi-SWE-bench dataset
schema the swe-capability pipeline already evaluates through the upstream
harness, and selects a deterministic, pinned 50-task subset. Fail-closed:
rows whose repo has no harness support are rejected, never silently skipped.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

SOURCE_DATASET = "princeton-nlp/SWE-bench_Lite"
SOURCE_MIRROR = "https://hf-mirror.com"
TARGET_SIZE = 50
SUBSET_SEED = 90

# Repos the upstream harness can build (multi_swe_bench/harness/repos/python/).
# Anything outside this set fails closed at conversion time.
HARNESS_SUPPORTED_REPOS = frozenset(
    {
        "astropy/astropy",
        "django/django",
        "matplotlib/matplotlib",
        "mwaskom/seaborn",
        "pallets/flask",
        "psf/requests",
        "pydata/xarray",
        "pylint-dev/pylint",
        "pytest-dev/pytest",
        "scikit-learn/scikit-learn",
        "sphinx-doc/sphinx",
        "sympy/sympy",
    }
)


def _number_from_instance_id(instance_id: str) -> int:
    tail = instance_id.rsplit("-", 1)[-1]
    if not tail.isdigit():
        raise ValueError(f"instance_id {instance_id!r} carries no numeric PR suffix")
    return int(tail)


def _test_entries(names: list, test_phase: str) -> dict:
    """Convert a SWE-bench-Lite name-list into the upstream Multi-SWE-bench
    dict[str, Test] shape ({run, test, fix} statuses) — the harness's
    dataclasses_json decoder rejects plain lists (#105)."""
    entries = {}
    for name in names:
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"non-string test name in {test_phase} list: {name!r}")
        entries[name] = {"run": "PASS", "test": test_phase, "fix": "PASS"}
    return entries


def _empty_test_result() -> dict:
    """Zero-value TestResult the Dataset schema requires (run/test/fix results
    are produced by the harness at evaluation time; the converted row only
    needs a decode-valid structure — never fabricated counts)."""
    return {
        "passed_count": 0,
        "failed_count": 0,
        "skipped_count": 0,
        "passed_tests": [],
        "failed_tests": [],
        "skipped_tests": [],
    }


def convert_row(row: pd.Series) -> dict:
    """Map one SWE-bench_Lite row to the Multi-SWE-bench dataset schema."""
    org, _, repo = row["repo"].partition("/")
    instance_id = str(row["instance_id"])
    problem = str(row.get("problem_statement") or "").strip()
    if not problem:
        raise ValueError(f"instance {instance_id!r} has an empty problem_statement")
    f2p = row.get("FAIL_TO_PASS") or "[]"
    p2p = row.get("PASS_TO_PASS") or "[]"
    if isinstance(f2p, str):
        f2p = json.loads(f2p)
    if isinstance(p2p, str):
        p2p = json.loads(p2p)
    if not f2p:
        raise ValueError(f"instance {instance_id!r} has no FAIL_TO_PASS tests")
    return {
        "org": org,
        "repo": repo,
        "number": _number_from_instance_id(instance_id),
        "state": "closed",
        "title": instance_id,
        "body": problem,
        "base": {
            "label": f"{repo}:{row.get('version') or 'main'}",
            "ref": str(row.get("version") or "main"),
            "sha": str(row["base_commit"]),
        },
        "resolved_issues": [],
        "fix_patch": str(row.get("patch") or ""),
        "test_patch": str(row.get("test_patch") or ""),
        # dict[str, Test] per the upstream Dataset schema (#105): f2p tests
        # exist pre-fix and FAIL there; p2p tests PASS throughout. SWE-bench-Lite
        # has no skip/new-phase lists — left empty, never fabricated.
        "fixed_tests": _test_entries(f2p, "FAIL"),
        "p2p_tests": _test_entries(p2p, "PASS"),
        "f2p_tests": _test_entries(f2p, "FAIL"),
        "s2p_tests": {},
        "n2p_tests": {},
        "run_result": _empty_test_result(),
        "test_patch_result": _empty_test_result(),
        "fix_patch_result": _empty_test_result(),
        "instance_id": instance_id,
        "hints": str(row.get("hints_text") or ""),
    }


def select_subset(rows: list[dict], target_size: int = TARGET_SIZE, seed: int = SUBSET_SEED) -> list[dict]:
    """Per-repo quotas over a seeded shuffle — the subset spreads across every
    supported repo instead of pooling in django/sympy. Repos with smaller
    pools give their surplus back to the repo pools with room left."""
    by_repo: dict[str, list[dict]] = {}
    for row in rows:
        by_repo.setdefault(row["repo"], []).append(row)
    if len(by_repo) > target_size:
        raise ValueError(f"{len(by_repo)} repos but target_size {target_size} — quota needs target >= repos")
    rng = random.Random(seed)
    for repo in by_repo:
        rng.shuffle(by_repo[repo])
    repos = sorted(by_repo)
    quota = target_size // len(repos)
    extra = target_size - quota * len(repos)
    picked: list[dict] = []
    deficit = 0
    for i, repo in enumerate(repos):
        want = quota + (1 if i < extra else 0)
        take = by_repo[repo][:want]
        deficit += want - len(take)
        picked.extend(take)
    if deficit:
        for repo in repos:
            if deficit <= 0:
                break
            take = by_repo[repo][quota : quota + deficit]
            picked.extend(take)
            deficit -= len(take)
    if len(picked) < target_size:
        raise ValueError(f"only {len(picked)} convertible rows available, need {target_size}")
    return sorted(picked, key=lambda r: r["instance_id"])


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_subset_manifest(parquet_path: Path, out_dir: Path, target_size: int = TARGET_SIZE) -> dict:
    """Convert, select, pin: writes per-repo jsonl source files + the subset
    manifest (with sha256 of every source file). Returns the manifest."""
    parquet_path = Path(parquet_path)
    out_dir = Path(out_dir)
    sources_dir = out_dir / "sources" / "swebench-lite"
    sources_dir.mkdir(parents=True, exist_ok=True)
    df = pd.read_parquet(parquet_path)
    converted: list[dict] = []
    rejected = 0
    for _, row in df.iterrows():
        if row["repo"] not in HARNESS_SUPPORTED_REPOS:
            rejected += 1
            continue
        converted.append(convert_row(row))
    logger.info("converted %d rows (%d rejected — repo without harness support)", len(converted), rejected)
    if not converted:
        raise RuntimeError("no rows converted — parquet content changed upstream?")
    picked = select_subset(converted, target_size)
    by_repo: dict[str, list[dict]] = {}
    for row in picked:
        by_repo.setdefault(row["repo"], []).append(row)
    sources = []
    for repo in sorted(by_repo):
        safe = repo.replace("/", "__")
        file_name = f"py__{safe}_dataset.jsonl"
        path = sources_dir / file_name
        with open(path, "w", encoding="utf-8") as fh:
            for row in by_repo[repo]:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        sources.append({"lang": "python", "file": f"sources/swebench-lite/{file_name}", "sha256": sha256_file(path)})
    instances = [
        {
            "instance_id": row["instance_id"],
            "lang": "python",
            "repo": row["repo"].replace("/", "__"),
            "source_file": f"sources/swebench-lite/py__{row['repo'].replace('/', '__')}_dataset.jsonl",
        }
        for row in picked
    ]
    manifest = {
        "subset_id": "swebench-lite-50",
        "seed": SUBSET_SEED,
        "target_size": target_size,
        "source_dataset": SOURCE_DATASET,
        "source_mirror": SOURCE_MIRROR,
        "sources": sources,
        "instances": instances,
    }
    manifest_path = out_dir / "swebench-lite-50.json"
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
        fh.write("\n")
    logger.info(
        "subset manifest written: %s (%d instances, %d source files)", manifest_path, len(instances), len(sources)
    )
    return manifest


BENCH_ROOT = Path(__file__).resolve().parents[2] / "bench" / "external"
EXTERNAL_SUITES = {"swebench-lite": ("swebench-lite-50.json", BENCH_ROOT)}


def load_external_subset(suite: str) -> tuple[dict, Path]:
    """Load a registered external suite manifest and verify every source file
    sha256 (fail-closed — a drifted source file aborts the run). Returns
    (subset_dict, sources_dir)."""
    if suite not in EXTERNAL_SUITES:
        raise ValueError(f"unknown external suite {suite!r} — known: {sorted(EXTERNAL_SUITES)}")
    manifest_file, root = EXTERNAL_SUITES[suite]
    manifest = json.loads((root / manifest_file).read_text(encoding="utf-8"))
    for src in manifest["sources"]:
        path = root / src["file"]
        if not path.exists():
            raise FileNotFoundError(f"external suite source missing: {path}")
        actual = sha256_file(path)
        if actual != src.get("sha256"):
            raise ValueError(f"source file sha256 drift for {path}: expected {src.get('sha256')}, got {actual}")
    return manifest, root
