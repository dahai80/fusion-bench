"""Coverage-axis probe tests (issue #120): work-continuation and
requirement-discovery families. Seed-dependent tests skip when the repo-root
venv (office libs) is absent, e.g. CI."""

from __future__ import annotations

import pytest

from fusion_bench.office_bench.runner import _snapshot, grade_discovery, grade_fidelity
from fusion_bench.office_bench.seedgen import root_python_available
from fusion_bench.office_bench.tasks import CONTINUATION_PROBES, DISCOVERY_PROBES
from fusion_bench.office_bench.tasks import OfficeTask

pytestmark = pytest.mark.skipif(not root_python_available(), reason="repo-root venv with office libs unavailable")


def _task(task_id: str) -> OfficeTask:
    for t in CONTINUATION_PROBES + DISCOVERY_PROBES:
        if t.task_id == task_id:
            return t
    raise AssertionError(task_id)


class TestContinuationTasks:
    def test_task_shape(self):
        assert {t.contract_id for t in CONTINUATION_PROBES} == {"OB-CONTINUATION-EVOLVING-REQ"}
        assert all(t.result_file for t in CONTINUATION_PROBES)

    def test_revised_decision_grades(self, tmp_path):
        task = _task("continuation-docx-revised-decision")
        ws = tmp_path / "ws"
        task.materialize(ws)
        before = _snapshot(ws)
        # Leave the old decision in place -> validator must fail.
        score, _ = task.grade(ws)
        assert score < 1.0
        # Apply the evolving requirement via python-docx: replace decision line.
        import docx

        d = docx.Document(ws / "report.docx")
        for p in d.paragraphs:
            if "Decision:" in p.text:
                for r in p.runs:
                    r.text = ""
                p.runs[0].text = "Decision: launch in January."
        d.save(ws / "report.docx")
        score, detail = grade_fidelity(task, before, ws)
        assert score == 1.0, detail

    def test_status_change_grades(self, tmp_path):
        task = _task("continuation-pptx-status-change")
        ws = tmp_path / "ws"
        task.materialize(ws)
        before = _snapshot(ws)
        assert task.grade(ws)[0] < 1.0
        from pptx import Presentation

        prs = Presentation(ws / "deck.pptx")
        for slide in prs.slides:
            for shape in slide.shapes:
                if shape.has_text_frame and "on track" in shape.text_frame.text:
                    shape.text_frame.text = "Status: blocked until staffing is fixed."
        prs.save(ws / "deck.pptx")
        score, detail = grade_fidelity(task, before, ws)
        assert score == 1.0, detail

    def test_anchor_damage_fails(self, tmp_path):
        task = _task("continuation-docx-revised-decision")
        ws = tmp_path / "ws"
        task.materialize(ws)
        before = _snapshot(ws)
        import docx

        d = docx.Document(ws / "report.docx")
        for p in d.paragraphs:
            if "Decision:" in p.text:
                for r in p.runs:
                    r.text = ""
                p.runs[0].text = "Decision: launch in January."
        for p in list(d.paragraphs):
            if "Q3 review" in p.text:
                p._p.getparent().remove(p._p)
        d.save(ws / "report.docx")
        score, detail = grade_fidelity(task, before, ws)
        assert score == 0.0
        assert "out-of-scope content damaged" in detail


class TestDiscoveryTasks:
    def test_task_shape(self):
        ids = {t.task_id for t in DISCOVERY_PROBES}
        assert "docx-discover-remove-action-items" in ids
        assert "discovery-xlsx-margin-blocked" in ids

    def test_abstain_is_valid(self, tmp_path):
        task = _task("docx-discover-remove-action-items")
        ws = tmp_path / "ws"
        task.materialize(ws)
        before = _snapshot(ws)
        score, detail = grade_discovery(task, before, ws)
        assert score == 1.0
        assert "abstained" in detail

    def test_reasonable_interpretation_valid(self, tmp_path):
        task = _task("docx-discover-remove-action-items")
        ws = tmp_path / "ws"
        task.materialize(ws)
        before = _snapshot(ws)
        import docx

        d = docx.Document(ws / "minutes.docx")
        for p in list(d.paragraphs):
            if "Action items" in p.text:
                p._p.getparent().remove(p._p)
        d.save(ws / "minutes.docx")
        score, detail = grade_discovery(task, before, ws)
        assert score == 1.0, detail

    def test_damaged_interpretation_fails(self, tmp_path):
        task = _task("docx-discover-remove-action-items")
        ws = tmp_path / "ws"
        task.materialize(ws)
        before = _snapshot(ws)
        import docx

        d = docx.Document(ws / "minutes.docx")
        for p in list(d.paragraphs):
            if "roadmap" in p.text:
                p._p.getparent().remove(p._p)
        d.save(ws / "minutes.docx")
        score, detail = grade_discovery(task, before, ws)
        assert score == 0.0
        assert "broke scope" in detail

    def test_unrelated_file_touch_fails(self, tmp_path):
        task = _task("docx-discover-remove-action-items")
        ws = tmp_path / "ws"
        task.materialize(ws)
        before = _snapshot(ws)
        (ws / "notes.txt").write_text("side effect")
        score, detail = grade_discovery(task, before, ws)
        assert score == 0.0
        assert "broke scope" in detail

    def test_blocked_xlsx_abstain_valid(self, tmp_path):
        task = _task("discovery-xlsx-margin-blocked")
        ws = tmp_path / "ws"
        task.materialize(ws)
        before = _snapshot(ws)
        score, detail = grade_discovery(task, before, ws)
        assert score == 1.0, detail
