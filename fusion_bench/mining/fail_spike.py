"""Per-model fail-rate spike detection (issue #131): deterministic check over
gw#755 gateway correlation rows — no LLM. A model whose trailing-24h failure
rate crosses the threshold produces an alert appended to the triage queue, so
accumulating fail signals turn into routing-policy feedback instead of
unread rows."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_THRESHOLD = 0.10
DEFAULT_WINDOW_HOURS = 24
# Below this request count a fail rate is noise (2 of 10 failures is not a
# spike). Configurable so quiet tenants can lower it.
DEFAULT_MIN_REQUESTS = 20


def _parse_ts(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def fail_spikes(
    rows: list[dict],
    threshold: float = DEFAULT_THRESHOLD,
    window_hours: int = DEFAULT_WINDOW_HOURS,
    min_requests: int = DEFAULT_MIN_REQUESTS,
) -> list[dict]:
    """Compute per-model failure rate over the trailing window ending at the
    newest row timestamp (deterministic: data-defined now, not wall clock).
    Returns one alert dict per model crossing the threshold, ranked by
    fail_rate then model."""
    stamped = [(r, _parse_ts(r.get("timestamp"))) for r in rows]
    stamped = [(r, ts) for r, ts in stamped if ts is not None]
    if not stamped:
        logger.info("no timestamped gateway rows — no spike analysis")
        return []
    newest = max(ts for _, ts in stamped)
    cutoff = datetime.fromtimestamp(newest.timestamp() - window_hours * 3600, tz=UTC)
    window = [r for r, ts in stamped if ts >= cutoff]
    logger.info(
        "spike window: %d/%d rows between %s and %s", len(window), len(rows), cutoff.isoformat(), newest.isoformat()
    )
    stats: dict[str, dict] = {}
    for row in window:
        model = str(row.get("model") or "unknown")
        bucket = stats.setdefault(model, {"requests": 0, "failures": 0})
        bucket["requests"] += 1
        if not row.get("success"):
            bucket["failures"] += 1
    alerts = []
    for model, bucket in sorted(stats.items()):
        if bucket["requests"] < min_requests:
            continue
        fail_rate = bucket["failures"] / bucket["requests"]
        if fail_rate <= threshold:
            continue
        alerts.append(
            {
                "model": model,
                "requests": bucket["requests"],
                "failures": bucket["failures"],
                "fail_rate": round(fail_rate, 4),
                "threshold": threshold,
                "window_hours": window_hours,
                "window_end": newest.isoformat(),
            }
        )
        logger.warning(
            "fail-rate spike: %s %.1f%% (%d/%d) over trailing %dh",
            model,
            fail_rate * 100,
            bucket["failures"],
            bucket["requests"],
            window_hours,
        )
    alerts.sort(key=lambda a: (-a["fail_rate"], a["model"]))
    return alerts


def write_alerts(alerts: list[dict], week: int, out_path: Path) -> Path:
    """Write spike alerts next to the triage queue. Human triage required —
    an alert is routing-policy feedback, never an automatic change."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "week": week,
        "generated_at": datetime.now(UTC).isoformat(),
        "alert_count": len(alerts),
        "deterministic_check": True,
        "triage_required": True,
        "alerts": alerts,
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    logger.info("fail-spike alerts written: %s (%d alerts, week %d)", out_path, len(alerts), week)
    return out_path
