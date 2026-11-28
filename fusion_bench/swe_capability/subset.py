"""Deterministic subset selection over Multi-SWE-bench source JSONLs (issue #74).

Selection is fully reproducible: per-language proportional allocation with
largest-remainder rounding, seeded shuffle of the sorted instance list, and a
manifest pinning every source file's sha256. Same inputs + same seed always
yield the same subset — CI recomputes and diffs the published manifest.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
from pathlib import Path

logger = logging.getLogger(__name__)

SUBSET_SEED = 74
SUBSET_SIZE = 100
SUBSET_ID = "msw-v1"
SOURCE_DATASET = "ByteDance-Seed/Multi-SWE-bench"
SOURCE_MIRROR = "https://hf-mirror.com"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_jsonl(path: Path) -> list[dict]:
    records = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def allocate(counts: dict[str, int], total: int) -> dict[str, int]:
    """Proportional allocation with largest-remainder rounding; every language
    with at least one instance gets at least one slot."""
    grand = sum(counts.values())
    if grand == 0:
        raise ValueError("no source instances to allocate from")
    if total > grand:
        logger.warning("requested subset size %d exceeds pool %d; using full pool", total, grand)
        return dict(counts)
    exact = {lang: n * total / grand for lang, n in counts.items()}
    alloc = {lang: int(v) for lang, v in exact.items()}
    remaining = total - sum(alloc.values())
    by_frac = sorted(exact, key=lambda lang: (exact[lang] - alloc[lang], lang), reverse=True)
    for lang in by_frac[:remaining]:
        alloc[lang] += 1
    for lang, n in counts.items():
        if n > 0 and alloc[lang] == 0:
            donor = max((name for name in alloc if alloc[name] > 1), key=lambda name: alloc[name])
            alloc[donor] -= 1
            alloc[lang] = 1
    return alloc


def select_subset(source_files: list[dict], size: int = SUBSET_SIZE, seed: int = SUBSET_SEED) -> dict:
    """Build the subset document.

    source_files: [{"lang", "path", "file", "size", "sha256"}] entries where
    "path" is the on-disk JSONL. Only the published metadata (instance ids,
    repo, source file) enters the subset — patches stay in the source dataset.
    """
    by_lang: dict[str, list[dict]] = {}
    for src in source_files:
        path = Path(src["path"])
        if not path.exists():
            raise FileNotFoundError(f"source file missing: {path}")
        digest = sha256_file(path)
        if src.get("sha256") and src["sha256"] != digest:
            raise ValueError(f"source file drift: {path} sha256 {digest} != pinned {src['sha256']}")
        for rec in load_jsonl(path):
            instance_id = rec.get("instance_id")
            if not instance_id:
                raise ValueError(f"record without instance_id in {path}")
            by_lang.setdefault(src["lang"], []).append(
                {
                    "instance_id": instance_id,
                    "lang": src["lang"],
                    "repo": rec.get("repo", ""),
                    "source_file": src["file"],
                }
            )
    counts = {lang: len(recs) for lang, recs in by_lang.items()}
    alloc = allocate(counts, size)
    rng = random.Random(seed)
    instances = []
    for lang in sorted(by_lang):
        pool = sorted(by_lang[lang], key=lambda r: r["instance_id"])
        rng.shuffle(pool)
        picked = sorted(pool[: alloc[lang]], key=lambda r: r["instance_id"])
        instances.extend(picked)
        logger.info("subset: %s %d/%d instances", lang, len(picked), len(pool))
    subset = {
        "subset_id": SUBSET_ID,
        "seed": seed,
        "target_size": size,
        "source_dataset": SOURCE_DATASET,
        "source_mirror": SOURCE_MIRROR,
        "sources": [
            {k: src[k] for k in ("lang", "source_path", "file", "size", "sha256") if k in src}
            for src in sorted(source_files, key=lambda s: (s["lang"], s["file"]))
        ],
        "pool_counts": dict(sorted(counts.items())),
        "allocation": dict(sorted(alloc.items())),
        "instances": instances,
    }
    logger.info("subset %s: %d instances from %d source files", SUBSET_ID, len(instances), len(source_files))
    return subset


def build_source_manifest(jsonl_dir: Path, max_bytes: int = 5_000_000) -> list[dict]:
    """Discover <lang>__<repo>_dataset.jsonl files under jsonl_dir and pin them."""
    out = []
    for path in sorted(Path(jsonl_dir).glob("*__*_dataset.jsonl")):
        lang = path.name.split("__", 1)[0]
        size = path.stat().st_size
        if size > max_bytes:
            logger.info("skipping oversized source: %s (%d bytes)", path.name, size)
            continue
        out.append(
            {
                "lang": lang,
                "source_path": f"{lang}/{path.name.split('__', 1)[1].rsplit('_dataset', 1)[0]}_dataset.jsonl",
                "file": path.name,
                "size": size,
                "sha256": sha256_file(path),
                "path": str(path),
            }
        )
    if not out:
        raise FileNotFoundError(f"no source JSONLs under {jsonl_dir}")
    return out
