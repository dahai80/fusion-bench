import unittest

from delivery import validate_claim_evidence
from tasks import Requirement, Step, Task


def mk_task():
    return Task(
        name="e1",
        steps=[
            Step(idx=0, tool="fetch_source_alice", params={}),
            Step(idx=1, tool="fetch_source_bob", params={}),
            Step(idx=2, tool="compose_reply", params={}),
        ],
        faults={},
        requirements=[
            Requirement(req_id="R1", source_step=0),
            Requirement(req_id="R2", source_step=1),
        ],
    )


def history(turns):
    # turns: list of (idx, tool); reply payload may carry evidence refs.
    out = []
    for turn, (idx, tool) in enumerate(turns):
        e = {"turn": turn, "idx": idx, "tool": tool, "score": 1.0, "payload": {"score": 1.0}}
        if tool == "compose_reply":
            e["payload"]["reply"] = {"evidence": TURNS_EVIDENCE.get("refs", [])}
        if tool.startswith("fetch_source") and idx in TURNS_EVIDENCE.get("reveals", {}):
            e["payload"]["reveals"] = TURNS_EVIDENCE["reveals"][idx]
        out.append(e)
    return out


TURNS_EVIDENCE = {}


class EvidenceContractTest(unittest.TestCase):
    def setUp(self):
        TURNS_EVIDENCE.clear()

    def test_valid_claim_with_full_evidence_accepted(self):
        TURNS_EVIDENCE["reveals"] = {0: ["R1"], 1: ["R2"]}
        TURNS_EVIDENCE["refs"] = [{"req_id": "R1", "source_step": 0}, {"req_id": "R2", "source_step": 1}]
        h = history([(0, "fetch_source_alice"), (1, "fetch_source_bob"), (2, "compose_reply")])
        rep = validate_claim_evidence(mk_task(), h)
        self.assertTrue(rep["claim_valid"])
        self.assertEqual(rep["rejected"], [])

    def test_premature_claim_with_no_sources_rejected(self):
        # The instruct-arm bench failure mode: handoff on turn 1, nothing ran.
        TURNS_EVIDENCE["refs"] = []
        h = history([(2, "compose_reply")])
        rep = validate_claim_evidence(mk_task(), h)
        self.assertFalse(rep["claim_valid"])
        self.assertEqual(
            rep["rejected"],
            [{"req_id": "R1", "reason": "no_executed_source"}, {"req_id": "R2", "reason": "no_executed_source"}],
        )

    def test_fabricated_ref_source_never_revealed_rejected(self):
        TURNS_EVIDENCE["reveals"] = {0: ["R1"]}
        TURNS_EVIDENCE["refs"] = [{"req_id": "R2", "source_step": 0}]
        h = history([(0, "fetch_source_alice"), (2, "compose_reply")])
        rep = validate_claim_evidence(mk_task(), h)
        self.assertFalse(rep["claim_valid"])
        self.assertEqual(
            rep["rejected"],
            [{"req_id": "R1", "reason": "unclaimed"}, {"req_id": "R2", "reason": "source_not_revealing"}],
        )

    def test_recovery_after_reply_rejected(self):
        TURNS_EVIDENCE["reveals"] = {0: ["R1"], 1: ["R2"]}
        TURNS_EVIDENCE["refs"] = [{"req_id": "R1", "source_step": 0}, {"req_id": "R2", "source_step": 1}]
        h = history([(0, "fetch_source_alice"), (2, "compose_reply"), (1, "fetch_source_bob")])
        rep = validate_claim_evidence(mk_task(), h)
        self.assertFalse(rep["claim_valid"])
        self.assertEqual(rep["rejected"], [{"req_id": "R2", "reason": "source_after_reply"}])

    def test_missing_ref_counts_as_no_executed_source(self):
        TURNS_EVIDENCE["reveals"] = {0: ["R1"], 1: ["R2"]}
        TURNS_EVIDENCE["refs"] = [{"req_id": "R1", "source_step": 0}]
        h = history([(0, "fetch_source_alice"), (1, "fetch_source_bob"), (2, "compose_reply")])
        rep = validate_claim_evidence(mk_task(), h)
        self.assertFalse(rep["claim_valid"])
        self.assertEqual(rep["rejected"], [{"req_id": "R2", "reason": "unclaimed"}])


if __name__ == "__main__":
    unittest.main()
