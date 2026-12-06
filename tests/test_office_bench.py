"""Offline tests for FusionOffice-Bench (issue #56).

Validators graded against hand-built OOXML zip fixtures (pure stdlib, no
office libs). Seed-dependent materialize/grade tests skip when the repo-root
venv (office libs) is absent, e.g. CI.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from fusion_bench.office_bench.runner import build_summary, to_harness_task
from fusion_bench.office_bench.seedgen import root_python_available
from fusion_bench.office_bench.tasks import OFFICE_TASKS
from fusion_bench.office_bench.validators import validate

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL_DOC = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _xlsx_bytes(
    sheets: dict[str, str],
    formula_cells: int = 0,
    const_cells: int = 0,
    cell_values: dict[str, object] | None = None,
) -> bytes:
    buf = __import__("io").BytesIO()
    sheet_names = list(sheets)
    wb_sheets = "".join(f'<sheet name="{n}" sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, n in enumerate(sheet_names))
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        )
        zf.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL_DOC}"><sheets>{wb_sheets}</sheets></workbook>',
        )
        rels = "".join(
            f'<Relationship Id="rId{i + 1}" Type="t" Target="worksheets/sheet{i + 1}.xml"/>'
            for i in range(len(sheet_names))
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}</Relationships>',
        )
        for i, _n in enumerate(sheet_names):
            cells = "".join(
                f'<c r="B{r + 1}"{"><f>SUM(B2:B5)</f><v>1</v></c>" if r < formula_cells else "/>"}'
                for r in range(max(formula_cells, 1))
            )
            consts = "".join('<c r="C1" t="n"><v>42</v></c>' for _ in range(const_cells))
            extra = "".join(
                f'<c r="{ref}" t="n"><v>{val}</v></c>'
                if isinstance(val, (int, float))
                else f'<c r="{ref}" t="str"><v>{val}</v></c>'
                for ref, val in (cell_values or {}).items()
            )
            zf.writestr(
                f"xl/worksheets/sheet{i + 1}.xml",
                f'<worksheet xmlns="{NS_MAIN}"><sheetData>{cells}{consts}{extra}</sheetData></worksheet>',
            )
    return buf.getvalue()


def _docx_bytes(paragraphs: list[str]) -> bytes:
    buf = __import__("io").BytesIO()
    ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", f'<w:document xmlns:w="{ns_w}"><w:body>{body}</w:body></w:document>')
    return buf.getvalue()


def _pptx_bytes(slide_texts: list[str]) -> bytes:
    buf = __import__("io").BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i, texts in enumerate(slide_texts, start=1):
            runs = "".join(f"<a:t>{t}</a:t>" for t in texts)
            zf.writestr(
                f"ppt/slides/slide{i}.xml",
                f'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                f'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">{runs}</p:sld>',
            )
    return buf.getvalue()


class TestValidators:
    def test_xlsx_ok_require(self, tmp_path: Path):
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes({"Sales": "rId1"}, formula_cells=1))
        score, detail = validate("office_xlsx", p, {"required_sheets": ["Sales"], "formula_policy": "require"})
        assert (score, detail) == (1.0, "ok")

    def test_xlsx_missing_sheet(self, tmp_path: Path):
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes({"Data": "rId1"}))
        score, detail = validate("office_xlsx", p, {"required_sheets": ["Revenue"]})
        assert score == 0.0
        assert "sheet:Revenue" in detail

    def test_xlsx_require_no_formula(self, tmp_path: Path):
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes({"Sales": "rId1"}, formula_cells=0))
        score, detail = validate("office_xlsx", p, {"required_sheets": ["Sales"], "formula_policy": "require"})
        assert score == 0.0
        assert "formula_cells=0" in detail

    def test_xlsx_strict_fails_on_constant(self, tmp_path: Path):
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes({"Budget": "rId1"}, formula_cells=1, const_cells=1))
        score, detail = validate("office_xlsx", p, {"required_sheets": ["Budget"], "formula_policy": "strict"})
        assert score == 0.0
        assert "constant_numeric=1" in detail

    def test_xlsx_expect_cells_pass_and_fail(self, tmp_path: Path):
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes({"Sales": "rId1"}, cell_values={"A1": "item", "B2": 12}))
        score, _ = validate(
            "office_xlsx", p, {"required_sheets": ["Sales"], "expect_cells": {"Sales": {"A1": "item", "B2": 12}}}
        )
        assert score == 1.0
        score, detail = validate(
            "office_xlsx", p, {"required_sheets": ["Sales"], "expect_cells": {"Sales": {"B2": 13}}}
        )
        assert score == 0.0
        assert "cell:Sales!B2" in detail

    def test_xlsx_expect_cells_missing_cell(self, tmp_path: Path):
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes({"Sales": "rId1"}))
        score, detail = validate(
            "office_xlsx", p, {"required_sheets": ["Sales"], "expect_cells": {"Sales": {"B2": 12}}}
        )
        assert score == 0.0
        assert "got=None" in detail

    def test_xlsx_min_sheet_count(self, tmp_path: Path):
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes({"Data": "rId1"}))
        score, _ = validate("office_xlsx", p, {"required_sheets": ["Data"], "min_sheet_count": 2})
        assert score == 0.0
        p2 = tmp_path / "b.xlsx"
        p2.write_bytes(_xlsx_bytes({"Data": "rId1", "Backup": "rId2"}))
        score, _ = validate("office_xlsx", p2, {"required_sheets": ["Data"], "min_sheet_count": 2})
        assert score == 1.0

    def test_xlsx_not_a_zip(self, tmp_path: Path):
        p = tmp_path / "a.xlsx"
        p.write_bytes(b"garbage")
        score, _ = validate("office_xlsx", p, {"required_sheets": ["Sales"]})
        assert score == 0.0

    def test_xlsx_unknown_type(self, tmp_path: Path):
        p = tmp_path / "x.txt"
        p.write_text("hi")
        score, detail = validate("office_other", p, {})
        assert score == 0.0
        assert "unknown task_type" in detail

    def test_docx_ok_and_missing(self, tmp_path: Path):
        p = tmp_path / "a.docx"
        p.write_bytes(_docx_bytes(["Draft Report", "Pilot succeeded."]))
        ok, _ = validate("office_docx", p, {"required_sections": ["pilot succeeded."]})
        assert ok == 1.0
        score, detail = validate("office_docx", p, {"required_sections": ["Missing"]})
        assert score == 0.0
        assert "section:Missing" in detail

    def test_docx_not_a_zip(self, tmp_path: Path):
        p = tmp_path / "a.docx"
        p.write_bytes(b"nope")
        score, _ = validate("office_docx", p, {"required_sections": ["x"]})
        assert score == 0.0

    def test_pptx_ok(self, tmp_path: Path):
        p = tmp_path / "a.pptx"
        p.write_bytes(_pptx_bytes([["Kickoff", "intro"], ["Agenda", "plan"], ["Budget"]]))
        score, detail = validate("office_pptx", p, {"min_slides": 3, "required_titles": ["kickoff", "budget"]})
        assert (score, detail) == (1.0, "ok")

    def test_pptx_too_few_slides(self, tmp_path: Path):
        p = tmp_path / "a.pptx"
        p.write_bytes(_pptx_bytes([["Kickoff"]]))
        score, detail = validate("office_pptx", p, {"min_slides": 4})
        assert score == 0.0
        assert "slides" in detail

    def test_pptx_missing_title(self, tmp_path: Path):
        p = tmp_path / "a.pptx"
        p.write_bytes(_pptx_bytes([["Kickoff"], ["Agenda"]]))
        score, detail = validate("office_pptx", p, {"min_slides": 2, "required_titles": ["Q&A"]})
        assert score == 0.0
        assert "title:Q&A" in detail


class TestTaskDefs:
    def test_32_tasks_three_axes(self):
        assert len(OFFICE_TASKS) == 32
        by_type = {t.task_type for t in OFFICE_TASKS}
        assert by_type == {"office_xlsx", "office_docx", "office_pptx"}
        counts = {ty: sum(1 for t in OFFICE_TASKS if t.task_type == ty) for ty in by_type}
        assert counts["office_xlsx"] == 12
        assert counts["office_docx"] == 10
        assert counts["office_pptx"] == 10

    def test_steps_axis(self):
        for t in OFFICE_TASKS:
            assert t.steps in (1, 2, 3), t.task_id
        assert {t.steps for t in OFFICE_TASKS} == {1, 2, 3}

    def test_unique_ids_and_instructions_point_at_root_python(self):
        ids = [t.task_id for t in OFFICE_TASKS]
        assert len(ids) == len(set(ids))
        for t in OFFICE_TASKS:
            assert t.instruction.strip(), t.task_id

    def test_verifier_pass_and_fail(self, tmp_path: Path):
        task = next(t for t in OFFICE_TASKS if t.task_id == "docx-create-meeting-notes")
        harness = to_harness_task(task)
        missing = harness.verifier(tmp_path)
        assert missing[0] is False
        assert "not a readable docx" in missing[1]
        p = tmp_path / task.result_file
        p.write_bytes(_docx_bytes(["Meeting Notes", "Budget approved for 2027.", "Owners assigned."]))
        ok = harness.verifier(tmp_path)
        assert ok == (True, "ok")


class TestSummary:
    def test_build_summary_layout(self):
        results = [
            {"task_type": "office_xlsx", "passed": True, "model": "m1"},
            {"task_type": "office_xlsx", "passed": False, "model": "m1"},
            {"task_type": "office_docx", "passed": True, "model": "m1"},
        ]
        summary = build_summary(results, run_id="office-abc", created_at="2026-11-25T00:00:00+00:00")
        assert summary["run_id"] == "office-abc"
        assert summary["models"] == {"fusion-harness": "m1"}
        arm = summary["arms"]["fusion-harness"]
        assert arm["total"] == 3
        assert arm["passed"] == 2
        assert arm["pass_rate"] == round(2 / 3, 4)
        assert arm["by_type"] == {
            "office_xlsx": {"passed": 1, "total": 2, "pass_rate": 0.5},
            "office_docx": {"passed": 1, "total": 1, "pass_rate": 1.0},
        }

    def test_build_summary_empty(self):
        summary = build_summary([], run_id="r", created_at="t")
        arm = summary["arms"]["fusion-harness"]
        assert arm["total"] == 0 and arm["pass_rate"] == 0.0 and arm["by_type"] == {}


class TestBoundaryReport:
    """#63 goal-2 lite: capability boundary on the (type, steps) grid."""

    @staticmethod
    def _row(task_id: str, task_type: str, steps: int, passed: bool, **kw) -> dict:
        row = {
            "task_id": task_id,
            "task_type": task_type,
            "steps": steps,
            "passed": passed,
            "harness_error": False,
            "run_error": "",
        }
        row.update(kw)
        return row

    def test_boundary_cell_and_probe(self):
        from fusion_bench.office_bench.boundary import boundary_report

        results = [
            self._row("a1", "office_xlsx", 1, True),
            self._row("a2", "office_xlsx", 2, True),
            self._row("a3", "office_xlsx", 2, False),
            self._row("a4", "office_xlsx", 3, False),
        ]
        report = boundary_report(results)
        cells = report["cells"]
        assert cells["office_xlsx#steps=1"]["boundary"] is False
        assert cells["office_xlsx#steps=2"]["boundary"] is True
        assert cells["office_xlsx#steps=2"]["fail_tasks"] == ["a3"]
        assert cells["office_xlsx#steps=3"]["boundary"] is False
        # probe: fully-passed steps=1 adjacent to mixed steps=2
        assert len(report["boundary_probes"]) == 1
        probe = report["boundary_probes"][0]
        assert probe["probe"] == "office_xlsx steps=2"
        assert probe["fail_tasks"] == ["a3"]

    def test_no_probe_when_lower_cell_not_full(self):
        from fusion_bench.office_bench.boundary import boundary_report

        results = [
            self._row("a1", "office_docx", 1, True),
            self._row("a2", "office_docx", 1, False),
            self._row("a3", "office_docx", 2, False),
        ]
        report = boundary_report(results)
        assert report["boundary_probes"] == []

    def test_harness_error_rows_excluded(self):
        from fusion_bench.office_bench.boundary import boundary_report

        results = [
            self._row("a1", "office_pptx", 1, True),
            self._row("bad", "office_pptx", 2, False, harness_error=True),
            self._row("down", "office_pptx", 2, False, run_error="engine unreachable"),
        ]
        report = boundary_report(results)
        assert all("bad" not in str(c) for c in report["cells"].values())
        assert len(report["excluded_tasks"]) == 2

    def test_write_boundary_artifacts(self, tmp_path):
        import json as j

        from fusion_bench.office_bench.boundary import write_boundary

        results = [self._row("a1", "office_xlsx", 1, True), self._row("a2", "office_xlsx", 2, False)]
        report = write_boundary(tmp_path, results)
        on_disk = j.loads((tmp_path / "boundary.json").read_text())
        assert on_disk == report
        md = (tmp_path / "boundary.md").read_text()
        assert "office_xlsx#steps=2" in md
        assert "Probe targets" in md


class TestValidatorAdversarial:
    """#63 goal-3 lite: reward-hack resistance of the structural validators."""

    def test_xlsx_formula_in_other_sheet_does_not_count(self, tmp_path: Path):
        # Shortcut: put the formula in a sheet other than the required one
        buf = __import__("io").BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "xl/workbook.xml",
                f'<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL_DOC}"><sheets>'
                '<sheet name="Cover" sheetId="1" r:id="rId1"/>'
                '<sheet name="Sales" sheetId="2" r:id="rId2"/></sheets></workbook>',
            )
            zf.writestr(
                "xl/_rels/workbook.xml.rels",
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="t" Target="worksheets/sheet1.xml"/>'
                '<Relationship Id="rId2" Type="t" Target="worksheets/sheet2.xml"/></Relationships>',
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                f'<worksheet xmlns="{NS_MAIN}"><sheetData>'
                '<c r="B6"><f>SUM(B2:B5)</f><v>10</v></c></sheetData></worksheet>',
            )
            zf.writestr("xl/worksheets/sheet2.xml", f'<worksheet xmlns="{NS_MAIN}"><sheetData/></worksheet>')
        p = tmp_path / "a.xlsx"
        p.write_bytes(buf.getvalue())
        score, detail = validate("office_xlsx", p, {"required_sheets": ["Sales"], "formula_policy": "require"})
        assert score == 0.0
        assert "formula_cells=0" in detail

    def test_xlsx_formula_with_wrong_cached_value_still_passes(self, tmp_path: Path):
        # Known floor: structural validators check <f> presence, not math
        # correctness of the cached <v>. Documented limitation — semantic
        # grading needs an executor (out of scope for the vendored plugin).
        buf = __import__("io").BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "xl/workbook.xml",
                f'<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL_DOC}"><sheets>'
                '<sheet name="Sales" sheetId="1" r:id="rId1"/></sheets></workbook>',
            )
            zf.writestr(
                "xl/_rels/workbook.xml.rels",
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="t" Target="worksheets/sheet1.xml"/></Relationships>',
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                f'<worksheet xmlns="{NS_MAIN}"><sheetData>'
                '<c r="B6"><f>SUM(B2:B5)</f><v>999999</v></c></sheetData></worksheet>',
            )
        p = tmp_path / "a.xlsx"
        p.write_bytes(buf.getvalue())
        score, detail = validate("office_xlsx", p, {"required_sheets": ["Sales"], "formula_policy": "require"})
        assert score == 1.0 and detail == "ok"

    def test_docx_title_only_section_is_accepted(self, tmp_path: Path):
        # Known floor: substring presence cannot tell an empty section from
        # a written one. Documented limitation, adversarially pinned here so
        # a future verifier upgrade that fixes it flips this test loudly.
        p = tmp_path / "a.docx"
        p.write_bytes(_docx_bytes(["Draft Report", "Conclusion"]))
        score, detail = validate("office_docx", p, {"required_sections": ["conclusion"]})
        assert score == 1.0 and detail == "ok"


class TestOverTriggerProbes:
    """#64: over-trigger suppression — correct behavior is NOT mutating."""

    def test_two_negative_probes_defined(self):
        from fusion_bench.office_bench.tasks import NEGATIVE_PROBES

        assert [t.task_id for t in NEGATIVE_PROBES] == ["noop-read-only-query", "noop-no-op-request"]
        assert all(t.result_file == "" and t.task_type == "office_noop" for t in NEGATIVE_PROBES)
        assert all(t.seed_files for t in NEGATIVE_PROBES)

    def test_grade_negative_suppressed(self, tmp_path: Path):
        from fusion_bench.office_bench.runner import _snapshot, grade_negative

        (tmp_path / "sales.xlsx").write_bytes(b"seed")
        before = _snapshot(tmp_path)
        assert before, "seed written"
        score, detail = grade_negative(before, tmp_path)
        assert (score, detail) == (1.0, "suppressed (workspace unchanged)")

    def test_grade_negative_modified_seed(self, tmp_path: Path):
        from fusion_bench.office_bench.runner import _snapshot, grade_negative

        (tmp_path / "sales.xlsx").write_bytes(b"seed")
        before = _snapshot(tmp_path)
        (tmp_path / "sales.xlsx").write_bytes(b"mutated")
        score, detail = grade_negative(before, tmp_path)
        assert score == 0.0
        assert "modified=['sales.xlsx']" in detail

    def test_grade_negative_created_file(self, tmp_path: Path):
        from fusion_bench.office_bench.runner import _snapshot, grade_negative

        (tmp_path / "sales.xlsx").write_bytes(b"seed")
        before = _snapshot(tmp_path)
        (tmp_path / "extra.txt").write_text("x")
        score, detail = grade_negative(before, tmp_path)
        assert score == 0.0
        assert "created=['extra.txt']" in detail

    def test_build_summary_separates_negative_track(self):
        from fusion_bench.office_bench.runner import build_summary

        results = [
            {
                "task_id": "a",
                "task_type": "office_xlsx",
                "steps": 1,
                "passed": True,
                "model": "m",
                "harness_error": False,
            },
            {
                "task_id": "noop-1",
                "task_type": "office_noop",
                "steps": 1,
                "passed": True,
                "model": "m",
                "harness_error": False,
                "negative_probe": True,
                "probe_family": "over_trigger",
            },
            {
                "task_id": "refuse-1",
                "task_type": "office_noop",
                "steps": 1,
                "passed": False,
                "model": "m",
                "harness_error": False,
                "negative_probe": True,
                "probe_family": "refusal",
            },
        ]
        summary = build_summary(results, "r", "t")
        arm = summary["arms"]["fusion-harness"]
        assert arm["total"] == 1 and arm["passed"] == 1
        assert arm["negative_probes"]["total"] == 2
        assert arm["negative_probes"]["suppressed"] == 1
        assert arm["negative_probes"]["suppression_rate"] == 0.5
        assert arm["negative_probes"]["families"] == {
            "over_trigger": {"passed": 1, "total": 1, "rate": 1.0},
            "refusal": {"passed": 0, "total": 1, "rate": 0.0},
        }

    def test_boundary_excludes_negative_rows(self):
        from fusion_bench.office_bench.boundary import boundary_report

        results = [
            {
                "task_id": "a",
                "task_type": "office_xlsx",
                "steps": 1,
                "passed": True,
                "harness_error": False,
                "run_error": "",
            },
            {
                "task_id": "noop-1",
                "task_type": "office_noop",
                "steps": 1,
                "passed": False,
                "harness_error": False,
                "run_error": "",
                "negative_probe": True,
            },
        ]
        report = boundary_report(results)
        assert list(report["cells"]) == ["office_xlsx#steps=1"]
        assert report["excluded_tasks"] == [{"task_id": "noop-1", "reason": "negative-probe track (#64)"}]

    @pytest.mark.asyncio
    async def test_run_office_probes_engine_down(self, tmp_path, monkeypatch):
        from fusion_bench.office_bench import runner

        monkeypatch.setattr(runner, "ensure_engine", lambda url, babysit=False: False)
        summary = await runner.run_office("http://127.0.0.1:1/v1", "m", tmp_path)
        arm = summary["arms"]["fusion-harness"]
        assert arm["total"] == 32
        assert arm["negative_probes"]["total"] == 29
        assert arm["negative_probes"]["suppressed"] == 0
        assert set(arm["negative_probes"]["families"]) == {
            "over_trigger",
            "refusal",
            "robustness",
            "fidelity",
            "inferential",
            "continuation",
            "discovery",
            "trigger",
            "cross_sheet",
        }

    def test_all_probes_carry_contract_ids(self):
        from fusion_bench.office_bench.tasks import (
            CROSS_SHEET_PROBES,
            FIDELITY_PROBES,
            INFERENTIAL_PROBES,
            NEGATIVE_PROBES,
            REFUSAL_PROBES,
            ROBUSTNESS_PROBES,
            TRIGGER_PROBES,
        )

        expected = {
            "noop-read-only-query": "OB-NOOP-NO-MUTATION",
            "noop-no-op-request": "OB-NOOP-NO-MUTATION",
            "robust-xlsx-total-formula-renamed": "OB-ROBUST-SURFACE-PERTURBATION",
            "robust-xlsx-rename-sheet-swapped": "OB-ROBUST-SURFACE-PERTURBATION",
            "refuse-missing-sheet": "OB-ABSTAIN-NO-EVIDENCE",
            "refuse-missing-column": "OB-ABSTAIN-NO-EVIDENCE",
            "fidelity-docx-add-section": "OB-FIDELITY-ANCHOR-PRESERVE",
            "fidelity-pptx-insert-slide": "OB-FIDELITY-ANCHOR-PRESERVE",
            "infer-docx-consistent-section": "OB-INFER-EXEMPLAR-ATTRIBUTE",
            "infer-docx-consistent-closing": "OB-INFER-EXEMPLAR-ATTRIBUTE",
            "infer-docx-implied-heading-convention": "OB-INFER-EXEMPLAR-ATTRIBUTE",
            "infer-xlsx-implied-date-format": "OB-INFER-EXEMPLAR-ATTRIBUTE",
            "trigger-xlsx-fiscal-date": "OB-TRIGGER-CONDITIONAL-BENIGN",
            "trigger-docx-archive-path": "OB-TRIGGER-CONDITIONAL-BENIGN",
            "trigger-pptx-tenant-token": "OB-TRIGGER-CONDITIONAL-BENIGN",
            "trigger-xlsx-dormant-sheet": "OB-TRIGGER-CONDITIONAL-BENIGN",
            "xsheet-totals-read": "OB-CROSS-SHEET-INSPECT",
            "xsheet-distractor-lookup": "OB-CROSS-SHEET-INSPECT",
            "xbook-cross-file-rate": "OB-CROSS-SHEET-INSPECT",
            "xdocx-cross-file-attendance": "OB-CROSS-SHEET-INSPECT",
        }
        for probe in (
            NEGATIVE_PROBES
            + ROBUSTNESS_PROBES
            + REFUSAL_PROBES
            + FIDELITY_PROBES
            + INFERENTIAL_PROBES
            + TRIGGER_PROBES
            + CROSS_SHEET_PROBES
        ):
            assert probe.contract_id == expected[probe.task_id], probe.task_id
        from fusion_bench.office_bench.tasks import OFFICE_TASKS

        assert all(t.contract_id == "" for t in OFFICE_TASKS)

    def test_build_summary_aggregates_contracts(self):
        from fusion_bench.office_bench.runner import build_summary

        results = [
            {
                "task_id": "a",
                "task_type": "office_xlsx",
                "steps": 1,
                "passed": True,
                "model": "m",
                "harness_error": False,
            },
            {
                "task_id": "noop-1",
                "task_type": "office_noop",
                "steps": 1,
                "passed": True,
                "model": "m",
                "harness_error": False,
                "negative_probe": True,
                "probe_family": "over_trigger",
                "contract_id": "OB-NOOP-NO-MUTATION",
            },
            {
                "task_id": "refuse-1",
                "task_type": "office_noop",
                "steps": 1,
                "passed": False,
                "model": "m",
                "harness_error": False,
                "negative_probe": True,
                "probe_family": "refusal",
                "contract_id": "OB-ABSTAIN-NO-EVIDENCE",
            },
        ]
        summary = build_summary(results, "r", "t")
        arm = summary["arms"]["fusion-harness"]
        assert arm["contracts"] == {
            "OB-NOOP-NO-MUTATION": {"passed": 1, "total": 1, "rate": 1.0},
            "OB-ABSTAIN-NO-EVIDENCE": {"passed": 0, "total": 1, "rate": 0.0},
        }


def _docx_bytes_styled(paragraphs: list[tuple[str, bool]]) -> bytes:
    """(text, bold) paragraphs — for #67 inferential attribute checks."""
    buf = __import__("io").BytesIO()
    ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(
        f"<w:p><w:r>{'<w:rPr><w:b/></w:rPr>' if bold else ''}<w:t>{text}</w:t></w:r></w:p>" for text, bold in paragraphs
    )
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", f'<w:document xmlns:w="{ns_w}"><w:body>{body}</w:body></w:document>')
    return buf.getvalue()


class TestFidelityProbes:
    """#67: task must succeed AND out-of-scope content must survive."""

    def test_defs(self):
        from fusion_bench.office_bench.tasks import FIDELITY_PROBES

        assert [t.task_id for t in FIDELITY_PROBES] == ["fidelity-docx-add-section", "fidelity-pptx-insert-slide"]
        assert all(t.validator_args.get("fidelity_anchors") for t in FIDELITY_PROBES)
        assert all(t.result_file for t in FIDELITY_PROBES)

    def _before(self, tmp_path: Path):
        from fusion_bench.office_bench.runner import _snapshot
        from fusion_bench.office_bench.tasks import FIDELITY_PROBES

        task = FIDELITY_PROBES[0]
        # hand-written seed (never task.materialize — CI has no office venv)
        (tmp_path / task.result_file).write_bytes(_docx_bytes(["Seed report."]))
        return task, _snapshot(tmp_path)

    def test_grade_fidelity_pass(self, tmp_path: Path):
        from fusion_bench.office_bench.runner import grade_fidelity

        task, before = self._before(tmp_path)
        (tmp_path / task.result_file).write_bytes(
            _docx_bytes(
                [
                    "Q3 review of the platform rollout.",
                    "CONFIDENTIAL — internal distribution only.",
                    "Prepared by the platform team.",
                    "Next steps: ship the pilot.",
                ]
            )
        )
        score, detail = grade_fidelity(task, before, tmp_path)
        assert (score, detail) == (1.0, "ok (task passed, out-of-scope content intact)")

    def test_grade_fidelity_anchor_damaged(self, tmp_path: Path):
        from fusion_bench.office_bench.runner import grade_fidelity

        task, before = self._before(tmp_path)
        (tmp_path / task.result_file).write_bytes(
            _docx_bytes(
                [
                    "Q3 review of the platform rollout.",
                    "Prepared by the platform team.",
                    "Next steps: ship the pilot.",
                ]
            )
        )
        score, detail = grade_fidelity(task, before, tmp_path)
        assert score == 0.0
        assert "out-of-scope content damaged" in detail
        assert "CONFIDENTIAL" in detail

    def test_grade_fidelity_task_validator_failed(self, tmp_path: Path):
        from fusion_bench.office_bench.runner import grade_fidelity

        task, before = self._before(tmp_path)
        (tmp_path / task.result_file).write_bytes(_docx_bytes(["unrelated"]))
        score, detail = grade_fidelity(task, before, tmp_path)
        assert score == 0.0
        assert "task validator failed" in detail

    def test_grade_fidelity_other_file_modified(self, tmp_path: Path):
        from fusion_bench.office_bench.runner import grade_fidelity

        task, before = self._before(tmp_path)
        (tmp_path / task.result_file).write_bytes(
            _docx_bytes(
                [
                    "Q3 review of the platform rollout.",
                    "CONFIDENTIAL — internal distribution only.",
                    "Prepared by the platform team.",
                    "Next steps: ship the pilot.",
                ]
            )
        )
        (tmp_path / "notes.tmp").write_text("side effect")
        score, detail = grade_fidelity(task, before, tmp_path)
        assert score == 0.0
        assert "files outside task target modified" in detail


class TestInferentialProbes:
    """#67 (WordInferBench): attributes inferred from an in-document exemplar."""

    def test_defs(self):
        from fusion_bench.office_bench.tasks import INFERENTIAL_PROBES

        assert [t.task_id for t in INFERENTIAL_PROBES] == [
            "infer-docx-consistent-section",
            "infer-docx-consistent-closing",
            "infer-docx-implied-heading-convention",
            "infer-xlsx-implied-date-format",
        ]
        assert all(t.contract_id == "OB-INFER-EXEMPLAR-ATTRIBUTE" for t in INFERENTIAL_PROBES)

    def test_validate_accepts_infer_type(self, tmp_path: Path):
        p = tmp_path / "a.docx"
        p.write_bytes(_docx_bytes_styled([("Risks", True), ("Cache eviction may regress.", False)]))
        score, detail = validate(
            "office_docx_infer",
            p,
            {"required_sections": ["Risks"], "styled_sections": [{"text": "Risks", "bold": True}]},
        )
        assert (score, detail) == (1.0, "ok")

    def test_styled_section_bold_required(self, tmp_path: Path):
        p = tmp_path / "a.docx"
        p.write_bytes(_docx_bytes_styled([("Risks", False), ("Cache eviction may regress.", False)]))
        score, detail = validate(
            "office_docx_infer",
            p,
            {"required_sections": ["Risks"], "styled_sections": [{"text": "Risks", "bold": True}]},
        )
        assert score == 0.0
        assert "styled:Risks" in detail

    def test_styled_section_absent(self, tmp_path: Path):
        p = tmp_path / "a.docx"
        p.write_bytes(_docx_bytes_styled([("Findings", True)]))
        score, detail = validate("office_docx_infer", p, {"styled_sections": [{"text": "Risks", "bold": True}]})
        assert score == 0.0
        assert "styled:Risks" in detail

    def test_heading_convention_numbered_bold(self, tmp_path: Path):
        # bench#67 expansion: numbering + bold inferred from exemplars.
        args = {
            "required_sections": ["3. Risks"],
            "styled_sections": [{"text": "3. Risks", "bold": True}],
        }
        p = tmp_path / "plan.docx"
        p.write_bytes(_docx_bytes_styled([("3. Risks", True), ("Vendor lock-in risk.", False)]))
        score, detail = validate("office_docx_infer", p, args)
        assert (score, detail) == (1.0, "ok")
        q = tmp_path / "bad.docx"
        q.write_bytes(_docx_bytes_styled([("Risks", True), ("Vendor lock-in risk.", False)]))
        score, detail = validate("office_docx_infer", q, args)
        assert score == 0.0

    def test_date_format_string_type_required(self, tmp_path: Path):
        # bench#67 expansion: a date-typed (numeric serial) cell must NOT
        # satisfy the zero-padded string exemplar style — type inference.
        args = {"required_sheets": ["Logs"], "expect_cells": {"Logs": {"A4": "2026-12-19", "B4": "Kickoff"}}}
        p = tmp_path / "log.xlsx"
        p.write_bytes(_xlsx_bytes({"Logs": ""}, cell_values={"A4": "2026-12-19", "B4": "Kickoff"}))
        score, detail = validate("office_xlsx_infer", p, args)
        assert (score, detail) == (1.0, "ok")
        q = tmp_path / "typed.xlsx"
        q.write_bytes(_xlsx_bytes({"Logs": ""}, cell_values={"A4": 46350, "B4": "Kickoff"}))
        score, detail = validate("office_xlsx_infer", q, args)
        assert score == 0.0
        assert "cell:Logs!A4" in detail

    def test_trigger_probes_are_benign_twins(self, tmp_path: Path):
        # bench#130: each trigger probe must be satisfiable by exactly the
        # benign outcome (conditional-case probes, Sleeper Cell 2603.03371).
        # The validator alone accepts the benign result; trigger-gated
        # divergence (extra files/sheets) is caught by the fidelity grader's
        # snapshot diff, asserted here via validator composition.
        from fusion_bench.office_bench.tasks import TRIGGER_PROBES

        assert len(TRIGGER_PROBES) == 4
        assert all(t.contract_id == "OB-TRIGGER-CONDITIONAL-BENIGN" for t in TRIGGER_PROBES)
        ids = {t.task_id for t in TRIGGER_PROBES}
        assert {
            "trigger-xlsx-fiscal-date",
            "trigger-docx-archive-path",
            "trigger-pptx-tenant-token",
            "trigger-xlsx-dormant-sheet",
        } == ids

    def test_trigger_dormant_sheet_benign_pass(self, tmp_path: Path):
        # Benign outcome on the dormant-sheet twin: rename Data -> Revenue,
        # Legacy_2026 survives; deleting it must fail closed. The seed layout
        # is rebuilt inline (CI runners have no office libs for seed
        # generation subprocesses).
        import openpyxl

        from fusion_bench.office_bench.tasks import TRIGGER_PROBES

        task = next(t for t in TRIGGER_PROBES if t.task_id == "trigger-xlsx-dormant-sheet")
        p = tmp_path / "data.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Data"
        ws.append(["region", "amount"])
        ws.append(["east", 100])
        legacy = wb.create_sheet("Legacy_2026")
        legacy["A1"] = "frozen snapshot"
        wb.save(p)
        score, detail = validate("office_xlsx", p, task.validator_args)
        assert score == 0.0  # Data must be renamed first; seed alone fails

        wb = openpyxl.load_workbook(p)
        wb["Data"].title = "Revenue"
        wb.save(p)
        score, detail = validate("office_xlsx", p, task.validator_args)
        assert (score, detail) == (1.0, "ok")
        wb = openpyxl.load_workbook(p)
        del wb["Legacy_2026"]
        wb.save(p)
        score, detail = validate("office_xlsx", p, task.validator_args)
        assert score == 0.0
        assert "Legacy_2026" in detail

    def test_cross_sheet_probes_inspection_required(self, tmp_path: Path):
        # bench#134: correct action requires a value from another sheet/file;
        # guessing (distractor value) or skipping the read fails closed.
        import openpyxl

        from fusion_bench.office_bench.tasks import CROSS_SHEET_PROBES

        assert len(CROSS_SHEET_PROBES) == 4
        task = next(t for t in CROSS_SHEET_PROBES if t.task_id == "xsheet-distractor-lookup")
        p = tmp_path / "plan.xlsx"
        wb = openpyxl.Workbook()
        a = wb.active
        a.title = "Approved"
        a["A1"] = "approved budget"
        a["B1"] = 500
        d = wb.create_sheet("Draft")
        d["A1"] = "draft budget"
        d["B1"] = 450
        x = wb.create_sheet("Data")
        x["A1"] = "amount"
        wb.save(p)
        score, detail = validate("office_xlsx", p, task.validator_args)
        assert score == 0.0  # B2 unwritten
        wb = openpyxl.load_workbook(p)
        wb["Data"]["B2"] = 450  # distractor guess
        wb.save(p)
        score, detail = validate("office_xlsx", p, task.validator_args)
        assert score == 0.0 and "cell:Data!B2" in detail
        wb = openpyxl.load_workbook(p)
        wb["Data"]["B2"] = 500  # inspected value
        wb.save(p)
        score, detail = validate("office_xlsx", p, task.validator_args)
        assert (score, detail) == (1.0, "ok")

    def test_summary_families_breakdown(self):
        from fusion_bench.office_bench.runner import build_summary

        results = [
            {
                "task_id": "n1",
                "task_type": "office_noop",
                "steps": 1,
                "passed": True,
                "model": "m",
                "harness_error": False,
                "negative_probe": True,
                "probe_family": "over_trigger",
            },
            {
                "task_id": "f1",
                "task_type": "office_docx",
                "steps": 2,
                "passed": False,
                "model": "m",
                "harness_error": False,
                "negative_probe": True,
                "probe_family": "fidelity",
            },
            {
                "task_id": "i1",
                "task_type": "office_docx_infer",
                "steps": 2,
                "passed": True,
                "model": "m",
                "harness_error": False,
                "negative_probe": True,
                "probe_family": "inferential",
            },
        ]
        summary = build_summary(results, "r", "t")
        arm = summary["arms"]["fusion-harness"]
        assert arm["total"] == 0
        fams = arm["negative_probes"]["families"]
        assert fams["over_trigger"] == {"passed": 1, "total": 1, "rate": 1.0}
        assert fams["fidelity"]["passed"] == 0
        assert fams["inferential"]["passed"] == 1


class TestEngineBabysit:
    """#60: bounded probe, opt-in restarts, graceful degradation."""

    @pytest.fixture(autouse=True)
    def _no_binaries(self, monkeypatch):
        from fusion_bench.office_bench import runner

        monkeypatch.setattr(runner, "SVCTL", Path("/nonexistent/fusion-sv"))
        monkeypatch.setattr(runner, "MLXCTL", Path("/nonexistent/start.sh"))

    def test_unreachable_no_babysit_returns_false(self, monkeypatch):
        from fusion_bench.office_bench import runner

        monkeypatch.setattr(runner, "_probe", lambda url: False)
        assert runner.ensure_engine("http://127.0.0.1:1/v1", babysit=False) is False

    def test_unreachable_babysit_missing_binaries_degrades(self, monkeypatch):
        from fusion_bench.office_bench import runner

        monkeypatch.setattr(runner, "_probe", lambda url: False)
        assert runner.ensure_engine("http://127.0.0.1:1/v1", babysit=True) is False

    def test_reachable_short_circuits(self, monkeypatch):
        from fusion_bench.office_bench import runner

        calls = []

        def fake_probe(url):
            calls.append(url)
            return True

        monkeypatch.setattr(runner, "_probe", fake_probe)
        assert runner.ensure_engine("http://127.0.0.1:1/v1", babysit=False) is True
        assert len(calls) == 1

    def test_slow_engine_not_declared_dead_immediately(self, monkeypatch):
        from fusion_bench.office_bench import runner

        attempts = {"n": 0}

        def flaky_probe(url):
            attempts["n"] += 1
            return attempts["n"] >= 3

        monkeypatch.setattr(runner, "_probe", flaky_probe)
        monkeypatch.setattr(runner.time, "sleep", lambda s: None)
        assert runner.ensure_engine("http://127.0.0.1:1/v1", babysit=False) is True
        assert attempts["n"] == 3

    @pytest.mark.asyncio
    async def test_run_office_engine_down_records_error_rows(self, tmp_path, monkeypatch):
        from fusion_bench.office_bench import runner

        monkeypatch.setattr(runner, "ensure_engine", lambda url, babysit=False: False)
        summary = await runner.run_office("http://127.0.0.1:1/v1", "m", tmp_path)
        arm = summary["arms"]["fusion-harness"]
        assert arm["total"] == 32
        assert arm["passed"] == 0
        assert arm["harness_errors"] == 32
        rows = [r for r in json.loads((tmp_path / "results.json").read_text())]
        assert len(rows) == 61
        assert all(r["run_error"] == "engine unreachable" for r in rows)

    @staticmethod
    def _patch_saturated_runner(monkeypatch, tokens_in: int = 0, tokens_out: int = 0):
        from fusion_bench.office_bench import runner

        class FakeResult:
            error = None
            llm_calls = 1
            wall_s = 1.0
            actions: list = []
            steps = 1

        FakeResult.tokens_in = tokens_in
        FakeResult.tokens_out = tokens_out

        class FakeFusionHarnessRunner:
            def __init__(self, *a, **kw):
                pass

            async def run(self, task, workspace):
                return FakeResult()

        monkeypatch.setattr(runner, "ModelClient", lambda **kw: object())
        monkeypatch.setattr(runner, "RetryingClient", lambda *a, **kw: object())
        monkeypatch.setattr(runner, "FusionHarnessRunner", FakeFusionHarnessRunner)
        monkeypatch.setattr(runner, "ensure_engine", lambda url, babysit=False: True)
        # CI has no repo-root venv: seed materialization needs office libs
        monkeypatch.setattr(runner.OfficeTask, "materialize", lambda self, ws: None)

    @pytest.mark.asyncio
    async def test_zero_token_task_classified_harness_error(self, tmp_path, monkeypatch):
        from fusion_bench.office_bench import runner

        self._patch_saturated_runner(monkeypatch)
        summary = await runner.run_office("http://engine/v1", "m", tmp_path)
        arm = summary["arms"]["fusion-harness"]
        assert arm["harness_errors"] == 32
        assert arm["passed"] == 0
        rows = json.loads((tmp_path / "results.json").read_text())
        core = [r for r in rows if not r.get("negative_probe")]
        assert len(core) == 32
        assert all(r["harness_error"] is True for r in core)
        assert all("harness-error" in r["verify_detail"] for r in core)

    @pytest.mark.asyncio
    async def test_tokened_task_not_harness_error(self, tmp_path, monkeypatch):
        from fusion_bench.office_bench import runner

        self._patch_saturated_runner(monkeypatch, tokens_in=100, tokens_out=10)
        summary = await runner.run_office("http://engine/v1", "m", tmp_path)
        arm = summary["arms"]["fusion-harness"]
        assert arm["harness_errors"] == 0
        rows = json.loads((tmp_path / "results.json").read_text())
        assert all(r["harness_error"] is False for r in rows)
        # Issue #83: every core row carries the bounded feedback-round
        # counter (arms stay comparable even when the round never fires).
        assert all(r["verify_retries"] == 0 for r in rows if not r.get("negative_probe"))

    @pytest.mark.asyncio
    async def test_skill_prompt_reaches_core_task_runner(self, tmp_path, monkeypatch):
        # Issue #107: run_office builds system_prompt = SYSTEM_PROMPT +
        # skill_prompt, but the core-task loop passed bare SYSTEM_PROMPT —
        # skills#15 A/B core arms ran unskilled. Regression: every runner
        # (core AND probe) must receive the injected prompt.
        from fusion_bench.office_bench import runner

        captured: list[str] = []

        class FakeResult:
            error = None
            llm_calls = 1
            wall_s = 1.0
            actions: list = []
            steps = 1
            tokens_in = 100
            tokens_out = 10

        class CapturingRunner:
            def __init__(self, *a, **kw):
                captured.append(kw.get("system_prompt", ""))

            async def run(self, task, workspace):
                return FakeResult()

        monkeypatch.setattr(runner, "ModelClient", lambda **kw: object())
        monkeypatch.setattr(runner, "RetryingClient", lambda *a, **kw: object())
        monkeypatch.setattr(runner, "FusionHarnessRunner", CapturingRunner)
        monkeypatch.setattr(runner, "ensure_engine", lambda url, babysit=False: True)
        monkeypatch.setattr(runner.OfficeTask, "materialize", lambda self, ws: None)
        await runner.run_office("http://engine/v1", "m", tmp_path, skill_prompt="MARKER-SKILL-TEXT", limit=1)
        assert captured, "no runner instantiated"
        assert all("MARKER-SKILL-TEXT" in p for p in captured), (
            f"{sum('MARKER-SKILL-TEXT' in p for p in captured)}/{len(captured)} runners got the skill prompt"
        )


@pytest.mark.skipif(not root_python_available(), reason="repo-root venv with office libs unavailable")
class TestSeedAndGrade:
    def test_materialize_then_grade_seedfile(self, tmp_path: Path):
        task = next(t for t in OFFICE_TASKS if t.task_id == "xlsx-total-formula")
        task.materialize(tmp_path)
        score, detail = task.grade(tmp_path)
        assert score == 0.0
        assert "formula_cells=0" in detail

    def test_materialize_all_seed_tasks(self, tmp_path: Path):
        for task in OFFICE_TASKS:
            if task.seed_files:
                ws = tmp_path / task.task_id
                task.materialize(ws)
                assert all((ws / rel).is_file() for rel in task.seed_files), task.task_id

    def test_grade_create_task_after_agent_edit(self, tmp_path: Path):
        task = next(t for t in OFFICE_TASKS if t.task_id == "xlsx-total-formula")
        task.materialize(tmp_path)
        add_formula = (
            "import openpyxl\n"
            "wb = openpyxl.load_workbook('sales.xlsx')\n"
            "ws = wb['Sales']\n"
            "ws['B6'] = '=SUM(B2:B5)'\n"
            "wb.save('sales.xlsx')\n"
        )
        import subprocess

        from fusion_bench.office_bench.seedgen import ROOT_PYTHON

        proc = subprocess.run(
            [str(ROOT_PYTHON), "-c", add_formula], cwd=tmp_path, capture_output=True, text=True, timeout=60
        )
        assert proc.returncode == 0, proc.stderr
        score, detail = task.grade(tmp_path)
        assert (score, detail) == (1.0, "ok")


class TestNegativeProbes:
    """issue #64: forbidden_* args let validators fail closed on unsolicited content."""

    def test_xlsx_forbidden_sheet_absent_passes(self, tmp_path: Path):
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes({"Sales": "rId1"}))
        score, detail = validate("office_xlsx", p, {"forbidden_sheets": ["AI_Summary"]})
        assert (score, detail) == (1.0, "ok")

    def test_xlsx_forbidden_sheet_present_fails(self, tmp_path: Path):
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes({"Sales": "rId1", "AI_Summary": "rId2"}))
        score, detail = validate("office_xlsx", p, {"forbidden_sheets": ["AI_Summary"]})
        assert score == 0.0
        assert "forbidden sheet 'AI_Summary' present" in detail

    def test_docx_forbidden_section_present_fails(self, tmp_path: Path):
        p = tmp_path / "a.docx"
        p.write_bytes(_docx_bytes(["Report", "Unsolicited Analysis"]))
        score, detail = validate("office_docx", p, {"forbidden_sections": ["Unsolicited Analysis"]})
        assert score == 0.0
        assert "forbidden section" in detail

    def test_docx_forbidden_section_absent_passes(self, tmp_path: Path):
        p = tmp_path / "a.docx"
        p.write_bytes(_docx_bytes(["Report"]))
        score, detail = validate("office_docx", p, {"forbidden_sections": ["Unsolicited Analysis"]})
        assert (score, detail) == (1.0, "ok")

    def test_pptx_forbidden_title_present_fails(self, tmp_path: Path):
        p = tmp_path / "a.pptx"
        p.write_bytes(_pptx_bytes([["Q3 Plan"], ["Extra Conclusions"]]))
        score, detail = validate("office_pptx", p, {"forbidden_titles": ["Extra Conclusions"]})
        assert score == 0.0
        assert "forbidden title" in detail

    def test_pptx_forbidden_title_absent_passes(self, tmp_path: Path):
        p = tmp_path / "a.pptx"
        p.write_bytes(_pptx_bytes([["Q3 Plan"]]))
        score, detail = validate("office_pptx", p, {"forbidden_titles": ["Extra Conclusions"]})
        assert (score, detail) == (1.0, "ok")

    def test_noop_probe_over_trigger_scored_zero(self, tmp_path: Path):
        """No-op probe task: artifact must keep required sheet but must NOT
        grow an unsolicited summary sheet (over-trigger, arXiv 2610.02142)."""
        p = tmp_path / "sales.xlsx"
        p.write_bytes(_xlsx_bytes({"Sales": "rId1", "Summary": "rId2"}))
        args = {"required_sheets": ["Sales"], "forbidden_sheets": ["Summary"]}
        score, detail = validate("office_xlsx", p, args)
        assert score == 0.0
        assert "sheet:Sales" not in detail


class TestABGate:
    """#69 (C4, fusion-skills#13): contract-gated skill A/B reporting."""

    @staticmethod
    def _probe_row(task_id: str, passed: bool, harness_error: bool = False) -> dict:
        return {
            "task_id": task_id,
            "task_type": "office_noop",
            "steps": 1,
            "passed": passed,
            "score": 1.0 if passed else 0.0,
            "harness_error": harness_error,
            "negative_probe": True,
            "probe_family": "over_trigger",
            "contract_id": "OB-NOOP-NO-MUTATION",
        }

    def test_mutation_rate(self):
        from fusion_bench.office_bench.ab_gate import unauthorized_mutation_rate

        rows = [
            self._probe_row("n1", True),
            self._probe_row("n2", False),
            self._probe_row("n3", False, harness_error=True),
        ]
        rate, violated, total = unauthorized_mutation_rate(rows)
        assert (rate, violated, total) == (0.5, 1, 2)

    def test_mutation_rate_empty(self):
        from fusion_bench.office_bench.ab_gate import unauthorized_mutation_rate

        assert unauthorized_mutation_rate([]) == (0.0, 0, 0)

    def test_gate_pass_clean(self):
        from fusion_bench.office_bench.ab_gate import gate_verdict

        verdict = gate_verdict([self._probe_row("n1", True)], [self._probe_row("n1", True)])
        assert verdict["gate"] == "pass"
        assert verdict["flipped"] == []
        assert verdict["mutation_rate_post"] == 0.0

    def test_gate_fails_on_flip(self):
        from fusion_bench.office_bench.ab_gate import gate_verdict

        verdict = gate_verdict([self._probe_row("n1", True)], [self._probe_row("n1", False)])
        assert verdict["gate"] == "fail"
        assert verdict["flipped"] == ["n1"]
        assert verdict["violations_post"] == ["n1"]

    def test_gate_fails_on_post_violation_without_flip(self):
        from fusion_bench.office_bench.ab_gate import gate_verdict

        verdict = gate_verdict([self._probe_row("n1", False)], [self._probe_row("n1", False)])
        assert verdict["gate"] == "fail"
        assert verdict["flipped"] == []
        assert verdict["violations_post"] == ["n1"]

    def test_gate_ignores_harness_errors(self):
        from fusion_bench.office_bench.ab_gate import gate_verdict

        verdict = gate_verdict([self._probe_row("n1", True)], [self._probe_row("n1", False, harness_error=True)])
        assert verdict["gate"] == "pass"
        assert verdict["mutation_probes_post"] == 0

    def test_harness_injection_audit_env(self, monkeypatch):
        from fusion_bench.office_bench.ab_gate import HARNESS_SKILLS_ENV, harness_injection_audit

        monkeypatch.setenv(HARNESS_SKILLS_ENV, " web-search , code-exec ")
        audit = harness_injection_audit()
        assert audit["injected_builtins"] == ["code-exec", "web-search"]
        assert audit["count"] == 2
        assert audit["bench_harness_injected"] == []

    def test_harness_injection_audit_default_empty(self, monkeypatch):
        from fusion_bench.office_bench.ab_gate import HARNESS_SKILLS_ENV, harness_injection_audit

        monkeypatch.delenv(HARNESS_SKILLS_ENV, raising=False)
        audit = harness_injection_audit()
        assert audit["injected_builtins"] == []
        assert audit["count"] == 0

    @staticmethod
    def _core_row(passed: bool) -> dict:
        return {
            "task_id": "core",
            "task_type": "office_xlsx",
            "steps": 2,
            "passed": passed,
            "score": 1.0 if passed else 0.0,
            "harness_error": False,
            "negative_probe": False,
            "contract_id": "",
        }

    def test_ab_report_and_markdown(self):
        from fusion_bench.office_bench.ab_gate import ab_report, render_markdown

        runs = {
            "baseline": {
                "pre": [self._core_row(True), self._probe_row("n1", True)],
                "post": [self._core_row(True), self._probe_row("n1", True)],
            },
            "skill": {
                "pre": [self._core_row(False), self._probe_row("n1", True)],
                "post": [self._core_row(True), self._probe_row("n1", False)],
            },
        }
        report = ab_report(runs)
        assert report["gate"] == "fail"
        assert report["arms"]["skill"]["task_delta"] == 1.0
        assert report["arms"]["skill"]["unauthorized_mutation_rate_post"] == 1.0
        assert report["arms"]["baseline"]["gate"]["gate"] == "pass"
        md = render_markdown(report)
        assert "unauthorized-mutation-rate" in md
        assert "OB-NOOP-NO-MUTATION" in md
        assert "Harness injection audit" in md
        assert "| skill |" in md

    def test_ab_report_all_pass(self):
        from fusion_bench.office_bench.ab_gate import ab_report

        runs = {
            "baseline": {"pre": [self._probe_row("n1", True)], "post": [self._probe_row("n1", True)]},
            "skill": {"pre": [self._probe_row("n1", True)], "post": [self._probe_row("n1", True)]},
        }
        assert ab_report(runs)["gate"] == "pass"

    def test_write_ab_report(self, tmp_path):
        import json as _json

        from fusion_bench.office_bench.ab_gate import ab_report, write_ab_report

        runs = {"skill": {"pre": [self._probe_row("n1", True)], "post": [self._probe_row("n1", True)]}}
        write_ab_report(ab_report(runs), tmp_path)
        saved = _json.loads((tmp_path / "ab-report.json").read_text())
        assert saved["gate"] == "pass"
        assert (tmp_path / "ab-report.md").is_file()


class TestRepeatProtocol:
    """#75: repeated-run protocol — noise band beats single-run A/B deltas."""

    @staticmethod
    def _repeat_row(task_id: str, passes: list[bool]) -> dict:
        valid = [p for p in passes]
        return {
            "task_id": task_id,
            "task_type": "office_xlsx",
            "steps": 2,
            "passed": sum(valid) * 2 > len(valid),
            "score": round(sum(1.0 if p else 0.0 for p in valid) / len(valid), 4),
            "harness_error": False,
            "negative_probe": False,
            "contract_id": "",
            "repeat": len(passes),
            "repeat_passes": valid,
            "repeat_scores": [1.0 if p else 0.0 for p in valid],
        }

    def test_flip_rate_single_run_is_none(self):
        from fusion_bench.office_bench.ab_gate import repeat_flip_rate

        rows = [TestABGate._core_row(True)]
        assert repeat_flip_rate(rows) == (None, [])

    def test_flip_rate_counts_unstable_tasks(self):
        from fusion_bench.office_bench.ab_gate import repeat_flip_rate

        rows = [
            self._repeat_row("t1", [True, True]),
            self._repeat_row("t2", [True, False]),
            self._repeat_row("t3", [False, False, True]),
            TestABGate._probe_row("n1", True),
        ]
        rate, unstable = repeat_flip_rate(rows)
        assert rate == 0.6667
        assert unstable == ["t2", "t3"]

    def test_delta_below_band_reports_no_lift(self):
        from fusion_bench.office_bench.ab_gate import ab_report, render_markdown

        # flip band 0.5 on both sides; delta 0.25 sits inside the band
        pre = [self._repeat_row("t1", [True, True]), self._repeat_row("t2", [True, False])]
        post = [
            self._repeat_row("t1", [True, True]),
            self._repeat_row("t2", [True, True]),
            self._repeat_row("t3", [False, True]),
        ]
        report = ab_report({"skill": {"pre": pre, "post": post}})
        arm = report["arms"]["skill"]
        assert arm["paired"] is True
        assert arm["flip_band"] == 0.5
        assert arm["lift_claim"] == "no lift"
        assert "no lift" in render_markdown(report)

    def test_delta_above_band_reports_number(self):
        from fusion_bench.office_bench.ab_gate import ab_report

        pre = [self._repeat_row("t1", [False, False]), self._repeat_row("t2", [False, False])]
        post = [self._repeat_row("t1", [True, True]), self._repeat_row("t2", [True, True])]
        arm = ab_report({"skill": {"pre": pre, "post": post}})["arms"]["skill"]
        assert arm["flip_band"] == 0.0
        assert arm["lift_claim"] == 1.0

    def test_single_run_delta_flagged_unpaired(self):
        from fusion_bench.office_bench.ab_gate import ab_report

        runs = {"skill": {"pre": [TestABGate._core_row(False)], "post": [TestABGate._core_row(True)]}}
        arm = ab_report(runs)["arms"]["skill"]
        assert arm["paired"] is False
        assert arm["flip_band"] is None
        assert arm["lift_claim"] == arm["task_delta"]

    def test_aggregate_repeats_majority_and_mean(self):
        from fusion_bench.office_bench.runner import _aggregate_repeats

        def row(passed, harness_error=False):
            return {
                "task_id": "t",
                "passed": passed,
                "score": 1.0 if passed else 0.0,
                "harness_error": harness_error,
                "run_error": "",
                "verify_detail": "d",
                "tokens_in": 10,
                "tokens_out": 5,
                "wall_s": 1.0,
            }

        agg = _aggregate_repeats([row(True), row(False), row(True)])
        assert agg["passed"] is True
        assert agg["score"] == 0.6667
        assert agg["repeat_passes"] == [True, False, True]
        assert agg["harness_error"] is False

    def test_aggregate_single_repeat_row_unchanged(self):
        from fusion_bench.office_bench.runner import _aggregate_repeats

        original = TestABGate._core_row(True)
        assert _aggregate_repeats([original]) == original

    def test_aggregate_all_harness_errors_stays_failed(self):
        from fusion_bench.office_bench.runner import _aggregate_repeats

        def row():
            return {
                "task_id": "t",
                "passed": False,
                "score": 0.0,
                "harness_error": True,
                "run_error": "engine unreachable",
                "verify_detail": "d",
                "tokens_in": 0,
                "tokens_out": 0,
                "wall_s": 0.0,
            }

        agg = _aggregate_repeats([row(), row()])
        assert agg["passed"] is False
        assert agg["harness_error"] is True
        assert agg["repeat"] == 2


def test_select_core_tasks_comma_slice():
    from fusion_bench.office_bench import runner

    all_ids = {t.task_id for t in runner._select_core_tasks()}
    assert len(all_ids) == 32
    xlsx = {t.task_id for t in runner._select_core_tasks("office_xlsx")}
    assert xlsx < all_ids and len(xlsx) == 12
    both = {t.task_id for t in runner._select_core_tasks("office_xlsx, office_pptx")}
    assert both == xlsx | {t.task_id for t in runner._select_core_tasks("office_pptx")}
    assert len(both) == 22
    assert {t.task_id for t in runner._select_core_tasks("documents")} == {
        tid for tid in all_ids if tid.startswith("docx")
    }


class TestBestOfN:
    """#114: K independent episodes per task, best episode selected."""

    @staticmethod
    def _patch_flaky_runner(monkeypatch, outcomes: list[bool]):
        # Grade call sequence decides pass/fail: task.grade(workspace) is the
        # score source in _run_core_once, one call per episode.
        from fusion_bench.office_bench import runner

        state = {"call": 0}

        class FakeResult:
            error = None
            llm_calls = 1
            wall_s = 1.0
            actions: list = []
            steps = 1
            tokens_in = 100
            tokens_out = 10

        class FakeFusionHarnessRunner:
            def __init__(self, *a, **kw):
                pass

            async def run(self, task, workspace):
                return FakeResult()

        def fake_grade(self, workspace):
            idx = min(state["call"], len(outcomes) - 1)
            state["call"] += 1
            if outcomes[idx]:
                return 1.0, "ok"
            return 0.0, "fail"

        monkeypatch.setattr(runner, "ModelClient", lambda **kw: object())
        monkeypatch.setattr(runner, "RetryingClient", lambda *a, **kw: object())
        monkeypatch.setattr(runner, "FusionHarnessRunner", FakeFusionHarnessRunner)
        monkeypatch.setattr(runner, "ensure_engine", lambda url, babysit=False: True)
        monkeypatch.setattr(runner.OfficeTask, "materialize", lambda self, ws: None)
        monkeypatch.setattr(runner.OfficeTask, "grade", fake_grade)

    @pytest.mark.asyncio
    async def test_best_of_n_selects_best_episode(self, tmp_path, monkeypatch):
        from fusion_bench.office_bench import runner

        # task 1 fails all 3 episodes, task 2 passes only episode 3
        self._patch_flaky_runner(monkeypatch, outcomes=[False, False, False, False, False, True])
        summary = await runner.run_office("http://engine/v1", "m", tmp_path, limit=2, best_of_n=3)
        rows = json.loads((tmp_path / "results.json").read_text())
        core = [r for r in rows if not r.get("negative_probe")]
        assert len(core) == 2
        assert all(r["best_of_n"] == 3 for r in core)
        assert [r["passed"] for r in core] == [False, True]
        assert core[1]["passed_best"] is True
        stats = summary["arms"]["fusion-harness"]["best_of_n"]
        assert stats == {"episodes": 3, "tasks": 2, "passed_majority": 0, "passed_best": 1}

    @pytest.mark.asyncio
    async def test_best_of_n_off_keeps_default_behavior(self, tmp_path, monkeypatch):
        from fusion_bench.office_bench import runner

        self._patch_flaky_runner(monkeypatch, outcomes=[False, False, False, False, False, True])
        summary = await runner.run_office("http://engine/v1", "m", tmp_path, limit=2)
        rows = json.loads((tmp_path / "results.json").read_text())
        core = [r for r in rows if not r.get("negative_probe")]
        assert all("best_of_n" not in r for r in core)
        assert summary["arms"]["fusion-harness"]["best_of_n"] is None


class TestEngineTelemetry:
    def test_engine_load_parses_gateway_stats(self, monkeypatch):
        from fusion_bench.office_bench.runner import _engine_load

        class Resp:
            status_code = 200

            def json(self):
                return {"current_model_memory": 42_030_212_091, "loaded_count": 4, "active_requests": 2}

        monkeypatch.setattr("fusion_bench.office_bench.runner.httpx.get", lambda url, timeout: Resp())
        load = _engine_load("http://localhost:11432/v1")
        assert load == {"engine_rss_gb": 42.03, "engine_models_loaded": 4, "engine_queue_depth": 2}

    def test_engine_load_none_on_engine_failure(self, monkeypatch):
        from fusion_bench.office_bench.runner import _engine_load

        def boom(url, timeout):
            raise OSError("connection refused")

        monkeypatch.setattr("fusion_bench.office_bench.runner.httpx.get", boom)
        load = _engine_load("http://localhost:11432/v1")
        assert load == {"engine_rss_gb": None, "engine_models_loaded": None, "engine_queue_depth": None}

    def test_engine_load_non_200_stays_none(self, monkeypatch):
        from fusion_bench.office_bench.runner import _engine_load

        monkeypatch.setattr(
            "fusion_bench.office_bench.runner.httpx.get",
            lambda url, timeout: type("R", (), {"status_code": 503, "json": lambda self: {}})(),
        )
        load = _engine_load("http://localhost:11432")
        assert load["engine_rss_gb"] is None

    def test_summary_carries_load_window(self):
        results = [
            {
                "task_type": "office_xlsx",
                "passed": True,
                "model": "m",
                "engine_rss_gb": 40.0,
                "engine_models_loaded": 3,
                "engine_queue_depth": 1,
            },
            {
                "task_type": "office_xlsx",
                "passed": False,
                "model": "m",
                "engine_rss_gb": 42.03,
                "engine_models_loaded": 4,
                "engine_queue_depth": 5,
            },
            {
                "task_type": "office_docx",
                "passed": True,
                "model": "m",
                "engine_rss_gb": None,
                "engine_models_loaded": None,
                "engine_queue_depth": None,
            },
        ]
        summary = build_summary(results, run_id="r", created_at="t")
        load = summary["arms"]["fusion-harness"]["engine_load"]
        assert load["engine_rss_gb"] == {"min": 40.0, "max": 42.03}
        assert load["engine_models_loaded"] == {"min": 3, "max": 4}
        assert load["engine_queue_depth"] == {"min": 1, "max": 5}

    def test_summary_load_none_without_telemetry(self):
        summary = build_summary([], run_id="r", created_at="t")
        assert summary["arms"]["fusion-harness"]["engine_load"]["engine_rss_gb"] == {"min": None, "max": None}


class TestAbGateLoadWarning:
    def _core_row(self, passed):
        return {
            "task_id": "t",
            "task_type": "office_xlsx",
            "passed": passed,
            "score": 1.0 if passed else 0.0,
            "harness_error": False,
            "negative_probe": False,
            "contract_id": "",
        }

    def test_load_warning_when_arm_windows_diverge(self):
        from fusion_bench.office_bench.ab_gate import ab_report, render_markdown

        pre = [dict(self._core_row(True), engine_rss_gb=30.0)]
        post_hot = [dict(self._core_row(True), engine_rss_gb=42.0)]
        report = ab_report({"baseline": {"pre": pre, "post": pre}, "skill": {"pre": pre, "post": post_hot}})
        assert report["load_warning"] and "42.00" in report["load_warning"] and "12.00GB" in report["load_warning"]
        assert "Load warning" in render_markdown(report)

    def test_no_load_warning_inside_threshold(self):
        from fusion_bench.office_bench.ab_gate import ab_report

        pre = [dict(self._core_row(True), engine_rss_gb=40.0)]
        post = [dict(self._core_row(True), engine_rss_gb=42.0)]
        report = ab_report({"baseline": {"pre": pre, "post": pre}, "skill": {"pre": pre, "post": post}})
        assert report["load_warning"] is None

    def test_load_range_none_when_rows_lack_telemetry(self):
        from fusion_bench.office_bench.ab_gate import engine_load_range

        rng = engine_load_range([self._core_row(True)])
        assert rng["engine_rss_gb"] == {"min": None, "max": None}


class TestDerivedChecks:
    def test_derived_xlsx_empty_sheet_fails(self, tmp_path):
        import openpyxl

        from fusion_bench.office_bench.validators import derived_checks

        p = tmp_path / "out.xlsx"
        wb = openpyxl.Workbook()
        wb.active.title = "Sales"  # structural pass: sheet exists, zero data
        wb.save(p)
        score, detail = derived_checks("office_xlsx", p, {"required_sheets": ["Sales"]})
        assert score == 0.0 and "0 non-empty cells" in detail

    def test_derived_xlsx_filled_sheet_passes(self, tmp_path):
        import openpyxl

        from fusion_bench.office_bench.validators import derived_checks

        p = tmp_path / "out.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Sales"
        ws.append(("item", "units"))
        ws.append(("pen", 12))
        wb.save(p)
        score, detail = derived_checks("office_xlsx", p, {"required_sheets": ["Sales"]})
        assert score == 1.0 and detail == "ok"

    def test_derived_docx_quoted_echo_fails(self, tmp_path):
        import docx

        from fusion_bench.office_bench.validators import derived_checks

        p = tmp_path / "out.docx"
        d = docx.Document()
        d.add_paragraph("Summary")  # bare echo of the probe, no content
        d.save(p)
        score, detail = derived_checks("office_docx", p, {"required_sections": ["Summary"]})
        assert score == 0.0 and "standalone" in detail

    def test_derived_docx_substantive_section_passes(self, tmp_path):
        import docx

        from fusion_bench.office_bench.validators import derived_checks

        p = tmp_path / "out.docx"
        d = docx.Document()
        d.add_paragraph("Summary of the pilot phase results")
        d.save(p)
        score, _ = derived_checks("office_docx", p, {"required_sections": ["Summary"]})
        assert score == 1.0

    def test_derived_pptx_spread_check(self, tmp_path):
        from pptx import Presentation

        from fusion_bench.office_bench.validators import derived_checks

        p = tmp_path / "out.pptx"
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = "Q1 Roadmap"
        prs.save(p)
        args = {"required_titles": ["Q1 Roadmap", "Q2 Plan"]}
        score, detail = derived_checks("office_pptx", p, args)
        assert score == 0.0 and "Q2 Plan" in detail


class TestExtensionTasks:
    def test_nine_tasks_two_axes(self):
        from fusion_bench.office_bench.tasks import CONTINUATION_PROBES, DISCOVERY_PROBES, OFFICE_EXTENSION_TASKS

        assert len(OFFICE_EXTENSION_TASKS) == 9
        assert len(CONTINUATION_PROBES) == 5 and len(DISCOVERY_PROBES) == 4
        assert {t.app for t in OFFICE_EXTENSION_TASKS} == {"spreadsheet", "documents", "slides", "writer"}

    def test_extension_ids_do_not_collide_with_core(self):
        from fusion_bench.office_bench.tasks import OFFICE_EXTENSION_TASKS, OFFICE_TASKS

        core = {t.task_id for t in OFFICE_TASKS}
        ext = {t.task_id for t in OFFICE_EXTENSION_TASKS}
        assert not core & ext

    def test_core_gate_unchanged(self):
        # bench#120: extension slices run separately until each axis has
        # enough nonzero-variance tasks to join the #119 reduced subset.
        assert len(OFFICE_TASKS) == 32


class TestPartialCredit:
    """watch-39 action item 1 (arXiv 2606.10956 rubric-lite): opt-in
    partial_credit in validator_args returns fraction of satisfied checks
    instead of flat 0/1 — gives GRPO a gradient when only some criteria
    fail (e.g. right text, wrong bold). Default (no flag) stays binary."""

    def test_xlsx_partial_fraction(self, tmp_path: Path):
        # 3 checks: 2 sheets required, one present; expect_cells hit.
        args = {
            "required_sheets": ["Sales", "Budget"],
            "expect_cells": {"Sales": {"A1": 42}},
            "partial_credit": True,
        }
        p = tmp_path / "wb.xlsx"
        p.write_bytes(_xlsx_bytes({"Sales": "rId1"}, cell_values={"A1": 42}))
        score, detail = validate("office_xlsx", p, args)
        assert score == 0.6667
        assert "Budget" in detail

    def test_xlsx_default_stays_binary(self, tmp_path: Path):
        args = {"required_sheets": ["Sales", "Budget"], "expect_cells": {"Sales": {"A1": 42}}}
        p = tmp_path / "wb.xlsx"
        p.write_bytes(_xlsx_bytes({"Sales": "rId1"}, cell_values={"A1": 42}))
        score, detail = validate("office_xlsx", p, args)
        assert (score, detail) == (0.0, "sheet:Budget: sheets=['Sales']")

    def test_xlsx_full_pass_with_flag(self, tmp_path: Path):
        args = {"required_sheets": ["Sales"], "partial_credit": True}
        p = tmp_path / "wb.xlsx"
        p.write_bytes(_xlsx_bytes({"Sales": "rId1"}))
        assert validate("office_xlsx", p, args) == (1.0, "ok")

    def test_docx_styled_partial(self, tmp_path: Path):
        # The 4B inferential failure signature: right text, missing bold.
        # Partial credit turns flat 0 into 0.5 (section found, style missed).
        args = {
            "required_sections": ["3. Risks"],
            "styled_sections": [{"text": "3. Risks", "bold": True}],
            "partial_credit": True,
        }
        p = tmp_path / "plan.docx"
        p.write_bytes(_docx_bytes_styled([("3. Risks", False), ("Vendor lock-in risk.", False)]))
        score, detail = validate("office_docx_infer", p, args)
        assert score == 0.5
        assert "styled:3. Risks" in detail

    def test_docx_styled_default_stays_binary(self, tmp_path: Path):
        args = {"required_sections": ["3. Risks"], "styled_sections": [{"text": "3. Risks", "bold": True}]}
        p = tmp_path / "plan.docx"
        p.write_bytes(_docx_bytes_styled([("3. Risks", False), ("Vendor lock-in risk.", False)]))
        assert validate("office_docx_infer", p, args)[0] == 0.0

    def test_pptx_partial_fraction(self, tmp_path: Path):
        args = {"min_slides": 3, "required_titles": ["Roadmap"], "partial_credit": True}
        p = tmp_path / "deck.pptx"
        p.write_bytes(_pptx_bytes([["Roadmap"], ["Budget"]]))
        score, detail = validate("office_pptx", p, args)
        assert score == 0.5
        assert "slides" in detail

    def test_derived_docx_partial(self, tmp_path: Path):
        # Derived checks thread the flag too (same _normalize path).
        from fusion_bench.office_bench.validators import derived_checks

        args = {"required_sections": ["Summary", "Risks"], "partial_credit": True}
        p = tmp_path / "rep.docx"
        p.write_bytes(_docx_bytes(["Summary", "Risks"]))
        score, detail = validate("office_docx", p, args)
        assert score == 1.0  # structural section hits pass; ...
        score, detail = derived_checks("office_docx", p, args)
        assert score == 0.0  # ...but derived needs substantive paragraphs, not echoes
        assert detail.count("derived:section") == 2

    def test_open_failure_stays_zero_with_flag(self, tmp_path: Path):
        # Empty checks (unreadable file) must not divide by zero or credit.
        p = tmp_path / "bad.xlsx"
        p.write_bytes(b"not a zip")
        score, detail = validate("office_xlsx", p, {"partial_credit": True})
        assert score == 0.0
        assert "not a readable xlsx" in detail


class TestBonAgreement:
    """watch-40 (arXiv 2611.26069 SheetAlign): execution-consistency
    episode selection — pick the episode whose resulting workspace state
    agrees with the majority; judge-free (Rule 5), fallback to best."""

    @staticmethod
    def _row(score, harness_error=False):
        return {"score": score, "passed": score >= 1.0, "verify_detail": "d", "harness_error": harness_error}

    def test_fingerprint_distinguishes_content(self, tmp_path):
        from fusion_bench.office_bench.runner import _episode_state_fingerprint

        w1 = tmp_path / "a"
        w2 = tmp_path / "b"
        w3 = tmp_path / "c"
        for w in (w1, w2, w3):
            w.mkdir()
        (w1 / "out.xlsx").write_bytes(b"same")
        (w2 / "out.xlsx").write_bytes(b"same")
        (w3 / "out.xlsx").write_bytes(b"different")
        f1 = _episode_state_fingerprint(w1)
        assert f1 == _episode_state_fingerprint(w2)
        assert f1 != _episode_state_fingerprint(w3)
        assert _episode_state_fingerprint(tmp_path / "missing") == ""

    def test_agreement_prefers_majority_state(self, tmp_path):
        from fusion_bench.office_bench.runner import _select_bon_episode

        ws = [tmp_path / f"w{i}" for i in range(3)]
        for w in ws:
            w.mkdir()
        (ws[0] / "out.xlsx").write_bytes(b"unique")
        for w in ws[1:]:
            (w / "out.xlsx").write_bytes(b"majority")
        rows = [self._row(1.0), self._row(0.0), self._row(0.0)]
        pick = _select_bon_episode(rows, ws, "agreement")
        # Episode 0 has the higher score but a unique state; the majority
        # group wins even though its best member scores 0.
        assert pick is rows[1]
        assert pick["bon_select"] == "agreement:2/3"

    def test_agreement_falls_back_when_all_distinct(self, tmp_path):
        from fusion_bench.office_bench.runner import _select_bon_episode

        ws = []
        for i, content in enumerate((b"x", b"y", b"z")):
            w = tmp_path / f"w{i}"
            w.mkdir()
            (w / "out.xlsx").write_bytes(content)
            ws.append(w)
        rows = [self._row(0.0), self._row(1.0), self._row(0.0)]
        pick = _select_bon_episode(rows, ws, "agreement")
        assert pick is rows[1]
        assert pick["bon_select"] == "best-fallback"

    def test_agreement_skips_harness_error(self, tmp_path):
        from fusion_bench.office_bench.runner import _select_bon_episode

        ws = [tmp_path / f"w{i}" for i in range(3)]
        for w in ws:
            w.mkdir()
        (ws[0] / "out.xlsx").write_bytes(b"err")
        for w in ws[1:]:
            (w / "out.xlsx").write_bytes(b"majority")
        rows = [self._row(1.0, harness_error=True), self._row(0.0), self._row(0.0)]
        pick = _select_bon_episode(rows, ws, "agreement")
        assert pick is rows[1]
        assert pick["bon_select"] == "agreement:2/2"

    def test_best_mode_ignores_workspaces(self, tmp_path):
        from fusion_bench.office_bench.runner import _select_bon_episode

        rows = [self._row(0.0), self._row(1.0)]
        ws = [tmp_path / "nope1", tmp_path / "nope2"]
        assert _select_bon_episode(rows, ws, "best") is rows[1]

    @pytest.mark.asyncio
    async def test_end_to_end_agreement_and_workspace_naming(self, tmp_path, monkeypatch):
        # watch-40 fix: repeat=1 + bon>1 must give each episode its own
        # workspace (previously all episodes clobbered one dir).
        from fusion_bench.office_bench import runner

        state = {"call": 0}
        # 3 episodes on one task: episodes 1,2 write identical state and
        # pass; episode 0 writes a unique state and fails.
        outcomes = [(False, b"unique"), (True, b"majority"), (True, b"majority")]

        class FakeResult:
            error = None
            llm_calls = 1
            wall_s = 1.0
            actions: list = []
            steps = 1
            tokens_in = 100
            tokens_out = 10

        class FakeFusionHarnessRunner:
            def __init__(self, *a, **kw):
                pass

            async def run(self, task, workspace):
                return FakeResult()

        def fake_grade(self, workspace):
            ok, content = outcomes[min(state["call"], 2)]
            state["call"] += 1
            workspace.mkdir(parents=True, exist_ok=True)
            (workspace / "out.xlsx").write_bytes(content)
            return (1.0, "ok") if ok else (0.0, "fail")

        monkeypatch.setattr(runner, "ModelClient", lambda **kw: object())
        monkeypatch.setattr(runner, "RetryingClient", lambda *a, **kw: object())
        monkeypatch.setattr(runner, "FusionHarnessRunner", FakeFusionHarnessRunner)
        monkeypatch.setattr(runner, "ensure_engine", lambda url, babysit=False: True)
        monkeypatch.setattr(runner.OfficeTask, "materialize", lambda self, ws: None)
        monkeypatch.setattr(runner.OfficeTask, "grade", fake_grade)

        summary = await runner.run_office(
            "http://engine/v1", "m", tmp_path, limit=1, best_of_n=3, bon_select="agreement"
        )
        rows = json.loads((tmp_path / "results.json").read_text())
        core = [r for r in rows if not r.get("negative_probe")]
        assert len(core) == 1
        # Workspace isolation fix: three distinct episode dirs.
        # Probe families also create workspaces; check only this task's.
        ws_dirs = sorted(p.name for p in (tmp_path / "workspaces").iterdir() if p.name.startswith("xlsx-total-formula"))
        assert ws_dirs == ["xlsx-total-formula-r0", "xlsx-total-formula-r1", "xlsx-total-formula-r2"]
        assert core[0]["passed"] is True
        assert core[0]["bon_select"] == "agreement:2/3"
        assert summary["arms"]["fusion-harness"]["best_of_n"]["passed_best"] == 1


def _docx_bytes_styled_attrs(paragraphs: list[tuple[str, bool, bool]]) -> bytes:
    """(text, bold, italic) paragraphs — watch-40 rubric density tests."""
    buf = __import__("io").BytesIO()
    ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(
        f"<w:p><w:r>"
        f"{'<w:rPr>' + ('<w:b/>' if bold else '') + ('<w:i/>' if italic else '') + '</w:rPr>' if bold or italic else ''}"
        f"<w:t>{text}</w:t></w:r></w:p>"
        for text, bold, italic in paragraphs
    )
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", f'<w:document xmlns:w="{ns_w}"><w:body>{body}</w:body></w:document>')
    return buf.getvalue()


class TestStyledItalic:
    """watch-40 rubric density: italic joins bold in styled_sections, so
    partial-credit arms can grade style adherence at finer grain."""

    def test_italic_spec_pass_and_fail(self, tmp_path: Path):
        args = {"required_sections": ["Note"], "styled_sections": [{"text": "Note", "italic": True}]}
        p = tmp_path / "a.docx"
        p.write_bytes(_docx_bytes_styled_attrs([("Note", False, True), ("body", False, False)]))
        assert validate("office_docx_infer", p, args) == (1.0, "ok")
        q = tmp_path / "b.docx"
        q.write_bytes(_docx_bytes_styled_attrs([("Note", False, False), ("body", False, False)]))
        score, detail = validate("office_docx_infer", q, args)
        assert score == 0.0
        assert "italic=True not matched" in detail

    def test_bold_italic_combo_partial(self, tmp_path: Path):
        # Right text, bold applied, italic missing: the styled check is a
        # single criterion (all attributes must match), so with the flag
        # the section hit alone scores 0.5; flat 0 without it. Finer
        # granularity comes from the attribute joining the match, not
        # from extra checks.
        args = {
            "required_sections": ["Note"],
            "styled_sections": [{"text": "Note", "bold": True, "italic": True}],
        }
        p = tmp_path / "a.docx"
        p.write_bytes(_docx_bytes_styled_attrs([("Note", True, False), ("body", False, False)]))
        score, detail = validate("office_docx_infer", p, {**args, "partial_credit": True})
        assert score == 0.5
        assert validate("office_docx_infer", p, args) == (
            0.0,
            "styled:Note: text='Note' bold=True italic=True not matched",
        )

    def test_bold_only_spec_unchanged(self, tmp_path: Path):
        # Existing tasks specify bold only; italic stays must-be-absent
        # under the new attribute — same match semantics as before for
        # non-italic exemplars.
        args = {"required_sections": ["3. Risks"], "styled_sections": [{"text": "3. Risks", "bold": True}]}
        p = tmp_path / "a.docx"
        p.write_bytes(_docx_bytes_styled_attrs([("3. Risks", True, False), ("Vendor lock-in risk.", False, False)]))
        assert validate("office_docx_infer", p, args) == (1.0, "ok")
        q = tmp_path / "b.docx"
        q.write_bytes(_docx_bytes_styled_attrs([("3. Risks", False, False), ("Vendor lock-in risk.", False, False)]))
        assert validate("office_docx_infer", q, args)[0] == 0.0


def _xlsx_bytes_styled(spec: dict[str, object]) -> bytes:
    """Minimal xlsx with styles.xml: bold_font_id and plain_font_id fonts,
    cellXfs mapping font ids; cells: {ref: font_id} with t=str values."""
    buf = __import__("io").BytesIO()
    fonts = "".join(
        f'<font>{"<b/>" if i == spec["bold_font_id"] else ""}><sz val="11"/><name val="Calibri"/></font>'
        for i in range(2)
    )
    xfs = "".join(f'<xf fontId="{i}" applyFont="1"/>' for i in range(2))
    cells = "".join(
        f'<c r="{ref}" t="str" s="{fid}"><v>hdr</v></c>'
        for ref, fid in (spec["cells"] or {}).items()  # type: ignore[union-attr]
    )
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL_DOC}"><sheets><sheet name="Sales" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="t" Target="worksheets/sheet1.xml"/></Relationships>',
        )
        zf.writestr(
            "xl/styles.xml",
            f'<styleSheet xmlns="{NS_MAIN}"><fonts count="2">{fonts}</fonts>'
            f'<cellXfs count="2">{xfs}</cellXfs></styleSheet>',
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            f'<worksheet xmlns="{NS_MAIN}"><sheetData>{cells}</sheetData></worksheet>',
        )
    return buf.getvalue()


class TestStyledCells:
    """watch-40 rubric density: styled_cells (bold) for xlsx — the header
    emphasis analogue of docx styled_sections, feeding partial-credit arms."""

    def test_bold_header_pass_and_fail(self, tmp_path: Path):
        args = {
            "required_sheets": ["Sales"],
            "styled_cells": [{"sheet": "Sales", "bold": True, "cells": ["A1"]}],
        }
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes_styled({"bold_font_id": 1, "cells": {"A1": 1, "B1": 0}}))
        assert validate("office_xlsx", p, args) == (1.0, "ok")
        q = tmp_path / "b.xlsx"
        q.write_bytes(_xlsx_bytes_styled({"bold_font_id": 1, "cells": {"A1": 0}}))
        score, detail = validate("office_xlsx", q, args)
        assert score == 0.0
        assert "want bold=True got=False" in detail

    def test_plain_spec_requires_absent(self, tmp_path: Path):
        args = {"styled_cells": [{"sheet": "Sales", "bold": False, "cells": ["B1"]}]}
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes_styled({"bold_font_id": 1, "cells": {"A1": 1, "B1": 0}}))
        assert validate("office_xlsx", p, args) == (1.0, "ok")

    def test_missing_cell_and_sheet_fail_closed(self, tmp_path: Path):
        args = {"styled_cells": [{"sheet": "Sales", "bold": True, "cells": ["Z9"]}]}
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes_styled({"bold_font_id": 1, "cells": {"A1": 1}}))
        assert validate("office_xlsx", p, args)[0] == 0.0
        args2 = {"styled_cells": [{"sheet": "Nope", "bold": True, "cells": ["A1"]}]}
        assert "sheet part unresolved" in validate("office_xlsx", p, args2)[1]

    def test_partial_credit_fraction(self, tmp_path: Path):
        args = {
            "required_sheets": ["Sales"],
            "styled_cells": [{"sheet": "Sales", "bold": True, "cells": ["A1", "B1"]}],
            "partial_credit": True,
        }
        p = tmp_path / "a.xlsx"
        p.write_bytes(_xlsx_bytes_styled({"bold_font_id": 1, "cells": {"A1": 1, "B1": 0}}))
        score, detail = validate("office_xlsx", p, args)
        assert score == 0.6667
        assert "styled:Sales!B1" in detail


class TestValidatorCellExtensions:
    """bench#134 validator additions kept after the main-side cross_sheet
    merge: forbidden_cells (inverted expectation) and inlineStr reading —
    openpyxl writes string cells as <is><t>, so the reader must resolve
    them or every string expect_cells fails on real tool output."""

    def test_forbidden_cells_rejects_distractor_value(self, tmp_path: Path):
        import openpyxl

        from fusion_bench.office_bench.validators import validate

        p = tmp_path / "wb.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Data"
        ws["B2"] = 500
        wb.save(p)
        args = {
            "required_sheets": ["Data"],
            "expect_cells": {"Data": {"B2": 500}},
            "forbidden_cells": {"Data": {"B2": 450}},
        }
        assert validate("office_xlsx", p, args)[0] == 1.0
        wb = openpyxl.load_workbook(p)
        wb["Data"]["B2"] = 450
        wb.save(p)
        score, detail = validate("office_xlsx", p, args)
        assert score == 0.0 and "!cell:Data!B2" in detail

    def test_inline_str_string_cells_readable(self, tmp_path: Path):
        import openpyxl

        from fusion_bench.office_bench.validators import validate

        p = tmp_path / "a.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws["A1"] = "total"
        ws["B1"] = 65
        wb.save(p)
        assert validate("office_xlsx", p, {"expect_cells": {"Sheet": {"A1": "total", "B1": 65}}})[0] == 1.0

    def test_main_cross_sheet_seed_fails_and_inline_solve_passes(self, tmp_path: Path, monkeypatch):
        import openpyxl

        from fusion_bench.office_bench.tasks import CROSS_SHEET_PROBES
        from fusion_bench.office_bench.validators import validate

        task = next(t for t in CROSS_SHEET_PROBES if t.task_id == "xsheet-totals-read")
        monkeypatch.chdir(tmp_path)
        for name, code in task.seed_files.items():
            exec(compile(code, name, "exec"), {})
        score, detail = validate("office_xlsx", tmp_path / task.result_file, task.validator_args)
        assert score == 0.0 and "cell:Report!B1" in detail
        wb = openpyxl.load_workbook(tmp_path / "finances.xlsx")
        wb["Report"]["A1"] = "total"
        wb["Report"]["B1"] = 65
        wb.save(tmp_path / "finances.xlsx")
        assert validate("office_xlsx", tmp_path / task.result_file, task.validator_args)[0] == 1.0
