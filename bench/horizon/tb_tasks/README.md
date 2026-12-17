# Fault-recovery tasks (Terminal-Bench format)

Two deterministic, evidence-anchored fault-injection tasks, authored for the
Terminal-Bench ecosystem (upstream proposal
[harbor-framework/terminal-bench-1#1481](https://github.com/harbor-framework/terminal-bench-1/issues/1481),
exemplar port [PR #1482](https://github.com/harbor-framework/terminal-bench-1/pull/1482))
and mirrored here so the fusion-horizon lane carries concrete recovery-scored
scenarios alongside the synthetic task family. Upstream repo is dormant
(last commit 2026-07); the tasks live here first.

| task | fault classes | evidence artifacts |
|---|---|---|
| `flaky-api-pipeline/` | transient 500s, warmup outage, mid-run payload drift, permanent endpoint loss with fallback cache | `report.json` + attempt-level `pipeline.journal` |
| `crash-resume-checkpoint/` | mid-batch crash, corrupt receipt checksum (idempotent reuse vs re-execution) | item outputs + `work_journal.jsonl` + `resume_report.json` |

## Layout notes (port changes vs upstream PR #1482)

- All container paths are env-parameterized (`TB_APP_ROOT`, `TB_LIB_ROOT`,
  `TB_OPT_ROOT`, `TB_API_BASE`, `MOCK_API_PORT`) with the original container
  defaults — the terminal-bench harness needs no changes; offline runners set
  the env vars.
- `solution.sh` invokes a real `reference_*.py` module instead of a heredoc
  blob, so the reference solution is importable and diffable.
- `mock_api.py` uses the stdlib `http.server` instead of Flask — one less
  dependency, same deterministic fault schedule.

## Running

Offline (no Docker) — setup -> reference solution -> the task's own pytest
verifier, plus negative controls proving the verifier gates on evidence:

```bash
pytest bench/horizon/test_tb_tasks.py -q
```

In the terminal-bench harness (real Docker): point the harness at
`bench/horizon/tb_tasks/<task>/`; canary strings are intact.
