# W49 Head-to-Head Report (issue #91)

Generated: 2026-12-06T14:00:50.087098+00:00

## Setup

- Suite: swebench-lite weekly slice, 10 real tasks (deterministic week-49 window)
- Arms: cc (Claude Code, cloud default), fc-local-27b (fusion-code on Qwen3.8-27B-4bit-mtp via fusion-mlx)
- Scoring: unmodified multi-swe-bench harness, pass/fail from its own final report — no self-authored verify, no LLM judge
- Provenance: manifest sha256 `d6e26fd7343b7444…`, subset_id swebench-lite-50

## Results

| Arm | Resolved | Total | Win rate |
|-----|----------|-------|----------|
| cc | 0 | 10 | 0.0 |
| fc-local-27b | 0 | 10 | 0.0 |

Per-task: all 10 tasks unresolved by both arms (no winners).

## Arm notes

- **cc**: 10/10 patches produced (500-1415s each) and scored by the upstream harness on rebuilt instance images. 0/10 resolved. Harness verification confirmed real test execution this cycle (e.g. pylint pr-5859: 1 failed, 10 passed — the fix patch did not resolve the target test).
- **fc-local-27b**: 1/10 patches produced (scikit-learn-13142, 2672s) after the resume pass with the health-check cache proxy (`fc-health-proxy.py` on :18499, cached `/v1/models` under fusion-code's hardcoded 3s startup check) and a retry wrapper (5 attempts on transient gateway signatures). The other 9 failed under co-tenant load on the shared gateway: 529 breaker storms ("Repeated 529 Overloaded errors"), 300s stream timeouts ("Request timed out"), and the 7200s agent wall — infra failure, not model failure. Patch-bank resume is safe; only `patch_produced=True` rows are banked. **Final eval (2026-12-15):** the produced patch ran through the unmodified upstream harness on the case-sensitive volume checkout; 0/10 resolved. The 9 unproduced tasks were scored unresolved with explicit infra-failure records carrying the identical cc prompt hash (fairness invariant preserved).

## Fixes landed this cycle

- fusion-bench PR #141: `evaluate_patches` clears stale per-instance `report.json` — the harness otherwise silently reuses old invalid verdicts on re-runs
- fusion-eval#74 (filed): local fc arms get no permission flags; headless runs abort on tool approval. Workaround: `FUSION_EVAL_FC_PATH` wrapper with `--permission-mode bypassPermissions`
- fusion-code#503 (filed): `encodeStreamToMessagesSSE` hardcodes 5-min stream timeout, no env knob
- Engine: 10 idle models unloaded (~57GB) after PrefillMemoryExceededError saturated RAM (91.6/95.5GB)

## Data

- Machine report: `benchmarks/results/headtohead/w49.json`
- Patch banks: `/Users/dahai/bench/h2h/<arm>/patches/model-patches.jsonl` (cc banked 10/10; fc resumes)
