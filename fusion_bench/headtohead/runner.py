"""Weekly head-to-head: fusion-code vs Claude Code on external tasks (issue #91).

Arms run on identical repo checkouts from the external suite (#90); scoring is
pass/fail from the unmodified third-party harness — no self-authored verify, no
LLM judge. Task provenance (source dataset + manifest sha256) is recorded in
every report.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from fusion_bench.external_bench.swebench import SOURCE_DATASET, sha256_file
from fusion_bench.swe_capability.agentic import AgenticGenerator, _git_diff

logger = logging.getLogger(__name__)

AGENT_TIMEOUT_S = 7200
MANIFEST_NAME = "swebench-lite-50.json"


def weekly_slice(instances: list[dict], week: int, limit: int) -> list[dict]:
    """Deterministic weekly task slice (issue #91 scope: 10 real tasks/week).

    Sorts by instance_id and takes a window that rotates with the week so
    successive reports cover different tasks without hand-picking."""
    pool = sorted(instances, key=lambda i: i["instance_id"])
    if limit <= 0 or limit >= len(pool):
        return pool
    start = ((week - 1) * limit) % len(pool)
    return [pool[(start + k) % len(pool)] for k in range(limit)]


def _workspace_pair(generator: AgenticGenerator, row: dict):
    return generator._workspace(row)


def run_agent(
    cmd: list[str], env_over: dict[str, str], workspace: Path, prompt: str, timeout_s: int = AGENT_TIMEOUT_S
) -> tuple[str, float]:
    """Run one agent arm inside the workspace checkout; return (patch, duration_s).

    Fail-loud: a non-zero agent exit or an empty diff raises — never scored as
    a silent loss."""
    started = time.monotonic()
    env = dict(os.environ)
    for key, value in env_over.items():
        if key.startswith("-"):
            # "-" prefix removes an inherited var: the cc arm must not leak
            # the interactive shell's model routing (ANTHROPIC_BASE_URL etc.)
            # into the scored run (live repro: glm-5[1m] unrecognized_model).
            env.pop(key[1:], None)
        else:
            env[key] = value
    result = subprocess.run(
        cmd + ["-p", prompt],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    duration = time.monotonic() - started
    if result.returncode != 0:
        # Dump the agent's full output for post-mortem — the error tail alone
        # was undiagnosable (fc-local-27b exited 1 with only the provider log
        # line on stderr; the actual failure text never reached the tail).
        log_dir = workspace.parent / "agent-logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%H%M%S")
        (log_dir / f"{stamp}-exit{result.returncode}.stderr.log").write_text(result.stderr or "", encoding="utf-8")
        (log_dir / f"{stamp}-exit{result.returncode}.stdout.log").write_text(result.stdout or "", encoding="utf-8")
        logger.error(
            "agent %s exited %s; full stderr/stdout dumped to %s",
            " ".join(cmd),
            result.returncode,
            log_dir,
        )
        raise RuntimeError(f"agent {' '.join(cmd)} exited {result.returncode}: {result.stderr.strip()[-300:]}")
    patch = _git_diff(workspace.parent / "pristine", workspace)
    if not patch.strip():
        raise RuntimeError(f"agent {' '.join(cmd)} produced no edits for prompt")
    return patch, duration


def generate_arm_patches(
    arm: str,
    subset: dict,
    sources_dir: Path,
    rows: dict[str, dict],
    workdir: Path,
    run_agent_fn=run_agent,
) -> Path:
    """Run one arm over every subset instance; write model-patches.jsonl.

    Returns the patch file path. Failed instances are recorded with an empty
    patch and an error field — the eval stage treats them as unresolved."""
    from fusion_bench.swe_capability.runner import _issue_text

    workdir = Path(workdir)
    patches_dir = workdir / arm / "patches"
    patches_dir.mkdir(parents=True, exist_ok=True)
    patch_file = patches_dir / "model-patches.jsonl"
    from fusion_eval.arms import arm_env

    cmd, env_over = arm_env(arm)
    generator = AgenticGenerator(model="headtohead", base_url="unused", workdir=workdir / arm / "workspaces")
    # Resume support: flush each record as it completes so a crash in a later
    # instance does not discard finished (possibly expensive) agent runs; on
    # restart, instances already recorded are skipped.
    done: dict[str, str] = {}
    if patch_file.exists():
        kept: list[str] = []
        for line in patch_file.read_text(encoding="utf-8").strip().splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("patch_produced"):
                # Only successful runs are banked; failed ones retry on the
                # next invocation (an infra blip must not become a score).
                done[rec["instance_id"]] = line
                kept.append(line)
        patch_file.write_text("".join(line + "\n" for line in kept), encoding="utf-8")
    for inst in subset["instances"]:
        instance_id = inst["instance_id"]
        if instance_id in done:
            logger.info("headtohead %s %s: already recorded, skipping", arm, instance_id)
            continue
        row = rows[instance_id]
        prompt = f"Repository: {row['org']}/{row['repo']}\nIssue:\n{_issue_text(row)}\n\nFix the bug with a minimal patch, then stop."
        record = {
            "instance_id": instance_id,
            "model": arm,
            "generator": f"headtohead:{arm}",
            # Fairness provenance (issue #91): every arm must see the identical
            # task text — cmd_headtohead asserts prompt_sha256 equality across arms.
            "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "retries": 0,
            # Issue #91 review: exit 0 + a non-empty diff proves the agent
            # produced a patch, not that the result was accepted — `accepted`
            # stays False here and is set only from the evaluator's explicit
            # verdict after the harness scores the patch.
            "patch_produced": False,
            "accepted": None,
        }
        try:
            pristine, workspace = _workspace_pair(generator, row)
            patch, duration = run_agent_fn(cmd, env_over, workspace, prompt)
            record["patch"] = patch
            record["duration_s"] = round(duration, 1)
            record["patch_produced"] = True
            logger.info("headtohead %s %s: patch ready (%.0fs)", arm, instance_id, duration)
        except Exception as exc:  # noqa: BLE001 — one failed agent run must not kill the sweep
            record["patch"] = ""
            record["error"] = str(exc)[-400:]
            logger.warning("headtohead %s %s: generation failed: %s", arm, instance_id, str(exc)[-200:])
        line = json.dumps(record, ensure_ascii=False)
        with patch_file.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    return patch_file


def mark_accepted(patch_file: Path, verdicts: dict[str, bool]) -> None:
    """Set `accepted` from the evaluator's explicit verdict (issue #91 review):
    a produced patch is not an accepted result until the harness resolves it —
    exit 0 plus a non-empty diff only proves patch_produced."""
    rows = [json.loads(line) for line in patch_file.read_text(encoding="utf-8").strip().splitlines()]
    for row in rows:
        row["accepted"] = bool(verdicts.get(row["instance_id"], False))
    patch_file.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    logger.info("accepted marked from eval verdicts: %d/%d resolved", sum(verdicts.values()), len(rows))


def to_harness_patch_file(patch_file: Path, subset_path: Path, sources_dir: Path) -> Path:
    """Convert arm patch records into the upstream harness's patch format
    ({org, repo, number, fix_patch}) — the harness decodes its own Patch
    dataclass and cannot read the rich per-arm records directly."""
    from fusion_bench.swe_capability.runner import load_source_rows

    subset = json.loads(Path(subset_path).read_text(encoding="utf-8"))
    rows = load_source_rows(subset, sources_dir)
    out_file = patch_file.parent / "harness-patches.jsonl"
    lines = []
    for line in patch_file.read_text(encoding="utf-8").strip().splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        row = rows.get(rec["instance_id"])
        if row is None or not str(rec.get("patch") or "").strip():
            continue
        lines.append(
            json.dumps(
                {"org": row["org"], "repo": row["repo"], "number": row["number"], "fix_patch": rec["patch"]},
                ensure_ascii=False,
            )
        )
    out_file.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return out_file


def evaluate_arm(subset_path: Path, patch_file: Path, sources_dir: Path, workdir: Path) -> dict[str, bool]:
    """Evaluate one arm's patches through the unmodified upstream harness.
    Returns instance_id -> resolved from the harness's own final report."""
    from fusion_bench.swe_capability.runner import evaluate_patches

    eval_dir = Path(workdir) / patch_file.parent.parent.name / "eval"
    harness_patch_file = to_harness_patch_file(patch_file, subset_path, sources_dir)
    report = evaluate_patches(subset_path, sources_dir, harness_patch_file, eval_dir, force_build=False)
    resolved = set(report.get("resolved_ids") or [])
    subset = json.loads(Path(subset_path).read_text(encoding="utf-8"))
    return {inst["instance_id"]: inst["instance_id"] in resolved for inst in subset["instances"]}


def build_report(
    week: int,
    arms: list[str],
    subset: dict,
    manifest_path: Path,
    results: dict[str, dict],
) -> dict:
    """Aggregate per-arm eval results into the weekly gap report dict."""
    # Fairness invariant (issue #91): every arm must be scored on the identical
    # instance set — a missing arm key is a harness bug, not a lost task.
    expected = {inst["instance_id"] for inst in subset["instances"]}
    for arm, arm_results in results.items():
        if set(arm_results) != expected:
            raise RuntimeError(
                f"arm {arm} instance set diverged from subset: missing={sorted(expected - set(arm_results))} "
                f"extra={sorted(set(arm_results) - expected)}"
            )
    per_task = []
    for inst in subset["instances"]:
        instance_id = inst["instance_id"]
        entry = {"instance_id": instance_id}
        for arm in arms:
            entry[arm] = results[arm].get(instance_id, False)
        entry["winner"] = _winner(entry, arms)
        per_task.append(entry)
    totals = {
        arm: {
            "resolved": sum(1 for t in per_task if t[arm]),
            "total": len(per_task),
            "win_rate": round(sum(1 for t in per_task if t.get("winner") == arm) / len(per_task), 4),
        }
        for arm in arms
    }
    return {
        "week": week,
        "generated_at": datetime.now(UTC).isoformat(),
        "task_provenance": {
            "source_dataset": SOURCE_DATASET,
            "manifest": str(manifest_path),
            "manifest_sha256": sha256_file(manifest_path),
            "subset_id": subset.get("subset_id"),
        },
        "totals": totals,
        "per_task": per_task,
    }


def _winner(entry: dict, arms: list[str]) -> str | None:
    winners = [arm for arm in arms if entry.get(arm)]
    if len(winners) == 1:
        return winners[0]
    return None
