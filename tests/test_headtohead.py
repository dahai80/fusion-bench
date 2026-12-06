"""Tests for the weekly head-to-head harness (issue #91)."""

import json

import pytest

from fusion_bench.headtohead import runner as hh


@pytest.fixture
def subset(tmp_path):
    rows = {
        "django__django-100": {
            "org": "django",
            "repo": "django",
            "instance_id": "django__django-100",
            "title": "t",
            "body": "b",
        },
        "sympy__sympy-200": {
            "org": "sympy",
            "repo": "sympy",
            "instance_id": "sympy__sympy-200",
            "title": "t2",
            "body": "b2",
        },
    }
    subset = {
        "subset_id": "swebench-lite-50",
        "instances": [
            {"instance_id": "django__django-100", "lang": "python", "repo": "django__django", "source_file": "x.jsonl"},
            {"instance_id": "sympy__sympy-200", "lang": "python", "repo": "sympy__sympy", "source_file": "x.jsonl"},
        ],
    }
    return subset, rows


class TestRunAgent:
    def test_collects_git_diff_from_agent_edits(self, tmp_path):
        pristine = tmp_path / "pristine"
        workspace = tmp_path / "workspace"
        for d in (pristine, workspace):
            d.mkdir()
        (pristine / "f.txt").write_text("one\n")
        (workspace / "f.txt").write_text("two\n")
        patch, duration = hh.run_agent(["true"], {}, workspace, "prompt")
        assert "-one" in patch and "+two" in patch
        assert duration >= 0

    def test_fail_loud_on_nonzero_exit(self, tmp_path):
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        with pytest.raises(RuntimeError, match="exited 1"):
            hh.run_agent(["false"], {}, workspace, "prompt")

    def test_fail_loud_on_empty_diff(self, tmp_path):
        pristine = tmp_path / "pristine"
        workspace = tmp_path / "workspace"
        for d in (pristine, workspace):
            d.mkdir()
        (pristine / "f.txt").write_text("same\n")
        (workspace / "f.txt").write_text("same\n")
        with pytest.raises(RuntimeError, match="no edits"):
            hh.run_agent(["true"], {}, workspace, "prompt")


class TestGenerateArmPatches:
    def test_writes_patch_records_and_survives_failures(self, tmp_path, subset, monkeypatch):
        # generate_arm_patches resolves arms via the sibling fusion-eval
        # project (not on PyPI, absent in CI) — skip rather than fail.
        pytest.importorskip("fusion_eval")
        subset_dict, rows = subset
        calls = []

        def fake_run_agent(cmd, env_over, workspace, prompt, timeout_s=hh.AGENT_TIMEOUT_S):
            calls.append(1)
            if len(calls) == 1:
                (workspace / "fix.py").write_text("fixed\n")
                return "PATCHDATA", 1.5
            raise RuntimeError("agent exploded")

        def fake_ws(self, row):
            base = tmp_path / row["instance_id"]
            (base / "pristine").mkdir(parents=True, exist_ok=True)
            ws = base / "workspace"
            ws.mkdir(parents=True, exist_ok=True)
            return base / "pristine", ws

        monkeypatch.setattr(hh.AgenticGenerator, "_workspace", fake_ws)
        patch_file = hh.generate_arm_patches("cc", subset_dict, tmp_path, rows, tmp_path, run_agent_fn=fake_run_agent)
        lines = [json.loads(line) for line in patch_file.read_text().strip().splitlines()]
        assert lines[0]["patch"] == "PATCHDATA"
        assert lines[0]["duration_s"] == 1.5
        assert lines[1]["patch"] == ""
        assert "agent exploded" in lines[1]["error"]


class TestBuildReport:
    def test_totals_win_rate_and_provenance(self, tmp_path, subset):
        subset_dict, _ = subset
        manifest = tmp_path / "manifest.json"
        manifest.write_text("{}")
        results = {
            "cc": {"django__django-100": True, "sympy__sympy-200": False},
            "fc-glm": {"django__django-100": True, "sympy__sympy-200": True},
        }
        report = hh.build_report(49, ["cc", "fc-glm"], subset_dict, manifest, results)
        assert report["week"] == 49
        assert report["totals"]["cc"]["resolved"] == 1
        assert report["totals"]["fc-glm"]["resolved"] == 2
        # django tie -> no winner; sympy fc-glm sole resolver -> winner
        assert report["totals"]["fc-glm"]["win_rate"] == 0.5
        assert report["totals"]["cc"]["win_rate"] == 0.0
        assert report["task_provenance"]["manifest_sha256"]
        winners = [t["winner"] for t in report["per_task"]]
        assert winners == [None, "fc-glm"]


class TestFairnessAssertions:
    def test_build_report_rejects_diverged_instance_sets(self, subset):
        subset_dict, _ = subset
        with pytest.raises(RuntimeError, match="diverged"):
            hh.build_report(
                49,
                ["cc", "fc-glm"],
                subset_dict,
                None,
                {
                    "cc": {"django__django-100": True, "sympy__sympy-200": False},
                    "fc-glm": {"django__django-100": True},
                },
            )

    def test_patch_records_carry_fairness_provenance(self, tmp_path, subset, monkeypatch):
        pytest.importorskip("fusion_eval")
        subset_dict, rows = subset

        def fake_run_agent(cmd, env_over, workspace, prompt, timeout_s=hh.AGENT_TIMEOUT_S):
            (workspace / "fix.py").write_text("fixed\n")
            return "PATCHDATA", 0.5

        def fake_ws(self, row):
            base = tmp_path / row["instance_id"]
            (base / "pristine").mkdir(parents=True, exist_ok=True)
            ws = base / "workspace"
            ws.mkdir(parents=True, exist_ok=True)
            return base / "pristine", ws

        monkeypatch.setattr(hh.AgenticGenerator, "_workspace", fake_ws)
        patch_file = hh.generate_arm_patches("cc", subset_dict, tmp_path, rows, tmp_path, run_agent_fn=fake_run_agent)
        recs = [json.loads(line) for line in patch_file.read_text().strip().splitlines()]
        assert all(r["prompt_sha256"] for r in recs)
        assert all(r["retries"] == 0 for r in recs)
        # Issue #91 review: a produced patch is not an accepted result —
        # acceptance is only set from the evaluator verdict (mark_accepted).
        assert [r["patch_produced"] for r in recs] == [True, True]
        assert [r["accepted"] for r in recs] == [None, None]

    def test_mark_accepted_sets_verdict_only(self, tmp_path):
        from fusion_bench.headtohead.runner import mark_accepted

        patch_file = tmp_path / "model-patches.jsonl"
        rows = [
            {"instance_id": "a__b-1", "patch": "x", "patch_produced": True, "accepted": None},
            {"instance_id": "a__b-2", "patch": "", "patch_produced": False, "accepted": None},
        ]
        patch_file.write_text("".join(json.dumps(r) + "\n" for r in rows))
        mark_accepted(patch_file, {"a__b-1": True, "a__b-2": False})
        recs = [json.loads(line) for line in patch_file.read_text().strip().splitlines()]
        assert [r["accepted"] for r in recs] == [True, False]
        assert [r["patch_produced"] for r in recs] == [True, False]

    def test_ovo_lab_external_fixture_round_trip(self, tmp_path):
        from pathlib import Path
        from fusion_bench.headtohead.runner import mark_accepted

        fixture_src = (
            Path(__file__).resolve().parent.parent
            / "benchmarks"
            / "testsets"
            / "ovo_lab_unaccepted_patch_sample.jsonl"
        )
        assert fixture_src.is_file()

        # Before evaluator verdict, every row keeps accepted=None even when patch_produced=True.
        initial = [json.loads(line) for line in fixture_src.read_text(encoding="utf-8").strip().splitlines()]
        assert len(initial) == 3
        assert [r["patch_produced"] for r in initial] == [True, True, False]
        assert [r["accepted"] for r in initial] == [None, None, None]
        assert all(bool(r["patch"]) == r["patch_produced"] for r in initial)

        # Round-trip through mark_accepted preserves patch_produced and external provenance fields.
        work_copy = tmp_path / fixture_src.name
        work_copy.write_text(fixture_src.read_text(encoding="utf-8"), encoding="utf-8")
        mark_accepted(
            work_copy,
            {
                "ovo-synthetic__patch-accepted-001": True,
                "ovo-synthetic__patch-rejected-002": False,
            },
        )
        after = [json.loads(line) for line in work_copy.read_text(encoding="utf-8").strip().splitlines()]
        assert [r["accepted"] for r in after] == [True, False, False]
        assert [r["patch_produced"] for r in after] == [True, True, False]
        assert all(r["generator"] == "ovo-lab/verifier-conformance" for r in after)
        assert all(r["ovo_schema"] == "ovo.proof-bundle/1" for r in after)


class TestWeeklySlice:
    def test_deterministic_rotation(self):
        from fusion_bench.headtohead.runner import weekly_slice

        pool = [{"instance_id": f"repo__pkg-{i:02d}"} for i in range(50)]
        w49 = weekly_slice(pool, 49, 10)
        assert len(w49) == 10
        assert w49 == weekly_slice(pool, 49, 10)
        w50 = weekly_slice(pool, 50, 10)
        assert [r["instance_id"] for r in w49] != [r["instance_id"] for r in w50]

    def test_limit_zero_returns_full_pool(self):
        from fusion_bench.headtohead.runner import weekly_slice

        pool = [{"instance_id": f"r-{i}"} for i in range(6)]
        assert len(weekly_slice(pool, 49, 0)) == 6

    def test_window_wraps_pool(self):
        from fusion_bench.headtohead.runner import weekly_slice

        pool = [{"instance_id": f"r-{i}"} for i in range(12)]
        picked = weekly_slice(pool, 5, 10)
        assert len(picked) == 10
        assert len({r["instance_id"] for r in picked}) == 10
