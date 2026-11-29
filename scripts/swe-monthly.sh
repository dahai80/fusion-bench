#!/usr/bin/env bash
# Local monthly swe-capability refresh (issue #74): re-download pinned sources
# via the mirror, rebuild the subset, verify it matches the committed manifest,
# then run real docker episodes when a harness checkout is configured
# (FUSION_MSW_HARNESS). Run via cron or fusion-sv schedule; commit refreshed
# artifacts only when verify passes.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python}"
SRC_DIR="${SRC_DIR:-/tmp/msw-src}"
SUBSET="bench/swe-capability/subset-v1.json"

mkdir -p "$SRC_DIR"
"$PY" - <<PYEOF
import json, subprocess, pathlib
subset = json.load(open("$SUBSET"))
for src in subset["sources"]:
    url = f"{subset['source_mirror']}/datasets/{subset['source_dataset']}/resolve/main/{src['source_path']}"
    out = pathlib.Path("$SRC_DIR") / src["file"]
    if not out.exists() or out.stat().st_size != src["size"]:
        subprocess.run(["curl", "-sL", "--fail", "-A", "fusion-bench", url, "-o", str(out)], check=True)
    print(f"ready {src['file']}")
PYEOF

"$PY" -m fusion_bench.cli swe-capability subset --sources "$SRC_DIR" --out /tmp/subset-check.json
diff "$SUBSET" /tmp/subset-check.json
echo "swe-capability: subset reproduces from pinned sources"

if [ -n "${FUSION_MSW_HARNESS:-}" ] && [ -n "${SWE_MODEL:-}" ]; then
    "$PY" -m fusion_bench.cli swe-capability run \
        --subset "$SUBSET" --model "$SWE_MODEL" --sources "$SRC_DIR" \
        --workdir /tmp/msw-eval --out bench/swe-capability/episodes.jsonl
    "$PY" -m fusion_bench.cli swe-capability report \
        --episodes bench/swe-capability/episodes.jsonl --subset "$SUBSET" \
        --model "$SWE_MODEL" --out bench/swe-capability
    "$PY" -m fusion_bench.cli swe-capability verify \
        --episodes bench/swe-capability/episodes.jsonl \
        --report bench/swe-capability/swe-capability-report.json
    echo "swe-capability: episodes + report verified"
else
    echo "swe-capability: FUSION_MSW_HARNESS or SWE_MODEL unset — episode run skipped (report stays insufficient)"
fi

if [ "${COMMIT:-0}" = "1" ]; then
    git add bench/swe-capability/
    if ! git diff --cached --quiet; then
        git commit -m "chore(swe-capability): monthly refresh"
        git push origin main
    fi
fi
