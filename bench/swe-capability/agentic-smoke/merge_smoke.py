"""Merge per-language agentic smoke episode files with the generator's
per-instance token usage (gateway usage accounting) into one episodes.jsonl.

Every merged row carries: generator, model, env (endpoint + token budget +
harness), tokens_in / tokens_out (input/output, real measured values from the
generation usage ledger — generation_failed rows keep their actual spend).
Usage rows are joined by instance_id; an episode with no usage row is a bug
and fails loud (no synthetic zeros).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ART = Path(__file__).resolve().parent
LANGS = ("go", "java", "rust")


def main() -> int:
    usage_path = ART / "generation-usage.jsonl"
    usage = {}
    for line in usage_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        usage[rec["instance_id"]] = rec
    merged = []
    for lang in LANGS:
        ep_path = ART / f"episodes-{lang}.jsonl"
        if not ep_path.exists():
            print(f"missing episodes file: {ep_path}", file=sys.stderr)
            return 1
        for line in ep_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            u = usage.get(row["instance_id"])
            if u is None:
                print(f"no usage record for {row['instance_id']} — refusing to invent token counts", file=sys.stderr)
                return 1
            row["tokens_in"] = u["tokens_in"]
            row["tokens_out"] = u["tokens_out"]
            row["env"] = {
                "base_url": u.get("base_url", ""),
                "token_budget": u.get("token_budget"),
                "rounds_used": u.get("rounds_used"),
                "apply_fixes": u.get("apply_fixes"),
                "gen_status": u.get("status"),
                "gen_error": u.get("error"),
                "harness": row.get("harness", ""),
                "harness_dir": "/Volumes/mswb/multi-swe-bench-main",
            }
            merged.append(row)
    out = ART / "episodes.jsonl"
    with open(out, "w", encoding="utf-8") as fh:
        for row in merged:
            fh.write(json.dumps(row) + "\n")
    resolved = sum(1 for r in merged if r.get("resolved") is True)
    failed_gen = sum(1 for r in merged if r.get("generation_failed") is True)
    tok_in = sum(r["tokens_in"] for r in merged)
    tok_out = sum(r["tokens_out"] for r in merged)
    print(
        f"merged {len(merged)} rows -> {out}: resolved={resolved} generation_failed={failed_gen} "
        f"tokens_in={tok_in} tokens_out={tok_out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
