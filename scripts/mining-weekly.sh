#!/usr/bin/env bash
# Weekly gateway mining run + fail-spike check (issue #131): export gw#755
# correlation rows from the local fusion-gateway admin API, mine hard-case
# candidates into the triage queue, and run the deterministic per-model
# fail-rate spike check. Scheduled via launchd (see
# scripts/com.fusion.mining-weekly.plist). All outputs land under
# bench/mining/week-N/; commit only after human triage.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python}"
GW_URL="${FUSION_GATEWAY_URL:-http://127.0.0.1:11432}"
GW_CONFIG="${FUSION_GATEWAY_CONFIG:-/Users/dahai/fusion/fusion-gateway/config.yaml}"

WEEK="$("$PY" -c 'from datetime import date; print(date.today().isocalendar().week)')"
OUT_DIR="bench/mining/week-${WEEK}"
mkdir -p "$OUT_DIR"

# Admin login comes from the gateway's own config (never echoed).
"$PY" - "$GW_CONFIG" "$GW_URL" "$OUT_DIR/correlation-rows.jsonl" <<'EOF'
import json, sys, urllib.request

config_path, base_url, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
import yaml

config = yaml.safe_load(open(config_path))
admin = config["admin"]
username, password = next(iter(admin["users"].items()))
body = json.dumps({"username": username, "password": password}).encode()
req = urllib.request.Request(
    base_url + "/admin/api/login",
    data=body,
    headers={"Content-Type": "application/json"},
)
token = json.load(urllib.request.urlopen(req, timeout=30))
token = token.get("token") or token.get("jwt") or token.get("access_token")
req = urllib.request.Request(
    base_url + "/admin/api/correlation/records?window_hours=720&limit=100000",
    headers={"Authorization": f"Bearer {token}"},
)
rows = json.load(urllib.request.urlopen(req, timeout=120))
# Gateway returns {count: N, rows: [...]}; a miss here silently exported 0
# rows and turned the fail-spike check false-green (issue #139).
rows = rows if isinstance(rows, list) else (rows.get("rows") or rows.get("records") or [])
if not rows:
    sys.exit("correlation export returned 0 rows — refusing to mine empty window (issue #139)")
with open(out_path, "w", encoding="utf-8") as fh:
    for row in rows:
        fh.write(json.dumps(row) + "\n")
print(f"exported {len(rows)} correlation rows -> {out_path}", file=sys.stderr)
EOF

"$PY" -m fusion_bench.cli mine --week "$WEEK" --gateway-export "$OUT_DIR/correlation-rows.jsonl" --out "$OUT_DIR/candidates.json"
echo "mining weekly: artifacts in $OUT_DIR"
