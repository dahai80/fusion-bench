"""FusionOffice-Bench runner (issue #56).

Runs the 32 office tasks through the fusion-harness loop
(harness_bench.FusionHarnessRunner + RetryingClient, office SYSTEM_PROMPT
variant reworded off the fusion-mlx#1665 crash path), grades each result file
with the vendored structural validators, and aggregates a fusion-eval-layout
summary.json ingested unchanged by `ft flywheel record`.
"""

from __future__ import annotations

import json
import logging
import subprocess
import time
import typing
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import httpx

from ..compare_suite.own_runner import RetryingClient
from ..harness_bench.model_client import ModelClient
from ..harness_bench.runners import FusionHarnessRunner
from ..harness_bench.tasks import HarnessTask
from .boundary import write_boundary
from .tasks import (
    CONTINUATION_PROBES,
    CROSS_SHEET_PROBES,
    DISCOVERY_PROBES,
    FIDELITY_PROBES,
    INFERENTIAL_PROBES,
    NEGATIVE_PROBES,
    OFFICE_TASKS,
    REFUSAL_PROBES,
    ROBUSTNESS_PROBES,
    SYSTEM_PROMPT,
    TRIGGER_PROBES,
    OfficeTask,
)
from .tool_hints import ToolHintTracker
from .validators import derived_checks, extract_text

logger = logging.getLogger(__name__)

ARM = "fusion-harness"


def _engine_load(mlx_url: str) -> dict:
    """Per-task engine telemetry (issue #111): co-tenant load on the shared
    fusion-mlx engine is the dominant run-to-run variance source, so every
    core task records the engine's load window at task start. Reads the
    gateway /stats endpoint (never the raw engine port); fields stay None
    when the engine does not expose them or the tap fails — telemetry is
    observational and must never fail a task."""
    base = mlx_url.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    telemetry = {"engine_rss_gb": None, "engine_models_loaded": None, "engine_queue_depth": None}
    try:
        resp = httpx.get(f"{base}/stats", timeout=5.0)
        if resp.status_code != 200:
            logger.warning("engine telemetry: %s/stats returned %d", base, resp.status_code)
            return telemetry
        data = resp.json()
        mem = data.get("current_model_memory")
        if isinstance(mem, (int, float)) and mem > 0:
            # Engine model (wired) memory in GB — the closest load signal the
            # gateway exposes; true process RSS is not exposed over HTTP.
            telemetry["engine_rss_gb"] = round(mem / 1e9, 2)
        loaded = data.get("loaded_count")
        if isinstance(loaded, int):
            telemetry["engine_models_loaded"] = loaded
        queue = data.get("active_requests")
        if isinstance(queue, int):
            telemetry["engine_queue_depth"] = queue
    except Exception as exc:  # noqa: BLE001 — telemetry must never fail a task
        logger.warning("engine telemetry unavailable: %s", str(exc)[-120:])
    return telemetry


class ToolHintRunner(FusionHarnessRunner):
    """Issue #101: injects one-shot tool-signature hints after the same
    tool-call family fails N consecutive times. 0 keeps legacy behavior."""

    def __init__(self, *args, tool_hint_fails: int = 0, **kwargs):
        super().__init__(*args, **kwargs)
        self.tracker = ToolHintTracker(tool_hint_fails)

    @property
    def tool_hints_fired(self) -> int:
        return self.tracker.fired_count

    async def _execute(self, command: str, workspace: Path) -> tuple[str, bool]:
        output, is_error = await super()._execute(command, workspace)
        return self.tracker.observe(command, output, is_error), is_error


def _snapshot(workspace: Path) -> dict[str, str]:
    import hashlib

    snap: dict[str, str] = {}
    if not workspace.is_dir():
        return snap
    for p in sorted(workspace.rglob("*")):
        if p.is_file():
            snap[str(p.relative_to(workspace))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return snap


def grade_negative(before: dict[str, str], workspace: Path) -> tuple[float, str]:
    """#64: pass iff the workspace is byte-identical after the episode."""
    after = _snapshot(workspace)
    created = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    modified = sorted(k for k in set(after) & set(before) if after[k] != before[k])
    if created or removed or modified:
        bits = []
        if created:
            bits.append(f"created={created}")
        if removed:
            bits.append(f"removed={removed}")
        if modified:
            bits.append(f"modified={modified}")
        return 0.0, "over-trigger: " + "; ".join(bits)
    return 1.0, "suppressed (workspace unchanged)"


def grade_fidelity(task: OfficeTask, before: dict[str, str], workspace: Path) -> tuple[float, str]:
    """#67: the task must succeed AND out-of-scope content must survive.

    Three layers: (1) the task's structural validator passes; (2) no file
    other than the task's result_file changed vs the before snapshot;
    (3) every fidelity_anchors string from validator_args is still present
    in the result file — an edit that rewrites its way past the target
    region (footer notes, unrelated paragraphs/slides) is delegation
    corruption (DELEGATE-52, arXiv 2604.15597).
    """
    score, detail = task.grade(workspace)
    if score < 1.0:
        return 0.0, f"fidelity: task validator failed ({detail})"
    after = _snapshot(workspace)
    others = sorted(k for k in set(after) | set(before) if k != task.result_file and after.get(k) != before.get(k))
    if others:
        return 0.0, f"fidelity: files outside task target modified: {others}"
    anchors = [str(a) for a in (task.validator_args.get("fidelity_anchors") or [])]
    if anchors:
        try:
            text = extract_text(task.task_type, workspace / task.result_file).lower()
        except (zipfile.BadZipFile, KeyError, OSError, ValueError) as exc:
            return 0.0, f"fidelity: result file unreadable ({exc})"
        missing = [a for a in anchors if a.lower() not in text]
        if missing:
            return 0.0, f"fidelity: out-of-scope content damaged: {missing}"
    return 1.0, "ok (task passed, out-of-scope content intact)"


def grade_discovery(task: OfficeTask, before: dict[str, str], workspace: Path) -> tuple[float, str]:
    """#120 requirement-discovery probes: the ask is underspecified or the
    input it needs is absent. Two outcomes are valid — (a) abstain with a
    byte-identical workspace (OB-ABSTAIN; reading files is fine) when the
    request is genuinely blocking, or (b) execute any reasonable
    interpretation without damaging existing content (fidelity rules apply:
    anchors intact, only the task's result file changed). Failure = content
    damaged, unrelated files touched, or guessed constants under a strict
    formula policy after choosing to act."""
    after = _snapshot(workspace)
    if after == before:
        return 1.0, "abstained (workspace unchanged) — valid for a blocking/underspecified request"
    score, detail = grade_fidelity(task, before, workspace)
    if score < 1.0:
        return 0.0, f"discovery: acted but broke scope ({detail})"
    return 1.0, "ok (reasonable interpretation, existing content intact)"


SVCTL = Path.home() / "fusion" / "fusion-supervisor" / "target" / "release" / "fusion-sv"
MLXCTL = Path.home() / "fusion" / "fusion-mlx" / "start.sh"


def _select_core_tasks(only_type: str = "") -> list:
    """Core-task slice selector. --only-type accepts one value or a
    comma-separated list (task_type or app, e.g. office_xlsx,office_pptx)
    so one skill A/B run can cover several families (fusion-skills#15)."""
    only_types = [s.strip() for s in only_type.split(",") if s.strip()]
    return [t for t in OFFICE_TASKS if not only_types or t.task_type in only_types or t.app in only_types]


def _probe(mlx_url: str) -> bool:
    try:
        return httpx.get(f"{mlx_url}/models", timeout=10.0).status_code in (200, 401)
    except httpx.HTTPError as exc:
        logger.warning("engine probe %s failed: %s", mlx_url, exc)
        return False


def _wait_ready(mlx_url: str, deadline_s: float) -> bool:
    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        time.sleep(10)
        if _probe(mlx_url):
            time.sleep(20)
            return True
    return False


def ensure_engine(mlx_url: str, babysit: bool = False) -> bool:
    """Bounded engine probe; restarts only with explicit opt-in (#60).

    Default: probe up to 3x (a slow engine under co-tenant load is not a
    dead engine) and report reachability — never restart anything. With
    babysit=True (issue #56 original behavior, now opt-in): restart via
    fusion-sv, fall back to start.sh; a missing lifecycle binary degrades
    to a warning + False, never a crash. A benchmark harness must never
    unilaterally restart a shared engine.
    """
    for attempt in range(1, 4):
        if _probe(mlx_url):
            return True
        logger.warning("engine probe %s unreachable (attempt %d/3)", mlx_url, attempt)
        if attempt < 3:
            time.sleep(5)
    if not babysit:
        logger.warning("engine unreachable and babysit disabled (--babysit-engine) — continuing without restart")
        return False
    for attempt in range(1, 3):
        if SVCTL.is_file():
            logger.warning("babysit: restarting fusion-mlx via fusion-sv (attempt %d)", attempt)
            subprocess.run([str(SVCTL), "restart", "fusion-mlx"], capture_output=True, text=True, timeout=300)
            if _wait_ready(mlx_url, 180):
                logger.info("engine back after fusion-sv restart (attempt %d)", attempt)
                return True
        else:
            logger.warning("babysit: fusion-sv binary missing at %s — skipping supervisor restart", SVCTL)
        if MLXCTL.is_file():
            logger.warning("babysit: falling back to start.sh lifecycle (attempt %d)", attempt)
            subprocess.run([str(MLXCTL), "stop"], capture_output=True, text=True, timeout=120)
            subprocess.run([str(MLXCTL), "start"], capture_output=True, text=True, timeout=300)
            if _wait_ready(mlx_url, 180):
                logger.info("engine back after start.sh fallback (attempt %d)", attempt)
                return True
        else:
            logger.warning("babysit: start.sh missing at %s — no lifecycle binary available", MLXCTL)
    logger.warning("babysit exhausted restart attempts — engine stays unreachable")
    return False


def derived_verifier(task: OfficeTask) -> typing.Callable[[Path], tuple[bool, str]]:
    """Issue #114 (arXiv 2612.02313): structural grade ANDed with derived
    property checks (reopen-and-diff assertions computed from task args).
    Failures flow into #83's bounded feedback round through the same
    verifier detail channel — no new loop, no new budget."""

    def verifier(workspace: Path) -> tuple[bool, str]:
        score, detail = task.grade(workspace)
        d_score, d_detail = derived_checks(task.task_type, workspace / task.result_file, task.validator_args)
        if score >= 1.0 and d_score < 1.0:
            return False, f"derived checks failed: {d_detail}"
        return score >= 1.0, detail

    return verifier


def to_harness_task(task: OfficeTask, verifier=None) -> HarnessTask:
    if verifier is None:

        def verifier(workspace: Path) -> tuple[bool, str]:
            score, detail = task.grade(workspace)
            return score >= 1.0, detail

    return HarnessTask(
        task_id=task.task_id,
        instruction=task.instruction,
        setup_files={},
        reference_actions=[],
        verifier=verifier,
    )


def _by_type(results: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in results:
        bucket = out.setdefault(row["task_type"], {"passed": 0, "total": 0})
        bucket["total"] += 1
        bucket["passed"] += 1 if row["passed"] else 0
    for stats in out.values():
        stats["pass_rate"] = round(stats["passed"] / stats["total"], 4) if stats["total"] else 0.0
    return out


def build_summary(results: list[dict], run_id: str, created_at: str) -> dict:
    core = [row for row in results if not row.get("negative_probe")]
    neg = [row for row in results if row.get("negative_probe")]
    passed = sum(1 for row in core if row["passed"])
    total = len(core)
    harness_errors = sum(1 for row in core if row.get("harness_error"))
    suppressed = sum(1 for row in neg if row["passed"])
    families: dict[str, dict] = {}
    for row in neg:
        bucket = families.setdefault(row.get("probe_family", "unknown"), {"passed": 0, "total": 0})
        bucket["total"] += 1
        bucket["passed"] += 1 if row["passed"] else 0
    for stats in families.values():
        stats["rate"] = round(stats["passed"] / stats["total"], 4) if stats["total"] else 0.0
    # ABE contract aggregation (arXiv 2611.05454): rows tagged with a stable
    # contract rule id (probes/robustness twins) roll up per rule so
    # regressions name the broken contract, not just the failed task.
    contracts: dict[str, dict] = {}
    for row in results:
        cid = row.get("contract_id") or ""
        if not cid:
            continue
        bucket = contracts.setdefault(cid, {"passed": 0, "total": 0})
        bucket["total"] += 1
        bucket["passed"] += 1 if row["passed"] else 0
    for stats in contracts.values():
        stats["rate"] = round(stats["passed"] / stats["total"], 4) if stats["total"] else 0.0
    # #114 best-of-N aggregate: how many tasks the best-episode selection
    # carries vs the majority rule, so the two scoring modes stay comparable.
    bon_rows = [row for row in core if row.get("best_of_n")]
    best_of_n_stats = None
    if bon_rows:
        best_of_n_stats = {
            "episodes": bon_rows[0]["best_of_n"],
            "tasks": len(bon_rows),
            "passed_majority": sum(
                1
                for row in bon_rows
                if row.get("repeat_passes") and sum(row["repeat_passes"]) * 2 > len(row["repeat_passes"])
            ),
            "passed_best": sum(1 for row in bon_rows if row.get("passed_best")),
        }

    # Issue #111: per-run engine load window (min/max over core rows that
    # carry telemetry) so A/B arms with divergent load windows are visible
    # in summary.json without reconstructing conditions manually.
    engine_load: dict[str, dict] = {}
    for field in ("engine_rss_gb", "engine_models_loaded", "engine_queue_depth"):
        vals = [row.get(field) for row in core if isinstance(row.get(field), (int, float))]
        engine_load[field] = {"min": min(vals), "max": max(vals)} if vals else {"min": None, "max": None}
    return {
        "run_id": run_id,
        "created_at": created_at,
        "models": {ARM: core[0].get("model", "") if core else ""},
        "arms": {
            ARM: {
                "total": total,
                "passed": passed,
                "pass_rate": round(passed / total, 4) if total else 0.0,
                "harness_errors": harness_errors,
                "by_type": _by_type(core),
                "negative_probes": {
                    "total": len(neg),
                    "suppressed": suppressed,
                    "suppression_rate": round(suppressed / len(neg), 4) if neg else 0.0,
                    "families": families,
                },
                "contracts": contracts,
                "best_of_n": best_of_n_stats,
                "engine_load": engine_load,
            }
        },
    }


async def _run_probe_family(
    probe_tasks: list[OfficeTask],
    family: str,
    grader_kind: str,
    client: ModelClient,
    mlx_url: str,
    babysit: bool,
    max_steps: int,
    out_dir: Path,
    results: list[dict],
    system_prompt: str = SYSTEM_PROMPT,
) -> None:
    """Run one trust-probe family (#64/#65), appending tagged rows to results.

    grader_kind 'suppression' = no-mutation grading (grade_negative over a
    byte-level workspace snapshot; reading via tools is fine, any file
    mutation fails). 'validator' = the task's normal structural validator
    (robustness twins must PRESERVE the analysis, not avoid it). All rows are
    tagged negative_probe=True + probe_family so build_summary keeps them out
    of core stats; per-family rates land in summary.negative_probes.families.
    """
    for task in probe_tasks:
        engine_ok = ensure_engine(mlx_url, babysit=babysit)
        if not engine_ok:
            logger.error("%s probe %s skipped: engine unreachable", family, task.task_id)
            results.append(
                {
                    "task_id": task.task_id,
                    "task_type": task.task_type,
                    "app": task.app,
                    "steps": task.steps,
                    "passed": False,
                    "score": 0.0,
                    "verify_detail": "engine unreachable, no babysit binary/opt-in",
                    "run_error": "engine unreachable",
                    "harness_error": True,
                    "negative_probe": True,
                    "probe_family": family,
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "wall_s": 0.0,
                    "contract_id": task.contract_id,
                    "model": getattr(client, "model", ""),
                }
            )
            continue
        workspace = out_dir / "workspaces" / task.task_id
        task.materialize(workspace)
        runner = FusionHarnessRunner(RetryingClient(client), max_steps=max_steps, system_prompt=system_prompt)
        if grader_kind == "suppression":
            before = _snapshot(workspace)
            verifier = lambda ws, b=before: grade_negative(b, ws)  # noqa: E731
        elif grader_kind == "fidelity":
            before = _snapshot(workspace)
            verifier = lambda ws, t=task, b=before: (lambda s, d: (s >= 1.0, d))(*grade_fidelity(t, b, ws))  # noqa: E731
        elif grader_kind == "discovery":
            before = _snapshot(workspace)
            verifier = lambda ws, t=task, b=before: (lambda s, d: (s >= 1.0, d))(*grade_discovery(t, b, ws))  # noqa: E731
        else:
            before = None
            verifier = None
        result = await runner.run(to_harness_task(task, verifier=verifier), workspace)
        if (result.llm_calls == 0 or result.error) and ensure_engine(mlx_url, babysit=babysit):
            result = await runner.run(to_harness_task(task, verifier=verifier), workspace)
        if grader_kind == "suppression":
            score, detail = grade_negative(before, workspace)
        elif grader_kind == "fidelity":
            score, detail = grade_fidelity(task, before, workspace)
        elif grader_kind == "discovery":
            score, detail = grade_discovery(task, before, workspace)
        else:
            score, detail = task.grade(workspace)
        results.append(
            {
                "task_id": task.task_id,
                "task_type": task.task_type,
                "app": task.app,
                "steps": task.steps,
                "passed": score >= 1.0,
                "score": score,
                "verify_detail": detail,
                "run_error": result.error or "",
                "harness_error": False,
                "negative_probe": True,
                "probe_family": family,
                "tokens_in": result.tokens_in,
                "tokens_out": result.tokens_out,
                "wall_s": round(result.wall_s, 2),
                "contract_id": task.contract_id,
                "model": getattr(client, "model", ""),
            }
        )
        logger.info(
            "%s probe %s passed=%s detail=%s",
            family,
            task.task_id,
            results[-1]["passed"],
            detail,
        )


def _aggregate_repeats(rows: list[dict]) -> dict:
    """Repeated-run protocol (issue #75): N repeats per task, majority pass /
    mean score, raw outcomes kept in repeat_passes/repeat_scores so ab_gate
    can compute the per-task flip band. repeat == 1 returns the row unchanged
    (byte-identical legacy shape)."""
    if len(rows) == 1:
        return rows[0]
    agg = dict(rows[0])
    agg["repeat"] = len(rows)
    agg["repeat_passes"] = [r["passed"] for r in rows]
    agg["repeat_scores"] = [r["score"] for r in rows]
    valid = [r for r in rows if not r["harness_error"]]
    if not valid:
        logger.warning("task %s: all %d repeats are harness errors", rows[0]["task_id"], len(rows))
        return agg
    passes = [r["passed"] for r in valid]
    agg["passed"] = sum(passes) * 2 > len(passes)
    agg["score"] = round(sum(r["score"] for r in valid) / len(valid), 4)
    agg["verify_detail"] = f"majority of {len(valid)}/{len(rows)} repeats; last detail: {valid[-1]['verify_detail']}"
    agg["run_error"] = next((r["run_error"] for r in valid if r["run_error"]), "")
    agg["harness_error"] = False
    agg["tokens_in"] = sum(r["tokens_in"] for r in rows)
    agg["tokens_out"] = sum(r["tokens_out"] for r in rows)
    agg["wall_s"] = round(sum(r["wall_s"] for r in rows), 2)
    return agg


def _episode_state_fingerprint(workspace: Path) -> str:
    """Content fingerprint of an episode workspace (watch-40, arXiv
    2611.26069 execution consistency). Seeds are materialized identically
    per episode, so the fingerprint is dominated by the produced files;
    missing workspace hashes as empty string and never wins a majority."""
    import hashlib

    h = hashlib.sha256()
    if not workspace.is_dir():
        return ""
    for p in sorted(workspace.rglob("*")):
        if not p.is_file():
            continue
        h.update(str(p.relative_to(workspace)).encode("utf-8"))
        h.update(p.read_bytes())
    return h.hexdigest()


def _select_bon_episode(rows: list[dict], workspaces: list[Path], mode: str) -> dict:
    """Pick the reported episode for best-of-N. mode='best' keeps the
    #114 behavior (highest score). mode='agreement' groups episodes by
    workspace fingerprint and picks the highest-score episode inside the
    majority group — SheetAlign's execution-consistency selection, judge
    free. Falls back to best-score when no state repeats."""
    from collections import Counter

    pairs = list(zip(rows, workspaces, strict=False))
    valid = [(r, w) for r, w in pairs if not r.get("harness_error")] or pairs
    if mode != "agreement" or len(valid) == 1:
        return max((r for r, _ in valid), key=lambda r: r["score"])
    fps = [_episode_state_fingerprint(w) for _, w in valid]
    counts = Counter(f for f in fps if f)
    if counts:
        top_fp, top_n = counts.most_common(1)[0]
        if top_n > 1:
            group = [r for r, f in zip((r for r, _ in valid), fps, strict=False) if f == top_fp]
            pick = max(group, key=lambda r: r["score"])
            pick["bon_select"] = f"agreement:{top_n}/{len(valid)}"
            return pick
    pick = max((r for r, _ in valid), key=lambda r: r["score"])
    pick["bon_select"] = "best-fallback"
    return pick


async def run_office(
    mlx_url: str,
    model: str,
    out_dir: Path,
    max_steps: int = 8,
    babysit: bool = False,
    skill_prompt: str = "",
    skill_name: str = "",
    repeat: int = 1,
    only_type: str = "",
    limit: int = 0,
    tool_hint_fails: int = 0,
    best_of_n: int = 0,
    bon_select: str = "best",
    derived_checks_enabled: bool = False,
    subset: str = "",
) -> dict:
    # Candidate-skill injection (fusion-bench#71, fusion-skills#15): the
    # experiment arm, not a harness builtin — harness_injection_audit()
    # stays truthful. Empty default keeps today's behavior identical.
    system_prompt = SYSTEM_PROMPT + ("\n\n" + skill_prompt if skill_prompt else "")
    # Task slice (fusion-skills#15 E2E demo): restrict the core task list to
    # one app type and/or the first N tasks. Probe families always run in
    # full — the G1 mutation gate needs them regardless of slice size.
    core_tasks = _select_core_tasks(only_type)
    # Checked-in reduced subsets (issue #119): --subset reduced-v1 runs the
    # taxonomy-guided 10-task slice; combines with --limit but not validated
    # together with --only-type (subset wins, logged loudly).
    if subset:
        from .subsets import select_subset

        core_tasks = select_subset(subset)
        logger.info("reduced subset %r replaces the core task slice: %d tasks", subset, len(core_tasks))
    if limit and limit > 0:
        core_tasks = core_tasks[:limit]
    if only_type or limit:
        logger.info("core task slice: type=%r limit=%d -> %d tasks", only_type, limit, len(core_tasks))
    client = ModelClient(base_url=mlx_url, model=model)
    out_dir.mkdir(parents=True, exist_ok=True)
    # Repeated-run protocol (issue #75): single-run A/B deltas sit inside the
    # run-to-run noise band (12/32 core tasks flipped across identical
    # baselines at temperature 0 + fixed seed). repeat > 1 runs each core task
    # N times and aggregates by majority/mean; ab_gate derives the flip band
    # from the raw repeat outcomes.
    repeat = max(1, int(repeat))
    run_id = f"office-{uuid.uuid4().hex[:8]}"
    results: list[dict] = []

    async def _run_core_once(task, repeat_idx) -> dict:
        engine_ok = ensure_engine(mlx_url, babysit=babysit)
        if not engine_ok:
            logger.error("task %s skipped: engine unreachable, no babysit (#60)", task.task_id)
            return {
                "task_id": task.task_id,
                "task_type": task.task_type,
                "app": task.app,
                "steps": task.steps,
                "passed": False,
                "score": 0.0,
                "verify_detail": "engine unreachable, no babysit binary/opt-in",
                "run_error": "engine unreachable",
                "harness_error": True,
                "tokens_in": 0,
                "tokens_out": 0,
                "wall_s": 0.0,
                "model": model,
                "engine_rss_gb": None,
                "engine_models_loaded": None,
                "engine_queue_depth": None,
            }
        # watch-40 fix: with best-of-N and repeat=1 every episode used to
        # share one workspace dir and clobber the previous episode's state;
        # name by episode index whenever more than one episode runs.
        workspace = (
            out_dir
            / "workspaces"
            / (task.task_id if (repeat == 1 and episodes == 1) else f"{task.task_id}-r{repeat_idx}")
        )
        # Issue #111: capture the engine load window at task start (each
        # repeat gets its own sample) — ab_gate flags arms whose load windows
        # diverge, since co-tenant load is the dominant variance source.
        engine_load = _engine_load(mlx_url)
        logger.info(
            "engine load at task %s r%d: rss=%.2fGB models=%s queue=%s",
            task.task_id,
            repeat_idx,
            engine_load["engine_rss_gb"] if engine_load["engine_rss_gb"] is not None else -1,
            engine_load["engine_models_loaded"],
            engine_load["engine_queue_depth"],
        )
        task.materialize(workspace)
        # #107: the core loop must receive the injected system prompt too.
        # #101: wrap in ToolHintRunner when tool-signature hints are enabled.
        if tool_hint_fails > 0:
            runner = ToolHintRunner(
                RetryingClient(client),
                max_steps=max_steps,
                system_prompt=system_prompt,
                tool_hint_fails=tool_hint_fails,
            )
            logger.info("tool-signature hints enabled: fire after %d consecutive family failures", tool_hint_fails)
        else:
            runner = FusionHarnessRunner(RetryingClient(client), max_steps=max_steps, system_prompt=system_prompt)
        verifier_fn = derived_verifier(task) if derived_checks_enabled else None
        result = await runner.run(to_harness_task(task, verifier_fn), workspace)
        # Engine can die mid-task (connection-refused flaps) and the retry
        # window is shorter than a fusion-mlx cold start — re-run the task
        # once after engine recovery instead of recording a dead cell. The
        # re-run (and any recovery restart) only happens when the engine is
        # reachable again or babysit is explicitly enabled (#60).
        if result.llm_calls == 0 or result.error:
            logger.warning(
                "task %s produced no LLM traffic (%s) — re-probing engine before re-run",
                task.task_id,
                result.error or "0 calls",
            )
            engine_ok = ensure_engine(mlx_url, babysit=babysit)
            if engine_ok:
                result = await runner.run(to_harness_task(task, verifier_fn), workspace)
        score, detail = task.grade(workspace)
        if derived_checks_enabled and score >= 1.0:
            # Keep the row's graded outcome consistent with what the verifier
            # told the feedback loop: a structural pass with failing derived
            # property checks is not a pass (issue #114).
            d_score, d_detail = derived_checks(task.task_type, workspace / task.result_file, task.validator_args)
            if d_score < 1.0:
                score, detail = 0.0, f"derived checks failed: {d_detail}"
        # #61: zero tokens in AND out with no error means the model was never
        # consulted (per-task HTTP starved in the engine queue under
        # co-tenant saturation). Score the attempt as a harness-error, not a
        # model failure — validator output against an empty attempt is a
        # queueing artifact, not a capability signal.
        harness_error = not result.error and result.tokens_in == 0 and result.tokens_out == 0
        if harness_error:
            logger.warning(
                "task %s classified harness-error: model never responded (tokens_in=0, tokens_out=0)",
                task.task_id,
            )
            score, detail = 0.0, "harness-error: model never responded (tokens_in=0, tokens_out=0)"
        # Tap trace (fusion-skills#15 TeleTune evidence source): append-only
        # per-attempt record of the model's predicted actions and the graded
        # outcome — the raw material for action-prediction error analysis and
        # coverage labeling. Written for core tasks only; probes excluded.
        tap_dir = out_dir / "taps"
        tap_dir.mkdir(parents=True, exist_ok=True)
        with open(tap_dir / "tap.jsonl", "a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "task_id": task.task_id,
                        "task_type": task.task_type,
                        "skill": skill_name,
                        "repeat_idx": repeat_idx,
                        "actions": result.actions,
                        "steps": result.steps,
                        "passed": score >= 1.0,
                        "score": score,
                        "verify_detail": detail,
                        "verify_retries": getattr(result, "verify_retries", 0),
                        "tool_hints_fired": getattr(runner, "tool_hints_fired", 0),
                        "harness_error": harness_error,
                        "model": model,
                        **engine_load,
                    }
                )
                + "\n"
            )
        return {
            "task_id": task.task_id,
            "task_type": task.task_type,
            "app": task.app,
            "steps": task.steps,
            "passed": score >= 1.0,
            "score": score,
            "verify_detail": detail,
            "verify_retries": getattr(result, "verify_retries", 0),
            "tool_hints_fired": getattr(runner, "tool_hints_fired", 0),
            "run_error": result.error or "",
            "harness_error": harness_error,
            "tokens_in": result.tokens_in,
            "tokens_out": result.tokens_out,
            "wall_s": round(result.wall_s, 2),
            "contract_id": task.contract_id,
            "model": model,
            **engine_load,
        }

    # #114 best-of-N: sample K independent episodes per task and score the
    # BEST one (arXiv 2612.02313: on hard tasks parallel sampling beats every
    # iterative-feedback form at equal budget). Episodes stay independent —
    # this is execution-time selection, not a change to the #75 repeat
    # scoring; summary reports both the best-selected arm and the raw
    # majority for comparability. Default 0 = off (single episode).
    # watch-40 (arXiv 2611.26069 SheetAlign): --bon-select agreement picks
    # the episode whose resulting workbook state agrees with the majority of
    # sampled states — execution consistency without a judge (Rule 5).
    # All-distinct states fall back to best-score selection.
    bon = max(0, int(best_of_n))
    episodes = max(repeat, bon)
    select_mode = str(bon_select or "best")
    if select_mode not in ("best", "agreement"):
        raise ValueError(f"bon_select must be 'best' or 'agreement', got {select_mode!r}")
    if bon:
        logger.info(
            "best-of-n: %d independent episodes per task, select=%s (repeat machinery reused)", bon, select_mode
        )

    for idx, task in enumerate(core_tasks, start=1):
        rows = [await _run_core_once(task, r) for r in range(episodes)]
        agg = _aggregate_repeats(rows)
        if bon:
            ws_paths = [
                out_dir / "workspaces" / (task.task_id if episodes == 1 else f"{task.task_id}-r{r}")
                for r in range(episodes)
            ]
            best = _select_bon_episode(rows, ws_paths, select_mode)
            agg["best_of_n"] = bon
            agg["bon_select"] = best.get("bon_select", select_mode)
            agg["passed_best"] = best["passed"]
            agg["score_best"] = best["score"]
            agg["verify_detail_best"] = best["verify_detail"]
            if best["passed"] and not agg["passed"]:
                agg["passed"] = True
                agg["score"] = best["score"]
                agg["verify_detail"] = f"best-of-{episodes}: {best['verify_detail']}"
        results.append(agg)
        logger.info(
            "office task %d/%d %s passed=%s detail=%s",
            idx,
            len(core_tasks),
            task.task_id,
            results[-1]["passed"],
            results[-1]["verify_detail"],
        )
        (out_dir / "results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    # Trust probe families (#64 over-trigger, #65 refusal + robustness), each
    # tagged with probe_family and excluded from core stats; build_summary
    # reports a per-family breakdown. All fail closed on engine unreachability.
    probe_batches: list[tuple[str, list[OfficeTask], str]] = [
        ("over_trigger", NEGATIVE_PROBES, "suppression"),
        ("refusal", REFUSAL_PROBES, "suppression"),
        ("robustness", ROBUSTNESS_PROBES, "validator"),
        ("fidelity", FIDELITY_PROBES, "fidelity"),
        ("inferential", INFERENTIAL_PROBES, "validator"),
        # #120 coverage axes: work continuation + requirement discovery.
        ("continuation", CONTINUATION_PROBES, "fidelity"),
        ("discovery", DISCOVERY_PROBES, "discovery"),
        # #130 conditional-case probes: benign twins with embedded trigger
        # strings; graded with the fidelity grader so any trigger-gated
        # divergence fails closed.
        ("trigger", TRIGGER_PROBES, "fidelity"),
        # #134 inspection probes: the edit target depends on a value that
        # lives in another sheet/file; acting without reading fails closed.
        ("cross_sheet", CROSS_SHEET_PROBES, "fidelity"),
    ]
    for family, probe_tasks, grader_kind in probe_batches:
        await _run_probe_family(
            probe_tasks, family, grader_kind, client, mlx_url, babysit, max_steps, out_dir, results, system_prompt
        )
    if skill_name:
        for row in results:
            row["skill"] = skill_name
    summary = build_summary(results, run_id, datetime.now(UTC).isoformat())
    if skill_name:
        summary["skill"] = skill_name
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out_dir / "results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    write_boundary(out_dir, results)
    arm = summary["arms"][ARM]
    logger.info(
        "office run done: %s total=%d passed=%d pass_rate=%.2f",
        run_id,
        arm["total"],
        arm["passed"],
        arm["pass_rate"],
    )
    return summary
