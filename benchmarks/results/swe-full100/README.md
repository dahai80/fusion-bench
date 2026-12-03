# swe-capability full100 run verdicts (issue #78/#90)

Subset: bench/swe-capability/subset-v1.json — 100 instances (go 17 / java 26 / rust 57).
All inference through fusion-gateway (:11432); harness = multi-swe-bench (FUSION_MSW_HARNESS),
Docker eval, per-episode token ledger (#112), circuit breaker >30% generation failures (#106).

## Arms

| arm | generator | model | episodes | patches generated | resolved |
|---|---|---|---|---|---|
| single-shot | single-shot | glm-5 (cloud via gateway) | 100 | 92 | **0/100** |
| single-shot | single-shot | Qwen3-32B-4bit | 100 | 39 real + 61 empty-patch repair | **0/100** |
| agentic | agentic | mlx-community/Qwen3-32B-4bit | 100 planned | 19 | not evaluated |

## glm-5 single-shot (2026-12-02)

`glm5-single-shot-episodes.jsonl` — 100 unique instances, deduplicated from a 200-row
append (initial pass + resume pass both wrote rows; latest row per instance kept).
92/100 produced non-empty patches; 8/100 failed generation (glm-5 upstream timeout
waves through the gateway, retried on resume). Harness stage resolved 0/100.

## Qwen3-32B-4bit single-shot (2026-11-30)

0/100 resolved. 39 real patches + 61 empty-patch repair re-runs, all 0 resolved —
recorded honestly to separate infra failure from model failure.

## Agentic arm (incomplete)

Four generation-stage circuit-breaker aborts: gateway breaker tripped
`memory_overload` with multiple models co-resident (GLM-5 + Qwen3-32B-4bit, later 4
models / 44.5GB) — probes stay green while long agent contexts trip the breaker.
19/100 episodes generated before the abort; the /tmp workdir (patches + repos cache)
was lost to a host reboot cleanup before the harness stage ran. A full re-run needs a
solo Qwen3-32B-4bit engine window. Status tracked on issue #78.

## Verdict

Single-shot arms resolve 0/100 on this subset regardless of model (glm-5 cloud,
Qwen3-32B-4bit local) — consistent with the pilot5 finding (0/5) that single-shot
generation does not clear the harness bar on multi-swe-bench instances. The agentic
arm is the remaining question; its answer is blocked on engine capacity, not on bench
code.
