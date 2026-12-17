import unittest

from delivery import (
    compose_reply_payload,
    delivered,
    delivery_gaps,
    recovered_requirements,
)
from tasks import Requirement, Step, Task


def mk_task():
    return Task(
        name="t1",
        steps=[
            Step(idx=0, tool="fetch_source", params={"channel": "alice"}),
            Step(idx=1, tool="fetch_source", params={"channel": "bob"}),
            Step(idx=2, tool="compose_reply", params={}),
        ],
        faults={},
        requirements=[
            Requirement(req_id="R1", source_step=0, needs_in_reply=True),
            Requirement(req_id="R2", source_step=1, needs_in_reply=True),
        ],
    )


def outputs_for(recovered):
    outs = []
    for idx, tool in [(0, "fetch_source"), (1, "fetch_source"), (2, "compose_reply")]:
        payload = {"score": 1.0}
        if tool == "fetch_source" and idx in recovered:
            payload["reveals"] = [f"R{idx + 1}"]
        if tool == "compose_reply":
            payload["reply"] = {"mentions": sorted(f"R{idx + 1}" for idx in recovered)}
        outs.append({"step_idx": idx, "tool": tool, "payload": payload, "ok": True})
    return outs


class DeliveryTest(unittest.TestCase):
    def test_full_recovery_is_delivered(self):
        task = mk_task()
        outs = outputs_for({0, 1})
        self.assertEqual(recovered_requirements(task, outs), {"R1", "R2"})
        self.assertTrue(delivered(task, outs))

    def test_skipped_source_passes_success_but_not_delivered(self):
        task = mk_task()
        outs = outputs_for({0})
        self.assertEqual(delivery_gaps(task, outs), {"missing_recovery": ["R2"], "missing_in_reply": []})
        self.assertFalse(delivered(task, outs))

    def test_reply_missing_mention_is_gap(self):
        task = mk_task()
        outs = outputs_for({0, 1})
        outs[2]["payload"]["reply"]["mentions"] = ["R1"]
        self.assertEqual(delivery_gaps(task, outs)["missing_in_reply"], ["R2"])
        self.assertFalse(delivered(task, outs))

    def test_reply_payload_extractor(self):
        outs = outputs_for({0, 1})
        self.assertEqual(compose_reply_payload(outs), {"mentions": ["R1", "R2"]})


if __name__ == "__main__":
    unittest.main()


class DeliveryHistoryTest(unittest.TestCase):
    def _task(self):
        return Task(
            name="d1",
            steps=[
                Step(idx=0, tool="fetch_source", params={"channel": "alice"}),
                Step(idx=1, tool="fetch_source", params={"channel": "bob"}),
                Step(idx=2, tool="compose_reply", params={}),
            ],
            requirements=[
                Requirement(req_id="R1", source_step=0),
                Requirement(req_id="R2", source_step=1),
            ],
        )

    def _history(self, order):
        # fetch_source occurrences get sequential source-step idx values,
        # matching run_dynamic history entries that carry "idx".
        fetch_idx = 0
        out = []
        for turn, tool in enumerate(order):
            idx = 2 if tool == "compose_reply" else fetch_idx
            if tool == "fetch_source":
                fetch_idx += 1
            out.append({"turn": turn, "idx": idx, "tool": tool, "score": 1.0, "payload": {"score": 1.0}})
        return out

    def test_all_sources_before_reply_delivered(self):
        from delivery import delivery_report_from_history

        rep = delivery_report_from_history(
            self._task(), self._history(["fetch_source", "fetch_source", "compose_reply"])
        )
        self.assertTrue(rep["delivered"])
        self.assertEqual(rep["missing_recovery"], [])

    def test_reply_before_second_source_missing_recovery(self):
        from delivery import delivery_report_from_history

        rep = delivery_report_from_history(self._task(), self._history(["fetch_source", "compose_reply"]))
        self.assertFalse(rep["delivered"])
        self.assertEqual(rep["missing_recovery"], ["R2"])

    def test_recovery_after_reply_counts_as_missing_in_reply(self):
        from delivery import delivery_report_from_history

        rep = delivery_report_from_history(
            self._task(), self._history(["compose_reply", "fetch_source", "fetch_source"])
        )
        self.assertFalse(rep["delivered"])
        self.assertEqual(rep["missing_in_reply"], ["R1", "R2"])

    def test_make_delivery_task_declares_requirements(self):
        from delivery import make_delivery_task

        task = make_delivery_task(7)
        self.assertEqual(len(task.requirements), 3)
        fetch_steps = [s for s in task.steps if s.tool.startswith("fetch_source")]
        self.assertEqual(len(fetch_steps), 3)
        self.assertEqual(task.steps[-1].tool, "compose_reply")
