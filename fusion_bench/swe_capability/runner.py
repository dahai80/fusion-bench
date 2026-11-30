"""Fail-loud episode runner for the official Multi-SWE-bench docker harness (issue #74, revised per #76).

fusion-bench never reimplements SWE-bench evaluation semantics. Episodes run
through the upstream harness (multi-swe-bench/multi-swe-bench, docker-based) in
two stages:

1. Generation (ours): per-instance prompt -> model via an OpenAI-compatible
   endpoint (gateway :11432) -> fix patches in upstream patch_files format
   ({org, repo, number, fix_patch}). The default generator is single-shot on
   the dataset row's issue text — an honest, intentionally weak floor; plug
   ``generate_fn`` for an agentic generator.
2. Evaluation (upstream): ``python -m multi_swe_bench.harness.run_evaluation
   --config <json>`` batch over the generated patches; per-instance verdicts
   come from the harness's own ``final_report.json`` (resolved_ids), never
   from stdout scraping.

Fail-loud on any harness invocation error — partial output is written only for
instances that actually completed an episode.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

HARNESS_REPO_ENV = "FUSION_MSW_HARNESS"
HARNESS_REPO_URL = "https://github.com/multi-swe-bench/multi-swe-bench"
GENERATION_TIMEOUT_S = 600.0


def harness_repo() -> Path:
    """Locate the official harness checkout (env override, then well-known path)."""
    env = os.environ.get(HARNESS_REPO_ENV, "").strip()
    if env:
        path = Path(env).expanduser()
        if not (path / "multi_swe_bench" / "harness").exists():
            raise FileNotFoundError(
                f"{HARNESS_REPO_ENV}={env} does not look like a Multi-SWE-bench checkout "
                f"(missing multi_swe_bench/harness/). Clone: git clone {HARNESS_REPO_URL}"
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


def parse_instance_id(instance_id: str) -> tuple[str, str, int]:
    """Split a dataset instance_id ``<org>__<repo>-<number>`` into (org, repo, number).

    Upstream report ids are ``{org}/{repo}:pr-{number}`` (pull_request.py:99);
    this parse is the bridge between the published subset and that contract.
    """
    match = re.fullmatch(r"(?P<org>[^_].*?)__(?P<repo>.+)-(?P<number>\d+)", instance_id)
    if not match:
        raise ValueError(
            f"instance_id {instance_id!r} does not match <org>__<repo>-<number> — cannot map to upstream report ids"
        )
    return match.group("org"), match.group("repo"), int(match.group("number"))


def _report_id(instance_id: str) -> str:
    org, repo, number = parse_instance_id(instance_id)
    return f"{org}/{repo}:pr-{number}"


def load_source_rows(subset: dict, sources_dir: Path) -> dict[str, dict]:
    """Index dataset rows by instance_id from the subset's pinned source files."""
    rows: dict[str, dict] = {}
    sources_dir = Path(sources_dir)
    for src in subset["sources"]:
        path = sources_dir / src["file"]
        if not path.exists():
            raise FileNotFoundError(f"source file missing: {path} — re-run the download step of scripts/swe-monthly.sh")
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                rows[rec["instance_id"]] = rec
    return rows


def _issue_text(row: dict) -> str:
    title = str(row.get("title") or "")
    body = str(row.get("body") or "")
    text = (title + "\n\n" + body).strip()
    if not text:
        raise ValueError(
            f"instance {row.get('instance_id')!r} has no title/body — single-shot generator needs issue text"
        )
    return text


_SINGLE_SHOT_PROMPT = (
    "You are fixing a bug in an open-source repository.\n"
    "Below is the issue description. Reply with ONLY the unified diff of the fix "
    "(git format), no explanations, no markdown fences.\n\n"
    "Issue:\n{issue}\n"
)


def default_generate(prompt: str, model: str, base_url: str) -> str:
    """Single-shot generation over an OpenAI-compatible endpoint (gateway :11432).
    Auth via FUSION_MLX_API_KEY when the endpoint requires it."""
    headers = {}
    api_key = os.environ.get("FUSION_MLX_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    response = httpx.post(
        f"{base_url.rstrip('/')}/chat/completions",
        headers=headers,
        json={
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.0,
        },
        timeout=GENERATION_TIMEOUT_S,
    )
    response.raise_for_status()
    content = response.json()["choices"][0]["message"]["content"]
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError(f"model {model} returned an empty patch for the single-shot prompt")
    return _strip_fence(content)


def _strip_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        first = text.find("\n")
        if first != -1:
            text = text[first + 1 :]
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return text.strip()


def generate_patches(
    subset_path: Path,
    sources_dir: Path,
    out_path: Path,
    model: str,
    base_url: str | None = None,
    generate_fn=None,
) -> tuple[list[dict], list[str]]:
    """Stage 1 — produce upstream-format patch rows for every subset instance.

    Returns (patches, failed_instance_ids). A model that cannot produce a patch
    for an instance is a benchmark RESULT (unsubmitted = unresolved), not an
    infrastructure error — it is recorded and the batch continues. Environment
    and contract errors still raise.
    """
    subset = json.loads(Path(subset_path).read_text(encoding="utf-8"))
    rows = load_source_rows(subset, sources_dir)
    base_url = base_url or os.environ.get("FUSION_MLX_URL", "http://localhost:11432/v1")
    gen = generate_fn or (lambda prompt, row: default_generate(prompt, model, base_url))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    patches = []
    failed_ids = []
    for inst in subset["instances"]:
        instance_id = inst["instance_id"]
        row = rows.get(instance_id)
        if row is None:
            raise ValueError(f"instance {instance_id!r} not found in pinned sources — subset/source drift")
        logger.info("generate: %s model=%s", instance_id, model)
        try:
            fix_patch = gen(_SINGLE_SHOT_PROMPT.format(issue=_issue_text(row)), row)
            if not str(fix_patch).strip():
                raise RuntimeError(f"generator returned an empty patch for {instance_id}")
        except Exception as exc:
            logger.error("generation failed for %s: %s", instance_id, exc)
            failed_ids.append(instance_id)
            continue
        org, repo, number = parse_instance_id(instance_id)
        patches.append({"org": org, "repo": repo, "number": number, "fix_patch": str(fix_patch)})
    with open(out_path, "w", encoding="utf-8") as fh:
        for patch in patches:
            fh.write(json.dumps(patch) + "\n")
    logger.info("patches written: %d (failed: %d) -> %s", len(patches), len(failed_ids), out_path)
    return patches, failed_ids


def _preclone_repos(repos_dir: Path, subset: dict) -> list[str]:
    """Pre-clone instance repos the harness will need. Direct git->github.com
    is flaky from some networks (Empty reply); clone via a mirror instead
    (FUSION_GIT_MIRROR, default ghfast.top). Repos already present are kept —
    the upstream harness only clones when the dir is missing."""
    mirror = os.environ.get("FUSION_GIT_MIRROR", "https://ghfast.top/").rstrip("/")
    repos_dir.mkdir(parents=True, exist_ok=True)
    cloned = []
    for inst in subset["instances"]:
        instance_id = inst["instance_id"]
        org, repo_name, _ = parse_instance_id(instance_id)
        dest = repos_dir / org / repo_name
        if (dest / ".git").exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        url = f"{mirror}/https://github.com/{org}/{repo_name}.git"
        logger.info("pre-clone %s via %s", instance_id, mirror)
        result = subprocess.run(["git", "clone", url, str(dest)], capture_output=True, text=True, timeout=1800)
        if result.returncode != 0:
            raise RuntimeError(f"pre-clone failed for {org}/{repo_name} via {mirror}: {result.stderr.strip()[-300:]}")
        cloned.append(instance_id)
    return cloned


def evaluate_patches(
    subset_path: Path,
    sources_dir: Path,
    patch_files: Path,
    workdir: Path,
    harness_dir: Path | None = None,
) -> dict:
    """Stage 2 — run the upstream docker harness over the patch files, return final_report.json."""
    repo = harness_dir if harness_dir is not None else harness_repo()
    require_docker()
    subset = json.loads(Path(subset_path).read_text(encoding="utf-8"))
    dataset_files = [str((Path(sources_dir) / src["file"]).resolve()) for src in subset["sources"]]
    workdir = Path(workdir).resolve()
    output_dir = workdir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    (workdir / "logs").mkdir(parents=True, exist_ok=True)
    (workdir / "repos").mkdir(parents=True, exist_ok=True)
    _preclone_repos(workdir / "repos", subset)
    config = {
        "mode": "evaluation",
        "workdir": str(workdir),
        "patch_files": [str(Path(patch_files).resolve())],
        "dataset_files": dataset_files,
        "force_build": False,
        "output_dir": str(output_dir),
        "specifics": [],
        "skips": [],
        "repo_dir": str(workdir / "repos"),
        "need_clone": True,
        "global_env": [],
        "clear_env": True,
        "stop_on_error": True,
        "max_workers": 4,
        "max_workers_build_image": 4,
        "max_workers_run_instance": 4,
        "log_dir": str(workdir / "logs"),
        "log_level": "INFO",
    }
    config_path = workdir / "config.json"
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "multi_swe_bench.harness.run_evaluation", "--config", str(config_path)],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=86400,
    )
    if result.returncode != 0:
        raise RuntimeError(f"upstream harness failed (exit {result.returncode}): {result.stderr.strip()[-500:]}")
    report_path = output_dir / "final_report.json"
    if not report_path.exists():
        raise RuntimeError(f"upstream harness wrote no final_report.json at {report_path} — refusing to guess verdicts")
    return json.loads(report_path.read_text(encoding="utf-8"))


def run_episodes(
    subset_path: Path,
    model: str,
    out_path: Path,
    base_url: str | None = None,
    harness_dir: Path | None = None,
    sources_dir: Path | None = None,
    workdir: Path | None = None,
    generate_fn=None,
    generator: str = "single-shot",
) -> list[dict]:
    """Generate patches (ours) then evaluate via the upstream harness; emit episode rows."""
    subset_path = Path(subset_path)
    subset = json.loads(subset_path.read_text(encoding="utf-8"))
    if sources_dir is None:
        raise ValueError(
            "sources_dir is required — the pinned dataset JSONLs feed both generation and the upstream harness"
        )
    sources_dir = Path(sources_dir)
    workdir = Path(workdir) if workdir is not None else Path("/tmp/msw-eval")
    patch_files = workdir / "patches" / "model-patches.jsonl"
    patches, failed_ids = generate_patches(
        subset_path, sources_dir, patch_files, model, base_url=base_url, generate_fn=generate_fn
    )
    if patches:
        final_report = evaluate_patches(
            subset_path, sources_dir, patch_files, workdir / "eval", harness_dir=harness_dir
        )
    else:
        # Nothing submitted — all instances are generation failures; no docker run.
        logger.warning("no patches produced — skipping upstream evaluation entirely")
        final_report = {"resolved_ids": [], "submitted_ids": []}
    resolved_ids = set(final_report.get("resolved_ids") or [])
    submitted_ids = set(final_report.get("submitted_ids") or [])
    ran_at = datetime.now(UTC).isoformat()
    rows = []
    for inst in subset["instances"]:
        instance_id = inst["instance_id"]
        expected = _report_id(instance_id)
        if instance_id in failed_ids:
            # No patch produced — unsubmitted = unresolved by definition.
            rows.append(
                {
                    "instance_id": instance_id,
                    "lang": inst["lang"],
                    "repo": inst.get("repo", ""),
                    "model": model,
                    "generator": generator,
                    "resolved": False,
                    "generation_failed": True,
                    "ran_at": ran_at,
                    "harness": HARNESS_REPO_URL,
                }
            )
            with open(out_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rows[-1]) + "\n")
            continue
        if expected not in submitted_ids:
            raise RuntimeError(
                f"instance {instance_id} (report id {expected}) missing from upstream final_report "
                f"submitted_ids — episode never ran; refusing to score it"
            )
        rows.append(
            {
                "instance_id": instance_id,
                "lang": inst["lang"],
                "repo": inst.get("repo", ""),
                "model": model,
                "generator": generator,
                "resolved": expected in resolved_ids,
                "ran_at": ran_at,
                "harness": HARNESS_REPO_URL,
            }
        )
        with open(out_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rows[-1]) + "\n")
    logger.info(
        "episodes complete: %d/%d resolved for %s",
        sum(r["resolved"] for r in rows),
        len(rows),
        model,
    )
    return rows
