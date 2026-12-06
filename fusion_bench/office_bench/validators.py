"""Office file validators (issue #56).

Vendored from fusion-trainer#90 `rlsl/reward_plugins.py` (office_xlsx /
office_docx / office_pptx) — same structural checks, adapted to a
bench-facing signature `validate(task_type, path, args) -> (score, detail)`.
Keep in sync with the upstream plugin family; pure stdlib zipfile + ElementTree
over OOXML, deterministic, CI-testable.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

logger = logging.getLogger(__name__)

_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_WML = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def validate(task_type: str, path: Path, args: dict) -> tuple[float, str]:
    if task_type in ("office_xlsx", "office_xlsx_infer"):
        # office_xlsx_infer (bench#67 expansion): same structural checks,
        # reported as a separate task_type so inferential vs descriptive
        # pass rates compare — mirrors the office_docx_infer split.
        return _validate_xlsx(path, args)
    if task_type in ("office_docx", "office_docx_infer"):
        # office_docx_infer (#67): same structural checks, reported as a
        # separate task_type so inferential vs descriptive pass rates compare.
        return _validate_docx(path, args)
    if task_type == "office_pptx":
        return _validate_pptx(path, args)
    return 0.0, f"unknown task_type: {task_type}"


def extract_text(task_type: str, path: Path) -> str:
    """All text content of an OOXML part (#67 fidelity anchors). docx/pptx only."""
    if task_type in ("office_docx", "office_docx_infer"):
        with zipfile.ZipFile(path) as zf:
            doc = ET.fromstring(zf.read("word/document.xml"))
            return "\n".join(
                "".join(t.text or "" for t in p.iter(f"{{{_NS_WML}}}t")) for p in doc.iter(f"{{{_NS_WML}}}p")
            )
    if task_type == "office_pptx":
        with zipfile.ZipFile(path) as zf:
            slides = sorted(n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
            return "\n".join(
                " ".join(
                    el.text or ""
                    for el in ET.fromstring(zf.read(name)).iter()
                    if isinstance(el.tag, str) and el.tag.endswith("}t")
                )
                for name in slides
            )
    raise ValueError(f"extract_text: unsupported task_type {task_type}")


def _normalize(parts: list[tuple[str, bool, str]], partial: bool = False) -> tuple[float, str]:
    failed = [f"{name}: {detail}" for name, ok, detail in parts if not ok]
    if partial and parts:
        # NCRE-style rubric-lite (arXiv 2606.10956): fraction of satisfied
        # criteria. Opt-in per task via validator_args["partial_credit"] —
        # gives GRPO a gradient when only some criteria fail (e.g. right
        # text, wrong bold style) instead of a flat 0.
        passed = sum(1 for _, ok, _ in parts if ok)
        return (round(passed / len(parts), 4), "; ".join(failed) if failed else "ok")
    return (1.0, "ok") if not failed else (0.0, "; ".join(failed))


# issue #64: negative probes. A positive-only validator fails open — it can
# credit a run whose only merit is keyword/artifact presence, including
# over-trigger (unsolicited edits the task never asked for, the small-model
# failure mode documented in arXiv 2610.02142). The forbidden_* args below
# let a task assert absence: the artifact must NOT contain the listed
# sheet/section/title. Combined with no-op probe tasks they gate
# over-trigger and keyword false positives.


def _sheet_target(zf: zipfile.ZipFile, sheet_name: str, sheets: dict[str, str]) -> str | None:
    rid = sheets.get(sheet_name, "")
    for rel in ET.fromstring(zf.read("xl/_rels/workbook.xml.rels")).iter(f"{{{_NS_PKG_REL}}}Relationship"):
        if rel.get("Id") == rid:
            target = rel.get("Target", "worksheets/sheet1.xml").lstrip("/")
            return target if target.startswith("xl/") else f"xl/{target}"
    return None


def _sheet_formula_counts(zf: zipfile.ZipFile, target: str) -> tuple[int, int]:
    root = ET.fromstring(zf.read(target))
    ns = {"m": _NS_MAIN}
    formulas = len(root.findall(".//m:f", ns))
    values = 0
    for c in root.findall(".//m:c", ns):
        if c.get("t") == "str" or c.find("m:f", ns) is not None:
            continue
        v = c.find("m:v", ns)
        if v is not None and v.text and re.fullmatch(r"-?\d+(\.\d+)?", v.text.strip()):
            values += 1
    return formulas, values


def _cell_matches(have: tuple[str, str] | None, want: object) -> bool:
    # bench#120: compare one stored cell value against an expectation.
    # Numeric wants compare as floats on t="n"/untyped cells; string wants
    # compare on t="str"/"inlineStr" cells only — shared-string (t="s")
    # indexes are not resolvable here and intentionally never match.
    if have is None:
        return False
    t, raw = have
    if isinstance(want, (int, float)) and not isinstance(want, bool):
        try:
            return t in ("", "n") and float(raw) == float(want)
        except ValueError:
            return False
    return t in ("str", "inlineStr") and raw == str(want)


def _font_has_flag(zf: zipfile.ZipFile, font_id: int, tag: str) -> bool:
    """Whether styles.xml fonts[font_id] carries <b/> / <i/> (watch-40
    rubric density: styled_cells for xlsx, mirroring docx styled_sections).
    Missing styles part or out-of-range font id counts as flag absent."""
    try:
        styles = ET.fromstring(zf.read("xl/styles.xml"))
    except KeyError:
        return False
    fonts = styles.findall("m:fonts/m:font", {"m": _NS_MAIN})
    if font_id < 0 or font_id >= len(fonts):
        return False
    el = fonts[font_id].find(f"m:{tag}", {"m": _NS_MAIN})
    return el is not None and el.get(f"{{{_NS_MAIN}}}val", "1") not in ("0", "false")


def _cell_font_flags(zf: zipfile.ZipFile, ws: ET.Element, ref: str, tag: str) -> bool | None:
    """Flag state for one cell via s= style index -> cellXfs -> fontId.
    None = cell not present / no resolvable style."""
    for c in ws.iter(f"{{{_NS_MAIN}}}c"):
        if c.get("r", "") == ref:
            s = c.get("s", "")
            if not s:
                return False
            try:
                styles = ET.fromstring(zf.read("xl/styles.xml"))
            except KeyError:
                return False
            xfs = styles.findall("m:cellXfs/m:xf", {"m": _NS_MAIN})
            idx = int(s)
            if idx < 0 or idx >= len(xfs):
                return False
            font_id = int(xfs[idx].get("fontId", "0") or 0)
            return _font_has_flag(zf, font_id, tag)
    return None


def _validate_xlsx(path: Path, args: dict) -> tuple[float, str]:
    required = [str(s) for s in (args.get("required_sheets") or [])]
    checks: list[tuple[str, bool, str]] = []
    try:
        with zipfile.ZipFile(path) as zf:
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            sheets = {
                sh.get("name", ""): sh.get(
                    "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", ""
                )
                for sh in wb.findall("m:sheets/m:sheet", {"m": _NS_MAIN})
            }
            for name in required:
                checks.append((f"sheet:{name}", name in sheets, f"sheets={sorted(sheets)}"))
            for name in [str(s) for s in (args.get("forbidden_sheets") or [])]:
                checks.append((f"!sheet:{name}", name not in sheets, f"forbidden sheet {name!r} present"))
            # bench#120 (work-continuation axis): preservation half — cells
            # of a pre-existing sheet must survive the requested change.
            for sheet_name, cells_spec in (args.get("expect_cells") or {}).items():
                target = _sheet_target(zf, str(sheet_name), sheets)
                if target is None:
                    checks.append((f"cells:{sheet_name}", False, "sheet part unresolved"))
                    continue
                ws = ET.fromstring(zf.read(target))
                got: dict[str, tuple[str, str]] = {}
                for c in ws.iter(f"{{{_NS_MAIN}}}c"):
                    v = c.find(f"{{{_NS_MAIN}}}v")
                    if v is not None and v.text is not None:
                        got[c.get("r", "")] = (c.get("t", ""), v.text)
                    else:
                        # openpyxl writes strings as inlineStr (<is><t>), not
                        # <v> — unreadable string cells made every string
                        # expectation fail on real tool output (#134).
                        is_el = c.find(f"{{{_NS_MAIN}}}is")
                        if is_el is not None:
                            text = "".join(t.text or "" for t in is_el.iter(f"{{{_NS_MAIN}}}t"))
                            if text:
                                got[c.get("r", "")] = (c.get("t", ""), text)
                for ref, want in dict(cells_spec).items():
                    have = got.get(str(ref))
                    checks.append(
                        (
                            f"cell:{sheet_name}!{ref}",
                            _cell_matches(have, want),
                            f"want={want!r} got={have}",
                        )
                    )
            # bench#134: cells that must NOT hold a given value — pins the
            # distractor-sheet trap (a plausible-but-wrong value the model
            # copies) and over-marked rows (statuses the threshold excludes).
            for sheet_name, cells_spec in (args.get("forbidden_cells") or {}).items():
                target = _sheet_target(zf, str(sheet_name), sheets)
                if target is None:
                    checks.append((f"!cells:{sheet_name}", False, "sheet part unresolved"))
                    continue
                ws = ET.fromstring(zf.read(target))
                got: dict[str, tuple[str, str]] = {}
                for c in ws.iter(f"{{{_NS_MAIN}}}c"):
                    v = c.find(f"{{{_NS_MAIN}}}v")
                    if v is not None and v.text is not None:
                        got[c.get("r", "")] = (c.get("t", ""), v.text)
                    else:
                        is_el = c.find(f"{{{_NS_MAIN}}}is")
                        if is_el is not None:
                            text = "".join(t.text or "" for t in is_el.iter(f"{{{_NS_MAIN}}}t"))
                            if text:
                                got[c.get("r", "")] = (c.get("t", ""), text)
                for ref, forbidden in dict(cells_spec).items():
                    have = got.get(str(ref))
                    matches = _cell_matches(have, forbidden)
                    checks.append(
                        (
                            f"!cell:{sheet_name}!{ref}",
                            not matches,
                            f"forbidden={forbidden!r} got={have}",
                        )
                    )
            # watch-40 rubric density: styled cells (currently bold) for
            # xlsx — header emphasis is the xlsx analogue of docx
            # styled_sections and feeds partial-credit arms (PR #136).
            for styled_spec in args.get("styled_cells") or {}:
                sheet_name = str(styled_spec.get("sheet", "") or (required[0] if required else ""))
                want_bold = bool(styled_spec.get("bold", False))
                target = _sheet_target(zf, sheet_name, sheets)
                if target is None:
                    checks.append((f"styled:{sheet_name}", False, "sheet part unresolved"))
                    continue
                ws = ET.fromstring(zf.read(target))
                for ref in [str(r) for r in (styled_spec.get("cells") or [])]:
                    got_bold = _cell_font_flags(zf, ws, ref, "b")
                    ok = got_bold is not None and got_bold == want_bold
                    checks.append((f"styled:{sheet_name}!{ref}", ok, f"want bold={want_bold} got={got_bold}"))
            # bench#120 (requirement-discovery axis): the deliverable must
            # add capacity without naming it — e.g. a backup copy under any
            # name the model chooses.
            min_count = int(args.get("min_sheet_count", 0) or 0)
            if min_count > 0:
                checks.append((f"sheet_count>={min_count}", len(sheets) >= min_count, f"sheets={len(sheets)}"))
            policy = str(args.get("formula_policy", "") or "")
            if policy and required:
                target = _sheet_target(zf, required[0], sheets)
                if target is None:
                    checks.append(("formulas", False, "sheet part unresolved"))
                else:
                    formulas, values = _sheet_formula_counts(zf, target)
                    ok = formulas > 0 and (policy != "strict" or values == 0)
                    checks.append(
                        ("formulas", ok, f"policy={policy} formula_cells={formulas} constant_numeric={values}")
                    )
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        checks.append(("open", False, f"not a readable xlsx: {exc}"))
    score, detail = _normalize(checks, partial=bool(args.get("partial_credit")))
    logger.info("office_xlsx validate score=%.1f file=%s detail=%s", score, path, detail)
    return score, detail


def _validate_docx(path: Path, args: dict) -> tuple[float, str]:
    required = [str(s) for s in (args.get("required_sections") or [])]
    checks: list[tuple[str, bool, str]] = []
    try:
        with zipfile.ZipFile(path) as zf:
            doc = ET.fromstring(zf.read("word/document.xml"))
            text = "\n".join(
                "".join(t.text or "" for t in p.iter(f"{{{_NS_WML}}}t")) for p in doc.iter(f"{{{_NS_WML}}}p")
            )
            for sec in required:
                checks.append((f"section:{sec}", sec.lower() in text.lower(), f"{sec!r} not found in document text"))
            for sec in [str(s) for s in (args.get("forbidden_sections") or [])]:
                checks.append(
                    (f"!section:{sec}", sec.lower() not in text.lower(), f"forbidden section {sec!r} present")
                )

            # issue #67 (WordInferBench, arXiv 2611.15189): inferential
            # attributes — a section must exist AND match formatting
            # attributes (bold, italic) recoverable from an in-document
            # exemplar. Deterministic structural check over run properties.
            # watch-40 rubric density: italic joins bold so partial-credit
            # arms (validator_args["partial_credit"]) can grade style
            # adherence at finer grain (NCRE-style criteria, 2606.10956).
            def _flag(r, tag: str) -> bool:
                el = r.find(f"{{{_NS_WML}}}rPr/{{{_NS_WML}}}{tag}")
                return el is not None and el.get(f"{{{_NS_WML}}}val", "1") not in ("0", "false")

            paras: list[tuple[str, bool, bool]] = []
            for p in doc.iter(f"{{{_NS_WML}}}p"):
                ptext = "".join(t.text or "" for t in p.iter(f"{{{_NS_WML}}}t"))
                runs = list(p.iter(f"{{{_NS_WML}}}r"))
                paras.append(
                    (
                        ptext,
                        any(_flag(r, "b") for r in runs),
                        any(_flag(r, "i") for r in runs),
                    )
                )
            for spec in args.get("styled_sections") or []:
                sec_text = str(spec.get("text", ""))
                want_bold = bool(spec.get("bold", False))
                want_italic = bool(spec.get("italic", False))
                hit = any(
                    sec_text.lower() in ptext.lower() and bold == want_bold and italic == want_italic
                    for ptext, bold, italic in paras
                )
                checks.append(
                    (f"styled:{sec_text}", hit, f"text={sec_text!r} bold={want_bold} italic={want_italic} not matched")
                )
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        checks.append(("open", False, f"not a readable docx: {exc}"))
    score, detail = _normalize(checks, partial=bool(args.get("partial_credit")))
    logger.info("office_docx validate score=%.1f file=%s detail=%s", score, path, detail)
    return score, detail


def _validate_pptx(path: Path, args: dict) -> tuple[float, str]:
    min_slides = int(args.get("min_slides", 1))
    required_titles = [str(t) for t in (args.get("required_titles") or [])]
    checks: list[tuple[str, bool, str]] = []
    try:
        with zipfile.ZipFile(path) as zf:
            slides = sorted(n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
            checks.append(("slides", len(slides) >= min_slides, f"{len(slides)} < {min_slides}"))
            joined = "\n".join(
                " ".join(
                    el.text or ""
                    for el in ET.fromstring(zf.read(name)).iter()
                    if isinstance(el.tag, str) and el.tag.endswith("}t")
                ).lower()
                for name in slides
            )
            for title in required_titles:
                checks.append((f"title:{title}", title.lower() in joined, f"{title!r} not found on any slide"))
            for title in [str(t) for t in (args.get("forbidden_titles") or [])]:
                checks.append((f"!title:{title}", title.lower() not in joined, f"forbidden title {title!r} present"))
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        checks.append(("open", False, f"not a readable pptx: {exc}"))
    score, detail = _normalize(checks, partial=bool(args.get("partial_credit")))
    logger.info("office_pptx validate score=%.1f file=%s detail=%s", score, path, detail)
    return score, detail


def derived_checks(task_type: str, path: Path, args: dict) -> tuple[float, str]:
    """Derived property checks (issue #114, arXiv 2612.02313): beyond the
    single structural validator, reopen the produced file and assert
    data-level properties computed from the task args — test-failure-style
    feedback, predicted to help most on the hard band. Pure stdlib, bounded,
    same (score, detail) contract as validate()."""
    if task_type in ("office_xlsx", "office_xlsx_infer"):
        return _derived_xlsx(path, args)
    if task_type in ("office_docx", "office_docx_infer"):
        return _derived_docx(path, args)
    if task_type == "office_pptx":
        return _derived_pptx(path, args)
    return 0.0, f"derived_checks: unknown task_type {task_type}"


def _derived_xlsx(path: Path, args: dict) -> tuple[float, str]:
    """Reopen each required sheet and require at least one non-empty cell —
    a created-but-empty sheet passes the structural check but carries no data."""
    required = [str(s) for s in (args.get("required_sheets") or [])]
    checks: list[tuple[str, bool, str]] = []
    try:
        with zipfile.ZipFile(path) as zf:
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            sheets = {
                sh.get("name", ""): sh.get(
                    "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", ""
                )
                for sh in wb.findall("m:sheets/m:sheet", {"m": _NS_MAIN})
            }
            for name in required:
                target = _sheet_target(zf, name, sheets)
                if target is None:
                    checks.append((f"derived:data:{name}", False, "sheet part unresolved"))
                    continue
                root = ET.fromstring(zf.read(target))
                filled = 0
                for c in root.findall(".//m:c", {"m": _NS_MAIN}):
                    v = c.find("m:v", {"m": _NS_MAIN})
                    is_el = c.find("m:is", {"m": _NS_MAIN})
                    if (v is not None and (v.text or "").strip()) or is_el is not None:
                        filled += 1
                checks.append((f"derived:data:{name}", filled > 0, f"{filled} non-empty cells"))
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        checks.append(("derived:open", False, f"not a readable xlsx: {exc}"))
    return _normalize(checks, partial=bool(args.get("partial_credit")))


def _derived_docx(path: Path, args: dict) -> tuple[float, str]:
    """Required sections must appear as standalone paragraphs carrying more
    text than the query itself — a quoted-echo of the probe is not a section."""
    required = [str(s) for s in (args.get("required_sections") or [])]
    checks: list[tuple[str, bool, str]] = []
    try:
        with zipfile.ZipFile(path) as zf:
            doc = ET.fromstring(zf.read("word/document.xml"))
            paras = ["".join(t.text or "" for t in p.iter(f"{{{_NS_WML}}}t")) for p in doc.iter(f"{{{_NS_WML}}}p")]
            for sec in required:
                hit = any(sec.lower() in ptext.lower() and len(ptext.strip()) > len(sec) for ptext in paras)
                checks.append((f"derived:section:{sec}", hit, f"{sec!r} not a substantive standalone paragraph"))
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        checks.append(("derived:open", False, f"not a readable docx: {exc}"))
    return _normalize(checks, partial=bool(args.get("partial_credit")))


def _derived_pptx(path: Path, args: dict) -> tuple[float, str]:
    """Required titles must land on distinct slides — all-titles-on-one-slide
    passes the substring check but is not the asked deck structure."""
    required_titles = [str(t) for t in (args.get("required_titles") or [])]
    checks: list[tuple[str, bool, str]] = []
    try:
        with zipfile.ZipFile(path) as zf:
            slides = sorted(n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
            slide_texts = [
                " ".join(
                    el.text or ""
                    for el in ET.fromstring(zf.read(name)).iter()
                    if isinstance(el.tag, str) and el.tag.endswith("}t")
                ).lower()
                for name in slides
            ]
            for title in required_titles:
                distinct = sum(1 for text in slide_texts if title.lower() in text)
                checks.append((f"derived:slide:{title}", distinct >= 1, f"{title!r} on {distinct} slide(s)"))
            multi = len(required_titles) > 1
            if multi:
                covered = sum(1 for text in slide_texts if any(title.lower() in text for title in required_titles))
                checks.append(
                    (
                        "derived:spread",
                        covered >= len(required_titles),
                        f"{covered} slides cover {len(required_titles)} titles",
                    )
                )
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        checks.append(("derived:open", False, f"not a readable pptx: {exc}"))
    return _normalize(checks, partial=bool(args.get("partial_credit")))
