"""Weekly hard-case mining (issue #94) — consumption half of the fusion#17
flywheel: turn captured gateway correlation rows + fusion-code outcome events
into ranked candidate eval-task drafts for human triage.

Read-only and LLM-free by design (#94 cost guard): nothing here calls a model
or writes to any source. No auto-promotion — output is a triage queue only.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

# Outcome severity (#94): reverted and edited_after_accept are the
# highest-signal hard cases — the model's first answer was wrong.
OUTCOME_SEVERITY = {
    "reverted": 3,
    "edited_after_accept": 2,
    "rejected": 1,
    "accepted": 0,
}

# Transport anomaly score: retries/timeouts/5xx on the same correlation id.
ANOMALY_WEIGHTS = {"retries": 1.0, "timeouts": 2.0, "error_5xx": 2.0}

DEFAULT_OUTCOMES_DIR = "~/.fusion-code/outcomes"


def _outcome_rank(event: dict) -> int:
    return OUTCOME_SEVERITY.get(str(event.get("outcome", "")).lower(), 0)


def _transport_anomaly(row: dict) -> float:
    score = 0.0
    for key, weight in ANOMALY_WEIGHTS.items():
        value = row.get(key) or 0
        try:
            score += float(value) * weight
        except (TypeError, ValueError):
            logger.warning("gateway row %r has non-numeric %s: %r", row.get("correlation_id"), key, value)
    return score


def load_outcome_events(path: Path) -> list[dict]:
    """Read one fusion-code outcome-export JSONL file; skip bad lines."""
    events = []
    if not path.exists():
        logger.info("outcome export missing: %s (capture opt-in off or empty week)", path)
        return events
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                logger.warning("skipping malformed outcome line in %s", path)
    logger.info("loaded %d outcome events from %s", len(events), path)
    return events


def load_outcome_events_for_week(outcomes_dir: Path, week: int) -> list[dict]:
    """Aggregate a week's outcome events. Two layouts exist in the wild:
    legacy per-week exports (week-N.jsonl) and the daily captures fusion-code
    writes since the consent layer went live (outcomes-YYYY-MM-DD.jsonl).
    Daily files are filtered on the ISO week of each event's `ts` field so a
    weekly mining pass stays read-only over both layouts."""
    events = list(load_outcome_events(outcomes_dir / f"week-{week}.jsonl"))
    daily = sorted(outcomes_dir.glob("outcomes-*.jsonl"))
    if not daily:
        return events
    from datetime import date

    kept = 0
    seen_files = []
    for path in daily:
        for event in load_outcome_events(path):
            ts = str(event.get("ts") or "")[:10]
            try:
                event_week = date.fromisoformat(ts).isocalendar().week
            except ValueError:
                logger.warning("outcome event with unparsable ts %r in %s", ts, path.name)
                continue
            if event_week == week:
                events.append(event)
                kept += 1
        seen_files.append(path.name)
    logger.info(
        "scanned %d daily capture files (%s): %d events in week %d", len(daily), ", ".join(seen_files), kept, week
    )
    return events


def load_gateway_rows(source: Path | None) -> list[dict]:
    """Read gateway correlation rows for the week. Source is a JSONL export
    written by the gw#755 admin API (the miner stays local/read-only — it
    never calls the gateway itself)."""
    if source is None:
        return []
    if not Path(source).exists():
        logger.info("gateway export missing: %s", source)
        return []
    rows = []
    with open(source, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                logger.warning("skipping malformed gateway line in %s", source)
    logger.info("loaded %d gateway correlation rows from %s", len(rows), rows and source or "(none)")
    return rows


def mine_candidates(outcome_events: list[dict], gateway_rows: list[dict]) -> list[dict]:
    """Join outcome events to gateway rows on correlation id; rank hard cases
    by outcome severity x transport anomaly. Zero-effect on empty inputs."""
    by_cid: dict[str, dict] = {}
    for row in gateway_rows:
        cid = str(row.get("correlation_id") or "").strip()
        if cid:
            by_cid.setdefault(cid, []).append(row)
    candidates = []
    for event in outcome_events:
        severity = _outcome_rank(event)
        if severity <= 0:
            continue  # accepted outcomes are not hard cases
        cid = str(event.get("correlation_id") or "").strip()
        rows = by_cid.get(cid, [])
        anomaly = sum(_transport_anomaly(row) for row in rows)
        if severity < 2 and anomaly <= 0:
            continue  # plain rejections without transport anomalies are noise
        candidates.append(
            {
                "correlation_id": cid,
                "outcome": event.get("outcome"),
                "severity": severity,
                "transport_anomaly": anomaly,
                "rank_score": round(severity * (1.0 + anomaly), 2),
                "repo": event.get("repo") or "",
                "file_path": event.get("file_path") or event.get("file") or "",
                "symptom": str(event.get("symptom") or event.get("summary") or "")[:400],
                "evidence": {
                    "gateway_rows": len(rows),
                    "retries": sum(int(r.get("retries") or 0) for r in rows),
                    "timeouts": sum(int(r.get("timeouts") or 0) for r in rows),
                    "error_5xx": sum(int(r.get("error_5xx") or 0) for r in rows),
                },
            }
        )
    candidates.sort(key=lambda c: (-c["rank_score"], c["correlation_id"]))
    logger.info("mined %d hard-case candidates from %d outcome events", len(candidates), len(outcome_events))
    return candidates


def write_triage_queue(candidates: list[dict], week: int, out_path: Path) -> Path:
    """Write the ranked candidate drafts to the triage queue file. Human
    triage is required before any candidate enters a task pool (#94)."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "week": week,
        "generated_at": datetime.now(UTC).isoformat(),
        "candidate_count": len(candidates),
        "triage_required": True,
        "auto_promotion": False,
        "candidates": candidates,
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    logger.info("triage queue written: %s (%d candidates, week %d)", out_path, len(candidates), week)
    return out_path


def run_mine(week: int, outcomes_dir: Path | None = None, gateway_export: Path | None = None, out: Path | None = None):
    """One weekly mining pass. Both sources are read-only; empty sources
    produce a zero-candidate queue file, never an error (#94 acceptance)."""
    outcomes_dir = Path(os.path.expanduser(str(outcomes_dir or DEFAULT_OUTCOMES_DIR)))
    events = load_outcome_events_for_week(outcomes_dir, week)
    rows = load_gateway_rows(gateway_export)
    candidates = mine_candidates(events, rows)
    out = Path(out) if out else Path(f"bench/mining/week-{week}/candidates.json")
    write_triage_queue(candidates, week, out)
    return {
        "week": week,
        "outcome_events": len(events),
        "gateway_rows": len(rows),
        "candidates": len(candidates),
        "queue": str(out),
    }
