"""Fail-loud episode runner for the official Multi-SWE-bench docker harness (issue #74).

fusion-bench never reimplements SWE-bench evaluation semantics. Episodes run
through the official harness (ByteDance-Seed/Multi-SWE-bench, docker-based);
this adapter locates it, feeds the published subset, and collects per-instance
resolved flags. If the harness or docker is unavailable it raises — no silent
skip, no estimated scores.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

HARNESS_REPO_ENV = "FUSION_MSW_HARNESS"
HARNESS_REPO_URL = "https://github.com/ByteDance-Seed/Multi-SWE-bench"


def harness_repo() -> Path:
    """Locate the official harness checkout (env override, then well-known path)."""
    env = os.environ.get(HARNESS_REPO_ENV, "").strip()
    if env:
        path = Path(env).expanduser()
        if not (path / "multi_swe_bench").exists():
            raise FileNotFoundError(
                f"{HARNESS_REPO_ENV}={env} does not look like a Multi-SWE-bench checkout "
                f"(missing multi_swe_bench/). Clone: git clone {HARNESS_REPO_URL}"
            )
        return path
    raise FileNotFoundError(
        f"official Multi-SWE-bench harness not configured. Set {HARNESS_REPO_ENV} to a checkout of "
        f"{HARNESS_REPO_URL} — episodes must run the upstream docker harness, not a local reimplementation"
    )


def require_docker() -> str:
    docker = shutil.which("docker")
    if not docker:
        raise FileNotFoundError("docker CLI not found on PATH — Multi-SWE-bench episodes require docker")
    result = subprocess.run(
        [docker, "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=60
    )
    if result.returncode != 0:
        raise RuntimeError(f"docker daemon not reachable: {result.stderr.strip()}")
    return result.stdout.strip()


def run_episodes(
    subset_path: Path,
    model: str,
    out_path: Path,
    base_url: str | None = None,
    harness_dir: Path | None = None,
    max_workers: int = 1,
) -> list[dict]:
    """Run every instance in the published subset through the upstream harness.

    Emits one JSONL row per instance: {instance_id, lang, repo, model, resolved,
    ran_at, harness}. Fail-loud on any harness invocation error — partial output
    is written only for instances that actually completed an episode.
    """
    repo = harness_dir if harness_dir is not None else harness_repo()
    require_docker()
    subset = json.loads(Path(subset_path).read_text(encoding="utf-8"))
    instances = subset.get("instances")
    if not instances:
        raise ValueError(f"subset {subset_path} has no instances")
    base_url = base_url or os.environ.get("FUSION_MLX_URL", "http://localhost:11432/v1")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    ran_at = datetime.now(UTC).isoformat()
    for inst in instances:
        instance_id = inst["instance_id"]
        logger.info("episode: %s model=%s", instance_id, model)
        result = subprocess.run(
            [
                "python",
                "-m",
                "multi_swe_bench.run",
                "--instance",
                instance_id,
                "--model",
                model,
                "--base-url",
                base_url,
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=7200,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"harness failed for {instance_id} (exit {result.returncode}): {result.stderr.strip()[-500:]}"
            )
        resolved = _parse_resolved(result.stdout)
        if resolved is None:
            raise RuntimeError(f"harness output for {instance_id} carries no resolvable verdict; refusing to guess")
        rows.append(
            {
                "instance_id": instance_id,
                "lang": inst["lang"],
                "repo": inst.get("repo", ""),
                "model": model,
                "resolved": resolved,
                "ran_at": ran_at,
                "harness": HARNESS_REPO_URL,
            }
        )
        with open(out_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rows[-1]) + "\n")
    logger.info("episodes complete: %d/%d resolved for %s", sum(r["resolved"] for r in rows), len(rows), model)
    return rows


def _parse_resolved(stdout: str) -> bool | None:
    """Extract the harness's own resolved verdict. The upstream harness prints a
    per-instance evaluation JSON; anything unparseable returns None (fail-loud
    upstream)."""
    marker = '"resolved"'
    for line in reversed(stdout.splitlines()):
        if marker not in line:
            continue
        try:
            payload = json.loads(line[line.index("{") : line.rindex("}") + 1])
        except (ValueError, IndexError):
            continue
        value = payload.get("resolved")
        if isinstance(value, bool):
            return value
    return None
