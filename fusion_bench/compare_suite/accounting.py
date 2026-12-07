"""Task-efficiency accounting: versioned records, golden bills, all-attempt metric (issue #142).

Implements the P0 scope of architecture/task-efficiency-1207.md (§2 data contract,
§3 metering rules, §3.6 output row contract): four logical record kinds with a
versioned schema, three hand-built golden bills that must reconcile exactly, and
the `all_attempt_tokens_per_accepted_item` metric — total measured tokens across
ALL attempts (including failures and rework) divided by unique accepted items.
The legacy `tokens_per_completed_task` keeps its name and historical semantics;
the new denominator never mixes into old trend data.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "1.0.0"
ACCOUNTING_VERSION = "1.0.0"
GOLDEN_DIR = Path(__file__).parent / "golden"

# Plan §2 data contract: required fields per logical record kind. Types are
# checked loosely (str/int/float/bool/dict/list/None) — the validator's job is
# to reject samples missing required fields or with wrong scalar types, not to
# be a full JSON Schema engine.
RECORD_REQUIRED: dict[str, dict[str, str]] = {
    "work_item": {
        "tenant_id": "str",
        "product": "str",
        "work_item_id": "str",
        "business_ref": "str",
        "task_type": "str",
        "accepted_rule_version": "str",
        "final_status": "str",
        "final_status_at": "str",
    },
    "attempt": {
        "tenant_id": "str",
        "product": "str",
        "work_item_id": "str",
        "run_id": "str",
        "attempt_id": "str",
        "trace_id": "str",
        "arm": "str",
        "started_at": "str",
    },
    "model_call": {
        "logical_call_id": "str",
        "upstream_call_id": "str",
        "work_item_id": "str",
        "attempt_id": "str",
        "model": "str",
        "usage_source": "str",
        "input_tokens": "int",
        "output_tokens": "int",
    },
    "outcome": {
        "work_item_id": "str",
        "artifact_digest": "str",
        "status": "str",
        "verifier": "str",
        "verifier_version": "str",
        "decided_at": "str",
    },
}

# Plan §3.2: usage provenance. unknown means no final usage was obtained — it
# must never be accounted as zero, only as an open lower bound.
USAGE_SOURCES = ("reported", "estimated", "unknown", "confirmed_zero")
OUTCOME_STATUSES = ("accepted", "rejected", "cancelled", "pending")


def validate_record(kind: str, record: dict) -> None:
    """Reject a sample missing any required field or with a wrong scalar type.

    Raises ValueError naming the first offending field; passes silently when
    the record satisfies the versioned contract."""
    spec = RECORD_REQUIRED.get(kind)
    if spec is None:
        raise ValueError(f"unknown record kind: {kind}")
    if not isinstance(record, dict):
        raise ValueError(f"{kind}: record must be an object, got {type(record).__name__}")
    for field, type_name in spec.items():
        if field not in record or record[field] is None:
            raise ValueError(f"{kind}: missing required field: {field}")
        value = record[field]
        if type_name == "str" and not isinstance(value, str):
            raise ValueError(f"{kind}: field {field} must be str, got {type(value).__name__}")
        if type_name == "int" and (not isinstance(value, int) or isinstance(value, bool)):
            raise ValueError(f"{kind}: field {field} must be int, got {type(value).__name__}")
    if kind == "model_call" and record["usage_source"] not in USAGE_SOURCES:
        raise ValueError(f"model_call: usage_source must be one of {USAGE_SOURCES}, got {record['usage_source']}")
    if kind == "outcome" and record["status"] not in OUTCOME_STATUSES:
        raise ValueError(f"outcome: status must be one of {OUTCOME_STATUSES}, got {record['status']}")


def load_golden_bill(name: str) -> dict:
    """Load one golden bill fixture (schema_version/accounting_version pinned)."""
    path = GOLDEN_DIR / f"{name}.json"
    bill = json.loads(path.read_text(encoding="utf-8"))
    if bill.get("schema_version") != SCHEMA_VERSION or bill.get("accounting_version") != ACCOUNTING_VERSION:
        raise ValueError(
            f"{path.name}: schema_version/accounting_version mismatch: "
            f"{bill.get('schema_version')}/{bill.get('accounting_version')} != {SCHEMA_VERSION}/{ACCOUNTING_VERSION}"
        )
    return bill


def reconcile_bill(bill: dict) -> dict:
    """Reconcile one task bill: sub-item sums must equal the ledger total.

    Unknown-usage calls contribute 0 measured tokens but force complete=False
    and a lower-bound result (plan §3.2: unknown is never zero). Raises
    ValueError on drift or contract violations."""
    calls = bill.get("model_calls")
    if not isinstance(calls, list) or not calls:
        raise ValueError("bill: model_calls must be a non-empty list")
    measured_total = 0
    has_unknown = False
    for call in calls:
        validate_record("model_call", call)
        if call["usage_source"] == "unknown":
            has_unknown = True
            continue
        measured_total += call["input_tokens"] + call["output_tokens"]
    declared = bill.get("measured_total_tokens")
    if measured_total != declared:
        raise ValueError(f"bill {bill.get('cohort')}: sub-item sum {measured_total} != ledger total {declared}")
    return {
        "cohort": bill["cohort"],
        "measured_total_tokens": measured_total,
        "measured_calls": sum(1 for c in calls if c["usage_source"] != "unknown"),
        "unknown_usage_calls": sum(1 for c in calls if c["usage_source"] == "unknown"),
        "complete": not has_unknown,
        "is_lower_bound": has_unknown,
    }


def build_efficiency_row(
    cohort: str,
    bills: list[dict],
    as_of: str,
) -> dict:
    """Plan §3.3 main metric over a cohort of task bills.

    all_attempt_tokens_per_accepted_item = measured tokens across ALL attempts
    (failures and rework included) / unique accepted items. Zero accepted items
    yields None plus the consumed count (N/A display); any unknown-usage call
    marks the row incomplete/provisional with a lower-bound token total."""
    if not bills:
        return {
            "schema_version": SCHEMA_VERSION,
            "accounting_version": ACCOUNTING_VERSION,
            "cohort": cohort,
            "as_of": as_of,
            "sample_count": 0,
            "complete": False,
            "status": "INCOMPLETE",
            "all_attempt_tokens_per_accepted_item": None,
            "measured_total_tokens": 0,
            "accepted_items": 0,
        }
    total = 0
    complete = True
    accepted: set[str] = set()
    for bill in bills:
        recon = reconcile_bill(bill)
        total += recon["measured_total_tokens"]
        complete = complete and recon["complete"]
        for outcome in bill.get("outcomes", []):
            validate_record("outcome", outcome)
            if outcome["status"] == "accepted":
                accepted.add(outcome["work_item_id"])
    row = {
        "schema_version": SCHEMA_VERSION,
        "accounting_version": ACCOUNTING_VERSION,
        "cohort": cohort,
        "as_of": as_of,
        "sample_count": len(bills),
        "complete": complete,
        "status": "OK" if complete else "INCOMPLETE",
        "accepted_items": len(accepted),
        "measured_total_tokens": total,
        "all_attempt_tokens_per_accepted_item": round(total / len(accepted), 1) if accepted else None,
        "is_lower_bound": not complete,
    }
    if not accepted:
        row["note"] = f"n/a: 0 accepted items, {total} tokens consumed"
    return row
