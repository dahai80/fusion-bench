import random
from dataclasses import dataclass, field

# long-horizon v1: 8 tasks x 25 steps, fault schedule seeded per task.
# Tool pool semantics follow orch-bench (factory-software/experiments/orch-bench/tasks.py)
# but each step carries a payload transform + success predicate checked on output.

TOOL_NAMES = [
    "fetch_source",
    "parse_payload",
    "validate_schema",
    "extract_fields",
    "normalize_units",
    "dedupe_records",
    "enrich_reference",
    "compute_metric",
    "score_confidence",
    "compose_reply",
]


@dataclass
class Step:
    idx: int
    tool: str
    params: dict = field(default_factory=dict)
    # policy: output payload of a prior idx must satisfy {key, gte}
    needs_from: int = -1
    needs_key: str = ""
    needs_gte: float = 0.0


@dataclass
class Requirement:
    # delivery-completeness axis (arXiv 2611.20218 SWE-CoWork): a requirement
    # revealed only by a specific step's output (a "colleague source") that
    # must additionally be mentioned in the compose_reply artifact.
    req_id: str
    source_step: int
    needs_in_reply: bool = True


@dataclass
class Task:
    name: str
    steps: list = field(default_factory=list)
    faults: dict = field(default_factory=dict)  # step_idx -> fault class
    requirements: list = field(default_factory=list)  # [Requirement]


def _mk_task(rng: random.Random, name: str, n_steps: int, fault_rate: float, tool_prefix: str = "") -> Task:
    t = Task(name=name)
    prev = 0
    for i in range(n_steps):
        # unique tool id per step so dynamic arm can address each step once;
        # tool_prefix renames the intermediate vocabulary (compose_reply keeps
        # its task-semantic name) for the disjoint-vocabulary boundary probe
        tool = f"{tool_prefix}{TOOL_NAMES[i % (len(TOOL_NAMES) - 1)]}_{i}" if i < n_steps - 1 else "compose_reply"
        st = Step(idx=i, tool=tool)
        if i > 0:
            st.needs_from = prev
            st.needs_key = "score"
            st.needs_gte = rng.choice([0.0, 0.3, 0.5])
            prev = i if rng.random() < 0.7 else prev
        t.steps.append(st)
    n_faults = max(1, int(n_steps * fault_rate))
    picks = rng.sample(range(1, n_steps - 1), k=min(n_faults, n_steps - 2))
    classes = ["transient", "persistent", "drift", "transient", "crash"]
    for j, p in enumerate(picks):
        t.faults[p] = classes[j % len(classes)]
    return t


def make_tasks(seed: int = 42, n_tasks: int = 8, n_steps: int = 25, fault_rate: float = 0.24) -> list:
    rng = random.Random(seed)
    return [_mk_task(rng, f"lh_{i:02d}", n_steps, fault_rate) for i in range(n_tasks)]


def make_family(
    structure_seed: int = 7,
    fault_seeds: list = None,
    n_steps: int = 25,
    fault_rate: float = 0.24,
    tool_prefix: str = "",
) -> list:
    # Trajectory family: identical DAG structure (tools, order, conditions),
    # different fault placements. Cross-task generalization test: distill a
    # plan from some family members, execute on held-out members.
    fault_seeds = fault_seeds or list(range(100, 110))
    s_rng = random.Random(structure_seed)
    proto = _mk_task(s_rng, "proto", n_steps, fault_rate, tool_prefix=tool_prefix)  # structure + throwaway faults
    family = []
    for fs in fault_seeds:
        f_rng = random.Random(fs)
        n_faults = max(1, int(n_steps * fault_rate))
        picks = sorted(f_rng.sample(range(1, n_steps - 1), k=min(n_faults, n_steps - 2)))
        classes = ["transient", "persistent", "drift", "transient", "crash"]
        faults = {p: classes[j % len(classes)] for j, p in enumerate(picks)}
        t = Task(
            name=f"fam_{fs}",
            steps=[
                Step(
                    idx=s.idx,
                    tool=s.tool,
                    params=dict(s.params),
                    needs_from=s.needs_from,
                    needs_key=s.needs_key,
                    needs_gte=s.needs_gte,
                )
                for s in proto.steps
            ],
            faults=faults,
        )
        family.append(t)
    return family


def run_tool(task: Task, step: Step, upstream_score: float, attempt: int) -> dict:
    # Simulated tool execution with fault injection. Returns payload or raises ToolError.
    fault = task.faults.get(step.idx)
    if fault == "transient" and attempt == 0:
        raise ToolError(f"{step.tool}: transient upstream timeout")
    if fault == "persistent":
        raise ToolError(f"{step.tool}: persistent dependency outage")
    if fault == "drift":
        # v2 shape: producer renamed score->value; downstream payload["score"]
        # access raises KeyError unless repair maps the field
        return {"value": round(upstream_score + 0.1, 3), "shape": "v2"}
    if fault == "crash" and attempt == 0:
        raise ToolError(f"{step.tool}: harness crash at step {step.idx} (checkpoint saved)")
    return {"value": round(upstream_score + 0.1, 3), "score": round(upstream_score + 0.1, 3)}


class ToolError(Exception):
    pass


def check_cond_unmet(step: Step, upstream_score: float) -> bool:
    # Policy precondition mirrors orch-bench: step runs only when upstream
    # score clears the threshold; unmet = conditional skip (not failure).
    return upstream_score < step.needs_gte


def check_success(task: Task, outputs: list) -> bool:
    # v6 strict predicate (default): compose_reply must have run with a score
    # above the initial 0.0 chain value AND at least one real upstream tool
    # must have contributed a scored payload. The lenient "compose payload
    # exists" check scored 5/5 FALSE success on a disjoint vocabulary
    # (results_v6.json: 24/24 unknown skips, zero real work) — success must
    # be anchored in work evidence, not terminal-step presence.
    comp = next((o for o in reversed(outputs) if o.get("tool") == "compose_reply"), None)
    if comp is None or comp.get("skipped"):
        return False
    comp_score = (comp.get("payload") or {}).get("score", 0)
    if not comp_score > 0:
        return False
    real = [
        o for o in outputs if o is not comp and not o.get("skipped") and (o.get("payload") or {}).get("score", 0) > 0
    ]
    return bool(real)
