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

import importlib.metadata
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path

from .agentic import _post_json

logger = logging.getLogger(__name__)

HARNESS_REPO_ENV = "FUSION_MSW_HARNESS"
HARNESS_REPO_URL = "https://github.com/multi-swe-bench/multi-swe-bench"
GENERATION_TIMEOUT_S = 600.0


HARNESS_IMPORT_PROBE = (
    "import multi_swe_bench; "
    "from multi_swe_bench.harness.repos.python import *; "
    "print(multi_swe_bench.__file__); "
    "print(getattr(multi_swe_bench, '__version__', ''))"
)


def preflight_harness_import(repo: Path) -> None:
    """Issue #103: with cwd=repo the harness checkout itself is the imported
    tree — a stale or incomplete checkout (e.g. Qiskit/ without qiskit/)
    shadows the installed package and only explodes mid-eval, costing a full
    generation stage. Self-import it up front and fail loud with remediation."""
    repo = Path(repo)
    try:
        result = subprocess.run(
            [sys.executable, "-c", HARNESS_IMPORT_PROBE],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"harness self-import preflight timed out at {repo}") from e
    if result.returncode != 0:
        raise RuntimeError(
            f"harness tree at {repo} failed self-import preflight — a stale/incomplete checkout shadows the "
            f"installed package: {result.stderr.strip()[-400:]} "
            f"Remediation: point {HARNESS_REPO_ENV} at a complete harness tree."
        )
    lines = [ln for ln in result.stdout.strip().splitlines() if ln]
    imported_from = lines[0] if lines else ""
    checkout_version = lines[1] if len(lines) > 1 else ""
    if imported_from and str(repo.resolve()) in imported_from:
        logger.warning("harness package imported from the checkout itself: %s", imported_from)
    if checkout_version:
        try:
            installed_version = importlib.metadata.version("multi-swe-bench")
        except importlib.metadata.PackageNotFoundError:
            installed_version = ""
        if installed_version and installed_version != checkout_version:
            raise RuntimeError(
                f"harness version drift: checkout at {repo} reports {checkout_version}, "
                f"installed dist reports {installed_version}. Align them (pip install -e the checkout) "
                f"or update {HARNESS_REPO_ENV}."
            )
    logger.info("harness self-import preflight passed: %s", repo)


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


def _backoff_s(attempt: int, retry_after: str | None = None) -> float:
    """Exponential backoff with jitter; honors Retry-After when the gateway
    sends one (bounded to 10 minutes so a hostile header cannot stall a run)."""
    if retry_after:
        try:
            return min(float(retry_after), 600.0)
        except ValueError:
            pass
    return 10.0 * (2**attempt) + random.uniform(0.0, 5.0)


def default_generate(prompt: str, model: str, base_url: str) -> str:
    """Single-shot generation over an OpenAI-compatible endpoint (gateway :11432).
    Auth via FUSION_MLX_API_KEY when the endpoint requires it."""
    headers = {}
    api_key = os.environ.get("FUSION_MLX_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    url = f"{base_url.rstrip('/')}/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.0,
    }
    # Transient gateway errors (429/5xx breaker trips, 401 key rotation during
    # stress tests) clear on their own — retry with bounded exponential backoff
    # + jitter, honoring Retry-After, instead of failing 100 episodes in a
    # sweep. urllib transport via _post_json (see agentic.py, #97): the local
    # gateway answered httpx chat POSTs with deterministic 503s.
    status = 0
    body = b""
    retry_after = None
    for attempt in range(5):
        try:
            status, body, retry_after = _post_json(url, headers, payload, GENERATION_TIMEOUT_S)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            if attempt >= 4:
                raise
            time.sleep(_backoff_s(attempt))
            continue
        # 404 = gateway "model not in local model set" during a fusion-mlx
        # restart — transient, retry like the other infrastructure blips (#97).
        if status in (404, 429, 500, 502, 503, 504) and attempt < 4:
            time.sleep(_backoff_s(attempt, retry_after))
            continue
        if status == 401 and attempt < 4:
            time.sleep(60.0 * (2**attempt) + random.uniform(0.0, 5.0))
            continue
        break
    if status >= 400:
        raise RuntimeError(f"chat failed with status {status}: {body[:200].decode('utf-8', errors='replace')}")
    content = json.loads(body)["choices"][0]["message"]["content"]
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
    text = text.strip()
    # git apply rejects a patch whose final line has no trailing newline
    # ("corrupt patch") — single-shot diffs must keep one.
    return text + "\n" if text else text


def generate_patches(
    subset_path: Path,
    sources_dir: Path,
    out_path: Path,
    model: str,
    base_url: str | None = None,
    generate_fn=None,
    max_workers: int = 4,
    resume: bool = False,
) -> tuple[list[dict], list[str]]:
    """Stage 1 — produce upstream-format patch rows for every subset instance.

    Returns (patches, failed_instance_ids). A model that cannot produce a patch
    for an instance is a benchmark RESULT (unsubmitted = unresolved), not an
    infrastructure error — it is recorded and the batch continues. Environment
    and contract errors still raise. Generation runs with up to max_workers
    concurrent instances (the gateway serves parallel chat requests); output
    order follows the subset order regardless of completion order.
    With resume=True, non-empty patches already in out_path are reused and
    only missing instances are generated (#105 — a crashed run must not
    re-pay a finished generation stage).
    """
    subset = json.loads(Path(subset_path).read_text(encoding="utf-8"))
    rows = load_source_rows(subset, sources_dir)
    base_url = base_url or os.environ.get("FUSION_MLX_URL", "http://localhost:11432/v1")
    gen = generate_fn or (lambda prompt, row: default_generate(prompt, model, base_url))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    def _one(inst: dict) -> tuple[str, dict | None, str | None]:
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
            return instance_id, None, str(exc)
        org, repo, number = parse_instance_id(instance_id)
        return instance_id, {"org": org, "repo": repo, "number": number, "fix_patch": str(fix_patch)}, None

    results: dict[str, tuple[dict | None, str | None]] = {}
    failed_ids = []

    def _write_checkpoint() -> list[dict]:
        # Rewrite the patches file on every completion — a killed batch keeps
        # all finished patches on disk (Rule 10 checkpoint semantics).
        patches = []
        for inst in subset["instances"]:
            patch, err = results.get(inst["instance_id"], (None, "pending"))
            if err is None:
                patches.append(patch)
        with open(out_path, "w", encoding="utf-8") as fh:
            for patch in patches:
                fh.write(json.dumps(patch) + "\n")
        return patches

    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        pending = subset["instances"]
        if resume and out_path.exists():
            done: dict[str, dict] = {}
            for line in out_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("fix_patch", "").strip():
                    done[f"{rec['org']}__{rec['repo']}-{rec['number']}"] = rec
            if done:
                for instance_id, rec in done.items():
                    if instance_id in {i["instance_id"] for i in pending}:
                        results[instance_id] = (rec, None)
                logger.info(
                    "resume: reusing %d patches from %s, generating the remaining %d",
                    len(results),
                    out_path,
                    len(pending) - len(results),
                )
                pending = [i for i in pending if i["instance_id"] not in results]
        futures = {pool.submit(_one, inst): inst["instance_id"] for inst in pending}
        for future in as_completed(futures):
            instance_id, patch, err = future.result()
            results[instance_id] = (patch, err)
            if err is not None:
                failed_ids.append(instance_id)
            _write_checkpoint()
    patches = _write_checkpoint()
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
        # Mirror and direct github are both flaky on this network — alternate
        # across attempts and clear partial clones between them.
        urls = [
            f"{mirror}/https://github.com/{org}/{repo_name}.git",
            f"https://github.com/{org}/{repo_name}.git",
        ]
        last_error = ""
        for attempt in range(4):
            url = urls[attempt % len(urls)]
            logger.info("pre-clone %s via %s (attempt %d)", instance_id, url, attempt + 1)
            result = subprocess.run(["git", "clone", url, str(dest)], capture_output=True, text=True, timeout=3600)
            if result.returncode == 0:
                break
            last_error = result.stderr.strip().replace("\n", " | ")[-400:]
            logger.warning("pre-clone %s attempt %d failed: %s", instance_id, attempt + 1, last_error)
            shutil.rmtree(dest, ignore_errors=True)
        else:
            raise RuntimeError(f"pre-clone failed for {org}/{repo_name} after 4 attempts: {last_error}")
        cloned.append(instance_id)
    return cloned


def _test_patch_files(test_patch: str) -> str:
    """Space-joined modified test files from a diff — mirrors the harness's
    get_modified_files (files touched on the b/ side, /dev/null excluded)."""
    files = []
    for line in test_patch.splitlines():
        if line.startswith("+++ b/"):
            path = line[len("+++ b/") :].strip()
            if path and path not in files:
                files.append(path)
    return " ".join(files)


# Baked into every pre-built instance image. Based on the upstream harness's
# SWEImageDefault.files() fix-run.sh template (image.py) with one deliberate
# deviation: the upstream template emits {pr.base.ref} bare as the "test
# command" between the output markers — for these instances base.ref is a
# git tag (e.g. "5.4"), so the harness's own fallback spec executes a
# nonexistent command, captures no test output, and every instance scores
# invalid/0 (live repro: cc arm 10/10 completed, 0/10 resolved, all with
# "no test results were captured" + `5.4: command not found` in fix log).
# We run the test files with plain pytest instead — the suite is
# swebench-lite (pytest-based repos only) and the harness's parse_log reads
# pytest PASSED/FAILED lines from the same log.
_FIX_RUN_TEMPLATE = """#!/bin/bash
set -uxo pipefail
git apply --whitespace=nowarn /home/fix.patch
source /opt/miniconda3/bin/activate
conda activate testbed
cd /testbed
git config --global --add safe.directory /testbed
cd /testbed
git status
git show
git -c core.fileMode=false diff {sha}
source /opt/miniconda3/bin/activate
conda activate testbed
git checkout {sha} {test_files}
git apply -v - <<'EOF_114329324912'
{test_patch}
EOF_114329324912
: '>>>>> Start Test Output'
python -m pytest {test_files} -v -rA
: '>>>>> End Test Output'
git checkout {sha} {test_files}
"""


def _prebuild_instance_images(eval_dir: Path, rows: dict[str, dict]) -> list[str]:
    """Pre-build mswebench instance images via the buildkit CLI so the
    harness's build_image() short-circuits on its local exists() check.

    Why: the harness builds with docker-py's legacy builder, which on the
    containerd image store fails to export a COPY layer taken from an
    amd64-only base on an arm64 host ("failed to export image: no match for
    platform in manifest"). The same Dockerfile builds cleanly through the
    buildkit CLI with --platform linux/amd64. The third-party harness itself
    stays untouched — it simply finds the images already present."""
    built = []
    for instance_id, row in rows.items():
        if not row.get("base") or not row.get("test_patch"):
            # Multi-SWE rows always carry base sha/ref + test_patch; rows
            # without them are not buildable SWEImageDefault instances.
            logger.info("pre-build skipped for %s: no base/test_patch", instance_id)
            continue
        org, repo, number = str(row["org"]), str(row["repo"]), int(row["number"])
        image = f"mswebench/{org}_m_{repo}".lower() + f":pr-{number}"
        probe = subprocess.run(["docker", "image", "inspect", image], capture_output=True)
        if probe.returncode == 0:
            continue
        ctx = eval_dir / org / repo / "images" / f"pr-{number}"
        ctx.mkdir(parents=True, exist_ok=True)
        test_patch = str(row.get("test_patch") or "")
        (ctx / "fix-run.sh").write_text(
            _FIX_RUN_TEMPLATE.format(
                sha=row["base"]["sha"],
                ref=row["base"]["ref"],
                test_patch=test_patch,
                test_files=_test_patch_files(test_patch),
            ),
            encoding="utf-8",
            newline="\n",
        )
        (ctx / "Dockerfile").write_text(
            f"FROM swebench/sweb.eval.x86_64.{org}_1776_{repo}-{number}:latest\nCOPY fix-run.sh /home/\n\n",
            encoding="utf-8",
            newline="\n",
        )
        logger.info("pre-build instance image %s (buildkit, linux/amd64)", image)
        result = subprocess.run(
            ["docker", "build", "--platform", "linux/amd64", "-t", image, str(ctx)],
            capture_output=True,
            text=True,
            timeout=1800,
        )
        if result.returncode != 0:
            logger.warning(
                "pre-build %s failed (harness will retry its own way): %s", image, result.stderr.strip()[-300:]
            )
            continue
        built.append(image)
    if built:
        logger.info("pre-built %d instance images: %s", len(built), ", ".join(built))
    return built


def evaluate_patches(
    subset_path: Path,
    sources_dir: Path,
    patch_files: Path,
    workdir: Path,
    harness_dir: Path | None = None,
    force_build: bool = False,
) -> dict:
    """Stage 2 — run the upstream docker harness over the patch files, return final_report.json."""
    repo = harness_dir if harness_dir is not None else harness_repo()
    preflight_harness_import(repo)
    require_docker()
    subset = json.loads(Path(subset_path).read_text(encoding="utf-8"))
    # Only feed the harness dataset files that hold at least one subset
    # instance. Stale source entries (e.g. a repo dropped during subset
    # sampling) make the harness instantiate their PRs, which have no patch
    # rows — a KeyError there kills the whole eval via stop_on_error.
    used_sources = {inst.get("source_file") for inst in subset["instances"]}
    dataset_files = [
        str((Path(sources_dir) / src["file"]).resolve()) for src in subset["sources"] if src["file"] in used_sources
    ]
    workdir = Path(workdir).resolve()
    output_dir = workdir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    (workdir / "logs").mkdir(parents=True, exist_ok=True)
    (workdir / "repos").mkdir(parents=True, exist_ok=True)
    _preclone_repos(workdir / "repos", subset)
    # Pre-build only the subset's instances: load_source_rows indexes every
    # row in the pinned source files, but a weekly slice (headtohead W49)
    # uses 10 of 50 — building the rest burned ~20 min/arm of failing
    # buildkit attempts on images the harness never runs.
    subset_ids = {inst["instance_id"] for inst in subset["instances"]}
    all_rows = load_source_rows(subset, sources_dir)
    _prebuild_instance_images(workdir, {k: v for k, v in all_rows.items() if k in subset_ids})
    # The harness short-circuits any instance whose report.json already exists
    # ("Report already exists ... skipping"). Re-running an eval dir (fresh
    # patches, rebuilt images) would silently reuse stale invalid verdicts —
    # live repro W49: rebuilt images scored 0/10 off 12:35 reports. Clear
    # per-instance reports so every invocation scores from actual runs.
    for stale in workdir.glob("*/*/evals/pr-*/report.json"):
        stale.unlink()
        logger.info("cleared stale harness report %s", stale)
    config = {
        "mode": "evaluation",
        "workdir": str(workdir),
        "patch_files": [str(Path(patch_files).resolve())],
        "dataset_files": dataset_files,
        "force_build": force_build,
        "output_dir": str(output_dir),
        "specifics": [],
        "skips": [],
        "repo_dir": str(workdir / "repos"),
        # need_clone=False: the harness COPYs the pre-cloned repo (our mirror
        # clone via _preclone_repos) into the image instead of git-cloning
        # github.com from inside the docker build — direct github access is
        # flaky on some networks and kills the whole eval (full100 go-zero).
        "need_clone": False,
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
    # The upstream harness builds amd64-only swebench base images on an arm64
    # host; with the containerd image store BuildKit re-resolves the manifest
    # from the registry on platform mismatch and fails. Inject the platform
    # shim via PYTHONPATH so the third-party harness itself stays untouched.
    harness_env = dict(os.environ)
    shim_dir = str(Path(__file__).resolve().parent / "docker_shim")
    harness_env["PYTHONPATH"] = (
        shim_dir + os.pathsep + harness_env["PYTHONPATH"] if harness_env.get("PYTHONPATH") else shim_dir
    )
    result = subprocess.run(
        [sys.executable, "-m", "multi_swe_bench.harness.run_evaluation", "--config", str(config_path)],
        cwd=repo,
        env=harness_env,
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


def _patch_report_id(patch: dict) -> str:
    return f"{patch['org']}/{patch['repo']}:pr-{patch['number']}"


def _failure_excerpt(eval_dir: Path, patch: dict) -> str:
    """Collect the harness's own per-instance failure evidence for the revision prompt."""
    inst_dir = eval_dir / patch["org"] / patch["repo"] / "evals" / f"pr-{patch['number']}"
    parts = []
    report_path = inst_dir / "report.json"
    if report_path.exists():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            report = {}
        error_msg = str(report.get("error_msg") or "").strip()
        if error_msg:
            parts.append(error_msg[:2000])
        fix_result = report.get("fix_patch_result") or {}
        failed = fix_result.get("failed_tests") or []
        if failed:
            parts.append("failing tests in fix stage: " + ", ".join(str(t) for t in failed[:20]))
    log_path = inst_dir / "fix-patch-run.log"
    if log_path.exists():
        tail = log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-20:]
        if tail:
            parts.append("fix-patch-run.log tail:\n" + "\n".join(tail))
    return "\n\n".join(parts) or "no failure artifacts found — the fix produced no test output"


_REVISION_PROMPT = (
    "You attempted to fix the following issue earlier, but the evaluation harness "
    "reports the fix does not work.\n\n"
    "Repository: {org}/{repo}\nIssue:\n{issue}\n\n"
    "Your previous fix patch:\n{patch}\n\n"
    "Failure feedback from the evaluation harness:\n{feedback}\n\n"
    "Produce a corrected fix."
)


def revise_patches(
    unresolved: list[dict],
    rows: dict[str, dict],
    eval_dir: Path,
    model: str,
    base_url: str | None,
    generate_fn=None,
) -> tuple[list[dict], set[str]]:
    """One bounded revision round over unresolved patch rows (Agentless-lite shape).

    Feeds the harness's per-instance failure evidence (report.json error_msg +
    failing test names + fix-patch-run.log tail) back to the generator. Returns
    (revised patch rows, report ids whose revision generation failed).
    """
    gen = generate_fn or (lambda prompt, row: default_generate(prompt, model, base_url))
    revised = []
    failed: set[str] = set()
    for patch in unresolved:
        instance_id = f"{patch['org']}__{patch['repo']}-{patch['number']}"
        row = rows.get(instance_id)
        if row is None:
            logger.error("revision skipped for %s: no dataset row", instance_id)
            failed.add(_patch_report_id(patch))
            continue
        prompt = _REVISION_PROMPT.format(
            org=patch["org"],
            repo=patch["repo"],
            issue=_issue_text(row),
            patch=patch["fix_patch"],
            feedback=_failure_excerpt(eval_dir, patch),
        )
        logger.info("revise: %s model=%s", instance_id, model)
        try:
            fix_patch = gen(prompt, row)
            if not str(fix_patch).strip():
                raise RuntimeError("generator returned an empty revised patch")
        except Exception as exc:
            logger.error("revision failed for %s: %s", instance_id, exc)
            failed.add(_patch_report_id(patch))
            continue
        revised.append(
            {"org": patch["org"], "repo": patch["repo"], "number": patch["number"], "fix_patch": str(fix_patch)}
        )
    return revised, failed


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
    revision_rounds: int = 0,
    resume: bool = False,
    usage_ledger: Path | None = None,
) -> list[dict]:
    """Generate patches (ours) then evaluate via the upstream harness; emit episode rows.

    With usage_ledger set (the agentic generator's generation-usage.jsonl), every
    episode row carries the measured per-instance token counts (tokens_in /
    tokens_out, #78 R4 budget evidence). A missing record fails loud — rows are
    never decorated with synthetic zeros.
    """
    subset_path = Path(subset_path)
    subset = json.loads(subset_path.read_text(encoding="utf-8"))
    if sources_dir is None:
        raise ValueError(
            "sources_dir is required — the pinned dataset JSONLs feed both generation and the upstream harness"
        )
    sources_dir = Path(sources_dir)
    # Issue #103: a broken harness checkout otherwise costs a full generation
    # stage before the eval subprocess dies on a shadowed import.
    preflight_harness_import(harness_repo() if harness_dir is None else harness_dir)
    out_path = Path(out_path)
    # Issue #105 follow-up: the episodes file may land in a not-yet-created
    # results tree — a full run must not die at the final append.
    out_path.parent.mkdir(parents=True, exist_ok=True)
    workdir = Path(workdir) if workdir is not None else Path("/tmp/msw-eval")
    patch_files = workdir / "patches" / "model-patches.jsonl"
    patches, failed_ids = generate_patches(
        subset_path, sources_dir, patch_files, model, base_url=base_url, generate_fn=generate_fn, resume=resume
    )
    # Issue #104 circuit breaker: a gateway outage / rate-limit window
    # mass-fails generation; feeding the harness a mostly-empty patch set
    # produces confusing downstream decode errors that mask the root cause.
    # >30% generation failures abort the run pre-harness with the real cause.
    total = len(subset["instances"])
    if patches and len(failed_ids) / max(total, 1) > 0.3:
        raise RuntimeError(
            f"generation circuit-breaker: {len(failed_ids)}/{total} episodes failed generation "
            "(gateway rate limit / outage window?) — aborting before the harness stage. "
            f"Failed instances: {failed_ids[:5]}{'...' if len(failed_ids) > 5 else ''}"
        )
    if patches:
        final_report = evaluate_patches(
            subset_path, sources_dir, patch_files, workdir / "eval", harness_dir=harness_dir
        )
    else:
        # Nothing submitted — all instances are generation failures; no docker run.
        logger.warning("no patches produced — skipping upstream evaluation entirely")
        final_report = {"resolved_ids": [], "submitted_ids": []}
    revised_ids: set[str] = set()
    revision_failed: set[str] = set()
    if revision_rounds > 0 and patches:
        eval_dir = workdir / "eval"
        round1_resolved = set(final_report.get("resolved_ids") or [])
        unresolved = [p for p in patches if _patch_report_id(p) not in round1_resolved]
        if unresolved:
            logger.info("revision round: %d/%d unresolved instances", len(unresolved), len(patches))
            dataset_rows = load_source_rows(subset, sources_dir)
            revised, revision_failed = revise_patches(
                unresolved, dataset_rows, eval_dir, model, base_url, generate_fn=generate_fn
            )
            if revised:
                # Preserve round-1 per-instance artifacts, then re-run the
                # harness over the revised patches. force_build=True is
                # mandatory: :pr-N image tags already exist and the upstream
                # harness reuses existing images unless force_build is set.
                for p in revised:
                    inst_dir = eval_dir / p["org"] / p["repo"] / "evals" / f"pr-{p['number']}"
                    if inst_dir.exists():
                        shutil.move(str(inst_dir), f"{inst_dir}-round1")
                rev_path = workdir / "patches" / "model-patches-rev1.jsonl"
                rev_path.parent.mkdir(parents=True, exist_ok=True)
                with open(rev_path, "w", encoding="utf-8") as fh:
                    for p in revised:
                        fh.write(json.dumps(p) + "\n")
                rev_report = evaluate_patches(
                    subset_path, sources_dir, rev_path, workdir / "eval", harness_dir=harness_dir, force_build=True
                )
                revised_ids = {_patch_report_id(p) for p in revised}
                final_report = {
                    "resolved_ids": sorted(round1_resolved | set(rev_report.get("resolved_ids") or [])),
                    "submitted_ids": sorted(
                        set(final_report.get("submitted_ids") or []) | set(rev_report.get("submitted_ids") or [])
                    ),
                }
            else:
                logger.warning("revision round produced no revised patches")
    resolved_ids = set(final_report.get("resolved_ids") or [])
    submitted_ids = set(final_report.get("submitted_ids") or [])
    usage_by_id: dict[str, dict] = {}
    if usage_ledger is not None:
        for line in Path(usage_ledger).read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                # Later records win — the ledger appends across resumed runs.
                usage_by_id[rec["instance_id"]] = rec

    def _attach_tokens(row: dict) -> None:
        if usage_ledger is None:
            return
        rec = usage_by_id.get(row["instance_id"])
        if rec is None:
            raise RuntimeError(
                f"instance {row['instance_id']} has no token usage record in {usage_ledger} — "
                "episode rows must carry measured token counts (#78 R4); refusing to invent zeros"
            )
        row["tokens_in"] = rec["tokens_in"]
        row["tokens_out"] = rec["tokens_out"]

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
            _attach_tokens(rows[-1])
            with open(out_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rows[-1]) + "\n")
            continue
        if expected not in submitted_ids:
            raise RuntimeError(
                f"instance {instance_id} (report id {expected}) missing from upstream final_report "
                f"submitted_ids — episode never ran; refusing to score it"
            )
        row = {
            "instance_id": instance_id,
            "lang": inst["lang"],
            "repo": inst.get("repo", ""),
            "model": model,
            "generator": generator,
            "resolved": expected in resolved_ids,
            "ran_at": ran_at,
            "harness": HARNESS_REPO_URL,
        }
        if expected in revised_ids:
            row["revised"] = True
        if expected in revision_failed:
            row["revision_failed"] = True
        rows.append(row)
        _attach_tokens(row)
        with open(out_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rows[-1]) + "\n")
    logger.info(
        "episodes complete: %d/%d resolved for %s",
        sum(r["resolved"] for r in rows),
        len(rows),
        model,
    )
    return rows
