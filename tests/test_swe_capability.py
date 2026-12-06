"""SWE capability tests (issue #74). Deterministic, no live services or docker."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import fusion_bench.swe_capability.runner as runner_module
from fusion_bench.swe_capability import (
    MIN_EPISODES,
    SUBSET_SEED,
    select_subset,
)
from fusion_bench.swe_capability.report import build_report, render_markdown, verify_report, write_report
from fusion_bench.swe_capability.runner import (
    generate_patches,
    harness_repo,
    parse_instance_id,
    revise_patches,
    run_episodes,
)
from fusion_bench.swe_capability.subset import allocate

LANGS = ("go", "java", "rust")


def _write_source(tmp_path, lang, repo, n):
    path = tmp_path / f"{lang}__{repo}_dataset.jsonl"
    with open(path, "w", encoding="utf-8") as fh:
        for i in range(n):
            fh.write(json.dumps({"instance_id": f"{repo}-{i}", "repo": repo, "base": "abc", "fix_patch": "x"}) + "\n")
    return path


def _source_files(tmp_path, counts):
    files = []
    for lang, per_repo in counts.items():
        for repo, n in per_repo.items():
            path = _write_source(tmp_path, lang, repo, n)
            import hashlib

            files.append(
                {
                    "lang": lang,
                    "source_path": f"{lang}/{repo}_dataset.jsonl",
                    "file": path.name,
                    "size": path.stat().st_size,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "path": str(path),
                }
            )
    return files


class TestSubset:
    def test_deterministic_selection(self, tmp_path):
        files = _source_files(tmp_path, {"go": {"a": 12}, "rust": {"b": 30}})
        first = select_subset(files, size=20, seed=SUBSET_SEED)
        second = select_subset(files, size=20, seed=SUBSET_SEED)
        assert first == second
        assert len(first["instances"]) == 20
        ids = [i["instance_id"] for i in first["instances"]]
        assert ids == sorted(ids)

    def test_seed_changes_selection(self, tmp_path):
        files = _source_files(tmp_path, {"rust": {"b": 30}})
        a = select_subset(files, size=10, seed=1)
        b = select_subset(files, size=10, seed=2)
        assert [i["instance_id"] for i in a["instances"]] != [i["instance_id"] for i in b["instances"]]

    def test_sha256_drift_fails_loud(self, tmp_path):
        files = _source_files(tmp_path, {"go": {"a": 5}})
        files[0]["sha256"] = "0" * 64
        with pytest.raises(ValueError, match="drift"):
            select_subset(files, size=3)

    def test_missing_source_fails_loud(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            select_subset([{"lang": "go", "file": "x.jsonl", "path": str(tmp_path / "nope.jsonl")}])

    def test_allocation_largest_remainder(self):
        alloc = allocate({"go": 31, "java": 48, "rust": 107}, 100)
        assert sum(alloc.values()) == 100
        assert alloc == {"go": 17, "java": 26, "rust": 57}

    def test_allocation_floors_at_one(self):
        alloc = allocate({"go": 1, "rust": 999}, 5)
        assert alloc["go"] == 1
        assert sum(alloc.values()) == 5


class TestReport:
    def test_insufficient_below_floor(self):
        report = build_report(
            [{"lang": "go", "resolved": True} for _ in range(MIN_EPISODES - 1)],
            {"model": "m"},
        )
        rate = report["metrics"]["resolved_rate"]
        assert rate["value"] is None
        assert rate["sufficient"] is False
        assert rate["num"] == MIN_EPISODES - 1
        assert "insufficient" in render_markdown(report)

    def test_publishes_above_floor(self):
        episodes = [{"lang": "go", "resolved": True} for _ in range(4)]
        episodes += [{"lang": "rust", "resolved": False}]
        report = build_report(episodes, {"model": "m"})
        rate = report["metrics"]["resolved_rate"]
        assert rate["value"] == pytest.approx(0.8)
        assert rate["num"] == 4 and rate["den"] == 5

    def test_verify_pass_and_drift(self):
        episodes = [{"lang": "go", "resolved": True} for _ in range(5)]
        report = build_report(episodes, {"model": "m"})
        ok, drifts = verify_report(episodes, report)
        assert ok and not drifts
        report["metrics"]["resolved_rate"]["num"] = 3
        ok, drifts = verify_report(episodes, report)
        assert not ok and drifts

    def test_write_report(self, tmp_path):
        report = build_report([{"lang": "go", "resolved": True}] * MIN_EPISODES, {"model": "m"})
        write_report(report, tmp_path)
        assert (tmp_path / "swe-capability-report.json").exists()
        assert (tmp_path / "swe-capability-report.md").exists()

    def test_config_block_records_model_and_harness(self):
        report = build_report([], {"model": "qwen3.8-27b", "subset_id": "msw-v1"})
        assert report["config"]["model"] == "qwen3.8-27b"
        assert "multi-swe-bench/multi-swe-bench" in report["config"]["harness"]


@pytest.fixture(autouse=True)
def _skip_preflight_for_stub_harness(request, monkeypatch):
    # Orchestration tests drive run_episodes against stub harness trees that
    # are not real multi_swe_bench checkouts; preflight itself has its own
    # tests below against real minimal trees.
    if request.cls is TestPreflightHarnessImport:
        return
    monkeypatch.setattr(runner_module, "preflight_harness_import", lambda repo: None)


class TestPreflightHarnessImport:
    def _make_tree(self, tmp_path, broken: bool):
        pkg = tmp_path / "h" / "multi_swe_bench" / "harness" / "repos" / "python"
        pkg.mkdir(parents=True)
        (tmp_path / "h" / "multi_swe_bench" / "__init__.py").write_text("")
        (tmp_path / "h" / "multi_swe_bench" / "harness" / "__init__.py").write_text("")
        (tmp_path / "h" / "multi_swe_bench" / "harness" / "repos" / "__init__.py").write_text("")
        if broken:
            (pkg / "__init__.py").write_text("from . import qiskit\n")
        else:
            (pkg / "__init__.py").write_text("")
        return tmp_path / "h"

    def test_good_tree_passes(self, tmp_path):
        runner_module.preflight_harness_import(self._make_tree(tmp_path, broken=False))

    def test_broken_tree_fails_loud_with_remediation(self, tmp_path):
        with pytest.raises(RuntimeError, match="Remediation"):
            runner_module.preflight_harness_import(self._make_tree(tmp_path, broken=True))


class TestRunner:
    def test_harness_missing_fails_loud(self, tmp_path, monkeypatch):
        monkeypatch.setenv("FUSION_MSW_HARNESS", str(tmp_path))
        with pytest.raises(FileNotFoundError, match="FUSION_MSW_HARNESS"):
            harness_repo()

    def test_harness_env_unset_fails_loud(self, monkeypatch):
        monkeypatch.delenv("FUSION_MSW_HARNESS", raising=False)
        with pytest.raises(FileNotFoundError, match="official Multi-SWE-bench harness"):
            harness_repo()

    def test_harness_valid_checkout_accepted(self, tmp_path, monkeypatch):
        (tmp_path / "multi_swe_bench" / "harness").mkdir(parents=True)
        monkeypatch.setenv("FUSION_MSW_HARNESS", str(tmp_path))
        assert harness_repo() == tmp_path

    def test_parse_instance_id(self):
        assert parse_instance_id("grpc__grpc-go-2371") == ("grpc", "grpc-go", 2371)
        assert parse_instance_id("zeromicro__go-zero-2787") == ("zeromicro", "go-zero", 2787)
        with pytest.raises(ValueError, match="does not match"):
            parse_instance_id("no-org-format-12")

    def _stub_harness(self, tmp_path, resolved_numbers, drop_all=False):
        """Fake upstream checkout whose run_evaluation writes a final_report from the config."""
        pkg = tmp_path / "multi_swe_bench" / "harness"
        pkg.mkdir(parents=True)
        (tmp_path / "multi_swe_bench" / "__init__.py").write_text("")
        (pkg / "__init__.py").write_text("")
        (pkg / "run_evaluation.py").write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "cfg = json.loads(Path(sys.argv[sys.argv.index('--config') + 1]).read_text())\n"
            "patches = [json.loads(l) for l in open(cfg['patch_files'][0]) if l.strip()]\n"
            "ids = [] if " + repr(drop_all) + " else [f\"{p['org']}/{p['repo']}:pr-{p['number']}\" for p in patches]\n"
            "resolved = [i for p, i in zip(patches, ids) if p['number'] in " + repr(set(resolved_numbers)) + "]\n"
            "report = {'total_instances': len(ids), 'submitted_ids': ids, 'resolved_ids': resolved,\n"
            "          'unresolved_ids': [i for i in ids if i not in resolved], 'error_ids': [],\n"
            "          'incomplete_ids': [], 'empty_patch_ids': [], 'completed_ids': ids,\n"
            "          'submitted_instances': len(ids), 'completed_instances': len(ids),\n"
            "          'incomplete_instances': 0, 'resolved_instances': len(resolved),\n"
            "          'unresolved_instances': len(ids) - len(resolved), 'empty_patch_instances': 0,\n"
            "          'error_instances': 0}\n"
            "out = Path(cfg['output_dir']); out.mkdir(parents=True, exist_ok=True)\n"
            "(out / 'final_report.json').write_text(json.dumps(report))\n"
        )
        return tmp_path

    def _subset_doc(self, tmp_path):
        return json.loads((tmp_path / "subset.json").read_text(encoding="utf-8"))

    def test_two_stage_run_maps_verdicts(self, tmp_path, monkeypatch):
        monkeypatch.setattr(runner_module, "require_docker", lambda: "stub")
        harness = self._stub_harness(tmp_path / "harness-checkout", resolved_numbers={2371})
        src = tmp_path / "src"
        src.mkdir()
        (src / "go__grpc__grpc-go_dataset.jsonl").write_text(
            json.dumps(
                {
                    "instance_id": "grpc__grpc-go-2371",
                    "org": "grpc",
                    "repo": "grpc-go",
                    "number": 2371,
                    "title": "bug",
                    "body": "fix me",
                    "fix_patch": "x",
                }
            )
            + "\n"
        )
        subset = {
            "subset_id": "t",
            "seed": 1,
            "target_size": 1,
            "instances": [
                {
                    "instance_id": "grpc__grpc-go-2371",
                    "lang": "go",
                    "repo": "grpc-go",
                    "source_file": "go__grpc__grpc-go_dataset.jsonl",
                }
            ],
            "sources": [{"file": "go__grpc__grpc-go_dataset.jsonl"}],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))
        gen_prompts = []

        def fake_generate(prompt, row):
            gen_prompts.append(prompt)
            return "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-x\n+y\n"

        out = tmp_path / "episodes.jsonl"
        rows = run_episodes(
            subset_path,
            "test-model",
            out,
            sources_dir=src,
            workdir=tmp_path / "wd",
            harness_dir=harness,
            generate_fn=fake_generate,
        )
        assert len(rows) == 1 and rows[0]["resolved"] is True and rows[0]["model"] == "test-model"
        assert "fix me" in gen_prompts[0]
        patch_row = json.loads((tmp_path / "wd" / "patches" / "model-patches.jsonl").read_text().splitlines()[0])
        assert (
            patch_row == {"org": "grpc", "repo": "grpc-go", "number": 2371, "fix_patch": patch_row["fix_patch"]}
            or patch_row["org"] == "grpc"
        )
        assert patch_row["number"] == 2371

    def _ledger_subset(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir(exist_ok=True)
        (src / "go__a__b_dataset.jsonl").write_text(
            json.dumps({"instance_id": "a__b-9", "title": "t", "body": "b"}) + "\n"
        )
        subset = {
            "instances": [{"instance_id": "a__b-9", "lang": "go", "repo": "b"}],
            "sources": [{"file": "go__a__b_dataset.jsonl"}],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))
        return subset_path, src

    def test_usage_ledger_attaches_token_counts(self, tmp_path, monkeypatch):
        monkeypatch.setattr(runner_module, "require_docker", lambda: "stub")
        monkeypatch.setattr(runner_module, "_preclone_repos", lambda repos_dir, subset: [])
        harness = self._stub_harness(tmp_path, resolved_numbers={9})
        subset_path, src = self._ledger_subset(tmp_path)
        ledger = tmp_path / "generation-usage.jsonl"
        ledger.write_text(json.dumps({"instance_id": "a__b-9", "tokens_in": 120, "tokens_out": 30}) + "\n")
        rows = run_episodes(
            subset_path,
            "m",
            tmp_path / "out.jsonl",
            sources_dir=src,
            workdir=tmp_path / "wd",
            harness_dir=harness,
            generate_fn=lambda p, row: "diff",
            usage_ledger=ledger,
        )
        assert rows[0]["tokens_in"] == 120 and rows[0]["tokens_out"] == 30

    def test_usage_ledger_missing_record_fails_loud(self, tmp_path, monkeypatch):
        monkeypatch.setattr(runner_module, "require_docker", lambda: "stub")
        monkeypatch.setattr(runner_module, "_preclone_repos", lambda repos_dir, subset: [])
        harness = self._stub_harness(tmp_path, resolved_numbers={9})
        subset_path, src = self._ledger_subset(tmp_path)
        ledger = tmp_path / "generation-usage.jsonl"
        ledger.write_text(json.dumps({"instance_id": "other__c-1", "tokens_in": 1, "tokens_out": 1}) + "\n")
        with pytest.raises(RuntimeError, match="no token usage record"):
            run_episodes(
                subset_path,
                "m",
                tmp_path / "out.jsonl",
                sources_dir=src,
                workdir=tmp_path / "wd",
                harness_dir=harness,
                generate_fn=lambda p, row: "diff",
                usage_ledger=ledger,
            )

    def test_unsubmitted_instance_fails_loud(self, tmp_path, monkeypatch):
        monkeypatch.setattr(runner_module, "require_docker", lambda: "stub")
        monkeypatch.setattr(runner_module, "_preclone_repos", lambda repos_dir, subset: [])
        harness = self._stub_harness(tmp_path, resolved_numbers=set(), drop_all=True)
        src = tmp_path / "src"
        src.mkdir()
        (src / "go__a__b_dataset.jsonl").write_text(
            json.dumps({"instance_id": "a__b-9", "title": "t", "body": "b"}) + "\n"
        )
        subset = {
            "instances": [{"instance_id": "a__b-9", "lang": "go", "repo": "b"}],
            "sources": [{"file": "go__a__b_dataset.jsonl"}],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))
        with pytest.raises(RuntimeError, match="missing from upstream final_report"):
            run_episodes(
                subset_path,
                "m",
                tmp_path / "out.jsonl",
                sources_dir=src,
                workdir=tmp_path / "wd",
                harness_dir=harness,
                generate_fn=lambda p, row: "diff",
            )

    def test_sources_required(self, tmp_path):
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps({"instances": [], "sources": []}))
        with pytest.raises(ValueError, match="sources_dir is required"):
            run_episodes(subset_path, "m", tmp_path / "out.jsonl")

    def test_generate_patches_writes_upstream_format(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "go__a__b_dataset.jsonl").write_text(
            json.dumps({"instance_id": "a__b-9", "title": "t", "body": "b"}) + "\n"
        )
        subset = {
            "instances": [{"instance_id": "a__b-9", "lang": "go", "repo": "b"}],
            "sources": [{"file": "go__a__b_dataset.jsonl"}],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))
        patches, failed = generate_patches(
            subset_path, src, tmp_path / "p.jsonl", "m", generate_fn=lambda p, row: "diff --git a/x"
        )
        assert patches == [{"org": "a", "repo": "b", "number": 9, "fix_patch": "diff --git a/x"}]
        assert failed == []

    def test_generate_patches_records_model_failure_and_continues(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "go__a__b_dataset.jsonl").write_text(
            json.dumps({"instance_id": "a__b-9", "title": "t", "body": "b"}) + "\n"
        )
        subset = {
            "instances": [{"instance_id": "a__b-9", "lang": "go", "repo": "b"}],
            "sources": [{"file": "go__a__b_dataset.jsonl"}],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))

        def failing_gen(prompt, row):
            raise RuntimeError("agent produced no file edits for a__b-9")

        patches, failed = generate_patches(subset_path, src, tmp_path / "p.jsonl", "m", generate_fn=failing_gen)
        assert patches == []
        assert failed == ["a__b-9"]

    def test_generate_patches_parallel_preserves_subset_order(self, tmp_path):
        import time

        src = tmp_path / "src"
        src.mkdir()
        ids = [f"a__b-{i}" for i in range(1, 6)]
        with open(src / "go__a__b_dataset.jsonl", "w") as fh:
            for i in ids:
                fh.write(json.dumps({"instance_id": i, "title": "t", "body": "b"}) + "\n")
        subset = {
            "instances": [{"instance_id": i, "lang": "go", "repo": "b"} for i in ids],
            "sources": [{"file": "go__a__b_dataset.jsonl"}],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))

        def slow_gen(prompt, row):
            # Later instances finish first — output order must still follow
            # the subset order.
            time.sleep(0.05 * (6 - int(row["instance_id"].rsplit("-", 1)[1])))
            return f"diff --git a/x {row['instance_id']}"

        patches, failed = generate_patches(
            subset_path, src, tmp_path / "p.jsonl", "m", generate_fn=slow_gen, max_workers=4
        )
        assert [p["number"] for p in patches] == [1, 2, 3, 4, 5]
        assert failed == []

    def test_generate_missing_row_fails_loud(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "go__a__b_dataset.jsonl").write_text("")
        subset = {
            "instances": [{"instance_id": "a__b-9", "lang": "go", "repo": "b"}],
            "sources": [{"file": "go__a__b_dataset.jsonl"}],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))
        with pytest.raises(ValueError, match="drift"):
            generate_patches(subset_path, src, tmp_path / "p.jsonl", "m", generate_fn=lambda p, row: "d")

    def test_preclone_repos_skips_existing_and_builds_mirror_url(self, tmp_path, monkeypatch):
        from fusion_bench.swe_capability.runner import _preclone_repos

        subset = {"instances": [{"instance_id": "a__b-9", "lang": "go", "repo": "b"}]}
        repos = tmp_path / "repos"
        (repos / "a" / "b" / ".git").mkdir(parents=True)
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)

            # First call "clones" successfully for a missing repo.
            class R:
                returncode = 0
                stderr = ""

            return R()

        monkeypatch.setattr("fusion_bench.swe_capability.runner.subprocess.run", fake_run)
        cloned = _preclone_repos(repos, subset)
        assert cloned == []  # repo already present, no clone

        (repos / "a" / "b" / ".git").rmdir()
        cloned = _preclone_repos(repos, subset)
        assert cloned == ["a__b-9"]
        assert calls and calls[0][2] == "https://ghfast.top/https://github.com/a/b.git"

    def _rev_stub_harness(self, tmp_path, resolve_rev):
        """Stub harness: round-1 (model-patches.jsonl) never resolves; the
        revision eval (model-patches-rev1.jsonl) resolves when resolve_rev."""
        pkg = tmp_path / "h" / "multi_swe_bench" / "harness"
        pkg.mkdir(parents=True)
        (tmp_path / "h" / "multi_swe_bench" / "__init__.py").write_text("")
        (pkg / "__init__.py").write_text("")
        (pkg / "run_evaluation.py").write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "cfg = json.loads(Path(sys.argv[sys.argv.index('--config') + 1]).read_text())\n"
            "patches = [json.loads(l) for l in open(cfg['patch_files'][0]) if l.strip()]\n"
            "ids = [f\"{p['org']}/{p['repo']}:pr-{p['number']}\" for p in patches]\n"
            f"resolved = ids if ('model-patches-rev1' in cfg['patch_files'][0] and {resolve_rev}) else []\n"
            "report = {'total_instances': len(ids), 'submitted_ids': ids, 'resolved_ids': resolved,\n"
            "          'unresolved_ids': [i for i in ids if i not in resolved], 'error_ids': [],\n"
            "          'incomplete_ids': [], 'empty_patch_ids': [], 'completed_ids': ids,\n"
            "          'submitted_instances': len(ids), 'completed_instances': len(ids),\n"
            "          'incomplete_instances': 0, 'resolved_instances': len(resolved),\n"
            "          'unresolved_instances': len(ids) - len(resolved), 'empty_patch_instances': 0,\n"
            "          'error_instances': 0}\n"
            "out = Path(cfg['output_dir']); out.mkdir(parents=True, exist_ok=True)\n"
            "(out / 'final_report.json').write_text(json.dumps(report))\n"
        )

    def _rev_dataset(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "go__a__b_dataset.jsonl").write_text(
            json.dumps({"instance_id": "a__b-9", "org": "a", "repo": "b", "number": 9, "title": "t", "body": "b"})
            + "\n"
        )
        subset = {
            "subset_id": "t",
            "seed": 1,
            "target_size": 1,
            "instances": [
                {"instance_id": "a__b-9", "lang": "go", "repo": "b", "source_file": "go__a__b_dataset.jsonl"}
            ],
            "sources": [{"file": "go__a__b_dataset.jsonl"}],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))
        return subset_path

    def test_revision_round_reevaluates_unresolved(self, tmp_path, monkeypatch):
        monkeypatch.setattr(runner_module, "require_docker", lambda: "stub")
        monkeypatch.setattr(runner_module, "_preclone_repos", lambda repos_dir, subset: [])
        self._rev_stub_harness(tmp_path, resolve_rev=True)
        subset_path = self._rev_dataset(tmp_path)
        prompts = []

        def fake_generate(prompt, row):
            prompts.append(prompt)
            return "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-x\n+y\n"

        rows = run_episodes(
            subset_path,
            "m",
            tmp_path / "ep.jsonl",
            sources_dir=tmp_path / "src",
            workdir=tmp_path / "wd",
            harness_dir=tmp_path / "h",
            generate_fn=fake_generate,
            revision_rounds=1,
        )
        assert len(prompts) == 2
        assert "Failure feedback" in prompts[1]
        assert "no failure artifacts" in prompts[1]
        assert rows[0]["resolved"] is True and rows[0]["revised"] is True
        assert (tmp_path / "wd" / "patches" / "model-patches-rev1.jsonl").exists()

    def test_revision_generation_failure_marks_row(self, tmp_path, monkeypatch):
        monkeypatch.setattr(runner_module, "require_docker", lambda: "stub")
        monkeypatch.setattr(runner_module, "_preclone_repos", lambda repos_dir, subset: [])
        self._rev_stub_harness(tmp_path, resolve_rev=True)
        subset_path = self._rev_dataset(tmp_path)
        calls = []

        def fake_generate(prompt, row):
            calls.append(1)
            if len(calls) > 1:
                return ""
            return "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-x\n+y\n"

        rows = run_episodes(
            subset_path,
            "m",
            tmp_path / "ep.jsonl",
            sources_dir=tmp_path / "src",
            workdir=tmp_path / "wd",
            harness_dir=tmp_path / "h",
            generate_fn=fake_generate,
            revision_rounds=1,
        )
        assert rows[0]["resolved"] is False and rows[0]["revision_failed"] is True
        assert not (tmp_path / "wd" / "patches" / "model-patches-rev1.jsonl").exists()

    def test_revision_zero_skips_second_eval(self, tmp_path, monkeypatch):
        monkeypatch.setattr(runner_module, "require_docker", lambda: "stub")
        monkeypatch.setattr(runner_module, "_preclone_repos", lambda repos_dir, subset: [])
        self._rev_stub_harness(tmp_path, resolve_rev=True)
        subset_path = self._rev_dataset(tmp_path)
        calls = []

        def fake_generate(prompt, row):
            calls.append(1)
            return "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-x\n+y\n"

        rows = run_episodes(
            subset_path,
            "m",
            tmp_path / "ep.jsonl",
            sources_dir=tmp_path / "src",
            workdir=tmp_path / "wd",
            harness_dir=tmp_path / "h",
            generate_fn=fake_generate,
        )
        assert len(calls) == 1
        assert rows[0]["resolved"] is False and "revised" not in rows[0]

    def test_failure_excerpt_collects_harness_evidence(self, tmp_path):
        inst_dir = tmp_path / "grpc" / "grpc-go" / "evals" / "pr-2371"
        inst_dir.mkdir(parents=True)
        (inst_dir / "report.json").write_text(
            json.dumps(
                {
                    "valid": False,
                    "error_msg": "After applying the fix patch, no test results were captured",
                    "fix_patch_result": {"failed_tests": ["t_a", "t_b"]},
                }
            )
        )
        (inst_dir / "fix-patch-run.log").write_text("error: corrupt patch at line 38\n")
        excerpt = runner_module._failure_excerpt(tmp_path, {"org": "grpc", "repo": "grpc-go", "number": 2371})
        assert "no test results were captured" in excerpt
        assert "t_a, t_b" in excerpt
        assert "corrupt patch at line 38" in excerpt

    def test_failure_excerpt_empty_dir_falls_back(self, tmp_path):
        excerpt = runner_module._failure_excerpt(tmp_path, {"org": "g", "repo": "r", "number": 1})
        assert "no failure artifacts" in excerpt

    def test_revise_patches_uses_generator(self, tmp_path):
        rows = {"a__b-9": {"instance_id": "a__b-9", "title": "t", "body": "b"}}
        patch = {"org": "a", "repo": "b", "number": 9, "fix_patch": "old-diff"}
        prompts = []

        def fake_generate(prompt, row):
            prompts.append(prompt)
            return "new-diff\n"

        revised, failed = revise_patches([patch], rows, tmp_path, "m", None, generate_fn=fake_generate)
        assert failed == set()
        assert revised == [{"org": "a", "repo": "b", "number": 9, "fix_patch": "new-diff\n"}]
        assert "old-diff" in prompts[0] and "Issue:" in prompts[0]

    def test_revise_patches_missing_row_fails_entry(self, tmp_path):
        revised, failed = revise_patches(
            [{"org": "a", "repo": "b", "number": 9, "fix_patch": "d"}], {}, tmp_path, "m", None
        )
        assert revised == [] and failed == {"a/b:pr-9"}


class TestAgenticGenerator:
    """#74 M1: agentic repo-context generator (tool loop, diff from file edits)."""

    def test_parse_action(self):
        from fusion_bench.swe_capability.agentic import _parse_action

        assert _parse_action('{"action": "finish"}') == {"action": "finish"}
        assert _parse_action('prose {"action": "read_file", "path": "a/b"} tail')["path"] == "a/b"
        # Concatenated actions: only the FIRST object counts.
        assert _parse_action('{"action": "finish"}{"action": "read_file"}')["action"] == "finish"
        with pytest.raises(RuntimeError, match="no JSON"):
            _parse_action("no json here")
        with pytest.raises(RuntimeError, match="no usable action"):
            _parse_action('{"kind": "finish"}')

    def test_safe_path_blocks_escape(self, tmp_path):
        from fusion_bench.swe_capability.agentic import _safe_path

        assert _safe_path(tmp_path, "src/a.go") == tmp_path / "src/a.go"
        with pytest.raises(RuntimeError, match="escapes"):
            _safe_path(tmp_path, "../x")
        with pytest.raises(RuntimeError, match="escapes"):
            _safe_path(tmp_path, "/etc/passwd")

    def test_git_diff_headers_rewritten(self, tmp_path):
        from fusion_bench.swe_capability.agentic import _git_diff

        pristine = tmp_path / "pristine"
        ws = tmp_path / "workspace"
        pristine.mkdir()
        ws.mkdir()
        (pristine / "f.txt").write_text("a\n")
        (ws / "f.txt").write_text("b\n")
        diff = _git_diff(pristine, ws)
        assert "--- a/f.txt" in diff
        assert "+++ b/f.txt" in diff

    def test_generate_loop_edits_and_diffs(self, tmp_path, monkeypatch):
        import fusion_bench.swe_capability.agentic as agentic

        row = {"instance_id": "x__y-1", "org": "x", "repo": "y", "base": "abc123"}
        # Tiny fake repo snapshot served through the tarball cache path.
        cache = tmp_path / "ws" / "cache"
        cache.mkdir(parents=True)
        tarball = cache / "x__y-abc123.tar.gz"
        import io
        import tarfile as _tf

        with _tf.open(tarball, "w:gz") as tar:
            data = b"def add(a, b):\n    return a - b\n"
            info = _tf.TarInfo("y-abc123/calc.py")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

        replies = [
            '{"action": "read_file", "path": "calc.py"}',
            '{"action": "write_file", "path": "calc.py", "content": "def add(a, b):\\n    return a + b\\n"}',
            '{"action": "finish"}',
        ]
        calls = []

        def fake_chat(base_url, model, messages):
            calls.append(messages)
            # Round 2's last message is the read_file observation — proves the
            # workspace copy was actually populated from the tarball.
            if len(calls) == 2:
                assert "def add" in calls[-1][-1]["content"], "read_file saw empty workspace"
            return replies[len(calls) - 1], 60, 40

        monkeypatch.setattr(agentic, "_chat", fake_chat)
        gen = agentic.AgenticGenerator("m", "http://stub", workdir=tmp_path / "ws")
        patch = gen.generate("Issue:\nfix add", row)
        assert "return a + b" in patch
        assert patch.startswith("diff") or "--- a/" in patch
        # Gold fields never enter the conversation
        assert all("fix_patch" not in json.dumps(m) for m in calls)

    def test_workspace_base_dict_uses_sha(self, tmp_path, monkeypatch):
        import io
        import tarfile as _tf

        import fusion_bench.swe_capability.agentic as agentic

        row = {
            "instance_id": "x__y-1",
            "org": "x",
            "repo": "y",
            "base": {"label": "y:master", "ref": "master", "sha": "abc123"},
        }
        cache = tmp_path / "ws" / "cache"
        cache.mkdir(parents=True)
        tarball = cache / "x__y-abc123.tar.gz"
        with _tf.open(tarball, "w:gz") as tar:
            data = b"x\n"
            info = _tf.TarInfo("y-abc123/f.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

        fetched = []

        def fake_urlopen(request, timeout):
            fetched.append(request.full_url)
            raise AssertionError("no network fetch expected when tarball cached")

        monkeypatch.setattr(agentic.urllib.request, "urlopen", fake_urlopen)
        gen = agentic.AgenticGenerator("m", "http://stub", workdir=tmp_path / "ws")
        pristine, workspace = gen._workspace(row)
        assert (workspace / "f.txt").exists()
        assert pristine.exists()
        assert fetched == []

    def test_workspace_base_dict_no_sha_fails_loud(self, tmp_path):
        import fusion_bench.swe_capability.agentic as agentic

        row = {"instance_id": "x__y-1", "org": "x", "repo": "y", "base": {"label": "y:main"}}
        gen = agentic.AgenticGenerator("m", "http://stub", workdir=tmp_path / "ws")
        with pytest.raises(RuntimeError, match="no usable base commit sha"):
            gen._workspace(row)

    def test_generate_no_edits_fails_loud(self, tmp_path, monkeypatch):
        import fusion_bench.swe_capability.agentic as agentic

        row = {"instance_id": "x__y-1", "org": "x", "repo": "y", "base": "abc123"}
        cache = tmp_path / "ws" / "cache"
        cache.mkdir(parents=True)
        import io
        import tarfile as _tf

        path = cache / "x__y-abc123.tar.gz"
        with _tf.open(path, "w:gz") as tar:
            data = b"x\n"
            info = _tf.TarInfo("y-abc123/f.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

        monkeypatch.setattr(agentic, "_chat", lambda *a, **k: ('{"action": "finish"}', 60, 40))
        gen = agentic.AgenticGenerator("m", "http://stub", workdir=tmp_path / "ws")
        with pytest.raises(RuntimeError, match="no file edits"):
            gen.generate("Issue:\nfix", row)

    def test_finish_no_edits_gets_one_forced_revision(self, tmp_path, monkeypatch):
        # bench#78 smoke: dominant failure = investigate 16 rounds, never edit,
        # then finish. finish with an untouched workspace must get ONE forced
        # revision turn demanding an edit before the empty patch is accepted.
        import io
        import tarfile as _tf

        import fusion_bench.swe_capability.agentic as agentic

        row = {"instance_id": "x__y-1", "org": "x", "repo": "y", "base": "abc123"}
        cache = tmp_path / "ws" / "cache"
        cache.mkdir(parents=True)
        with _tf.open(cache / "x__y-abc123.tar.gz", "w:gz") as tar:
            data = b"def f():\n    return 1\n"
            info = _tf.TarInfo("y-abc123/f.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

        replies = [
            '{"action": "finish"}',
            '{"action": "replace_file", "path": "f.txt", "find": "return 1", "sub": "return 2"}',
            '{"action": "finish"}',
        ]
        calls = []

        def fake_chat(base_url, model, messages):
            calls.append(messages)
            return replies[len(calls) - 1], 60, 40

        monkeypatch.setattr(agentic, "_chat", fake_chat)
        gen = agentic.AgenticGenerator("m", "http://stub", workdir=tmp_path / "ws")
        patch = gen.generate("Issue:\nfix", row)
        assert "+    return 2" in patch
        # The forced turn must carry the rejection reason verbatim.
        assert any("finish rejected" in m["content"] for m in calls[-1] if m["role"] == "user")

    def test_finish_no_edits_last_round_skips_nudge(self, tmp_path, monkeypatch):
        # No budget left for a forced revision — finish on round 1 of 1 must
        # fail loud immediately, not loop forever.
        import io
        import tarfile as _tf

        import fusion_bench.swe_capability.agentic as agentic

        row = {"instance_id": "x__y-1", "org": "x", "repo": "y", "base": "abc123"}
        cache = tmp_path / "ws" / "cache"
        cache.mkdir(parents=True)
        with _tf.open(cache / "x__y-abc123.tar.gz", "w:gz") as tar:
            data = b"x\n"
            info = _tf.TarInfo("y-abc123/f.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

        calls = []

        def fake_chat(base_url, model, messages):
            calls.append(1)
            return '{"action": "finish"}', 60, 40

        monkeypatch.setattr(agentic, "_chat", fake_chat)
        gen = agentic.AgenticGenerator("m", "http://stub", workdir=tmp_path / "ws", max_rounds=1)
        with pytest.raises(RuntimeError, match="finish with no edits"):
            gen.generate("Issue:\nfix", row)
        assert len(calls) == 1

    def test_generate_max_rounds_diffs_partial_edits(self, tmp_path, monkeypatch):
        import io
        import tarfile as _tf

        import fusion_bench.swe_capability.agentic as agentic

        row = {"instance_id": "x__y-1", "org": "x", "repo": "y", "base": "abc123"}
        cache = tmp_path / "ws" / "cache"
        cache.mkdir(parents=True)
        with _tf.open(cache / "x__y-abc123.tar.gz", "w:gz") as tar:
            data = b"x\n"
            info = _tf.TarInfo("y-abc123/f.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

        # Agent never calls finish — budget runs out with an edit already applied.
        monkeypatch.setattr(
            agentic,
            "_chat",
            lambda *a, **k: ('{"action": "write_file", "path": "f.txt", "content": "y\\n"}', 60, 40),
        )
        gen = agentic.AgenticGenerator("m", "http://stub", workdir=tmp_path / "ws", max_rounds=2)
        patch = gen.generate("Issue:\nfix", row)
        assert "-x" in patch and "+y" in patch

    def test_git_diff_keeps_trailing_newline(self, tmp_path):
        # git apply rejects newline-less patches as "corrupt" — regression guard
        # for the fix=(0,0,0) root cause found in the java/rust smoke.
        from fusion_bench.swe_capability.agentic import _apply_check, _git_diff

        pristine = tmp_path / "pristine"
        ws = tmp_path / "workspace"
        pristine.mkdir()
        ws.mkdir()
        (pristine / "f.txt").write_text("a\n")
        (ws / "f.txt").write_text("b\n")
        diff = _git_diff(pristine, ws)
        assert diff.endswith("\n")
        ok, err = _apply_check(pristine, diff)
        assert ok, err

    def test_apply_check_reports_corrupt_patch(self, tmp_path):
        from fusion_bench.swe_capability.agentic import _apply_check

        pristine = tmp_path / "pristine"
        pristine.mkdir()
        (pristine / "f.txt").write_text("a\n")
        diff = "diff --git a/f.txt b/f.txt\n--- a/f.txt\n+++ b/f.txt\n-a\n+b\n"
        ok, err = _apply_check(pristine, diff)
        assert not ok and err

    def _tarball_repo(self, tmp_path):
        import io
        import tarfile as _tf

        cache = tmp_path / "ws" / "cache"
        cache.mkdir(parents=True)
        with _tf.open(cache / "x__y-abc123.tar.gz", "w:gz") as tar:
            data = b"x\n"
            info = _tf.TarInfo("y-abc123/f.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    def test_generate_repairs_corrupt_patch(self, tmp_path, monkeypatch):
        import fusion_bench.swe_capability.agentic as agentic

        self._tarball_repo(tmp_path)
        row = {"instance_id": "x__y-1", "org": "x", "repo": "y", "base": "abc123"}
        calls = []
        # Apply-check fails once (simulating a corrupted edit), then the
        # repaired diff validates — the model gets the git apply error fed back.
        checks = [(False, "error: corrupt patch at line 3"), (True, "")]
        monkeypatch.setattr(agentic, "_apply_check", lambda *a: checks.pop(0))

        def fake_chat(base_url, model, messages):
            calls.append(messages)
            if len(calls) == 1:
                return '{"action": "write_file", "path": "f.txt", "content": "y\\n"}', 60, 40
            if len(calls) == 2:
                return '{"action": "finish"}', 60, 40
            # Repair round: last message must carry the git apply error.
            assert "error: corrupt patch at line 3" in calls[-1][-1]["content"]
            return '{"action": "finish"}', 60, 40

        monkeypatch.setattr(agentic, "_chat", fake_chat)
        gen = agentic.AgenticGenerator("m", "http://stub", workdir=tmp_path / "ws")
        patch = gen.generate("Issue:\nfix", row)
        assert "+y" in patch
        assert len(calls) == 3, "repair round must re-enter the chat loop"

    def test_generate_apply_fix_exhausted_fails_loud(self, tmp_path, monkeypatch):
        import fusion_bench.swe_capability.agentic as agentic

        self._tarball_repo(tmp_path)
        row = {"instance_id": "x__y-1", "org": "x", "repo": "y", "base": "abc123"}
        monkeypatch.setattr(agentic, "_apply_check", lambda *a: (False, "error: corrupt patch"))
        monkeypatch.setattr(
            agentic,
            "_chat",
            lambda *a, **k: ('{"action": "write_file", "path": "f.txt", "content": "y\\n"}', 60, 40),
        )
        gen = agentic.AgenticGenerator("m", "http://stub", workdir=tmp_path / "ws")
        with pytest.raises(RuntimeError, match="still fails git apply"):
            gen.generate("Issue:\nfix", row)


class TestTokenBudget:
    """#78 item 3: per-instance generation token cap, hard stop."""

    def _tarball_repo(self, tmp_path):
        import io
        import tarfile as _tf

        cache = tmp_path / "ws" / "cache"
        cache.mkdir(parents=True)
        with _tf.open(cache / "x__y-abc123.tar.gz", "w:gz") as tar:
            data = b"x\n"
            info = _tf.TarInfo("y-abc123/f.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    def test_budget_exceeded_fails_loud(self, tmp_path, monkeypatch):
        import fusion_bench.swe_capability.agentic as agentic

        self._tarball_repo(tmp_path)
        row = {"instance_id": "x__y-1", "org": "x", "repo": "y", "base": "abc123"}
        monkeypatch.setattr(
            agentic,
            "_chat",
            lambda *a, **k: ('{"action": "write_file", "path": "f.txt", "content": "y\\n"}', 600, 0),
        )
        gen = agentic.AgenticGenerator("m", "http://stub", workdir=tmp_path / "ws", token_budget=1000)
        with pytest.raises(RuntimeError, match="token budget exceeded.*1200 > 1000"):
            gen.generate("Issue:\nfix", row)

    def test_budget_not_exceeded_completes(self, tmp_path, monkeypatch):
        import fusion_bench.swe_capability.agentic as agentic

        self._tarball_repo(tmp_path)
        row = {"instance_id": "x__y-1", "org": "x", "repo": "y", "base": "abc123"}
        replies = ['{"action": "write_file", "path": "f.txt", "content": "y\\n"}', '{"action": "finish"}']
        monkeypatch.setattr(agentic, "_chat", lambda *a, **k: (replies.pop(0), 400, 0))
        gen = agentic.AgenticGenerator("m", "http://stub", workdir=tmp_path / "ws", token_budget=1000)
        patch = gen.generate("Issue:\nfix", row)
        assert "+y" in patch


class TestAuthRotationRetry:
    """Gateway key rotation (stress tests) returns 401 mid-run — generation
    must ride it out with long backoff instead of failing every episode."""

    def test_agentic_chat_retries_401_then_succeeds(self, monkeypatch):
        import fusion_bench.swe_capability.agentic as agentic

        monkeypatch.setattr(agentic.time, "sleep", lambda s: None)
        codes = [401, 401, 200]
        calls = []

        def fake_post(url, headers=None, payload=None, timeout=None):
            calls.append(1)
            code = codes.pop(0)
            if code == 200:
                return (
                    code,
                    json.dumps(
                        {
                            "choices": [{"message": {"content": "ok"}}],
                            "usage": {"prompt_tokens": 3, "completion_tokens": 4},
                        }
                    ).encode(),
                    None,
                )
            return code, b"{}", None

        monkeypatch.setattr(agentic, "_post_json", fake_post)
        content, tokens_in, tokens_out = agentic._chat("http://stub", "m", [{"role": "user", "content": "x"}])
        assert content == "ok"
        assert (tokens_in, tokens_out) == (3, 4)
        assert len(calls) == 3

    def test_agentic_chat_persistent_401_raises(self, monkeypatch):
        import pytest

        import fusion_bench.swe_capability.agentic as agentic

        monkeypatch.setattr(agentic.time, "sleep", lambda s: None)
        calls = []

        def fake_post(url, headers=None, payload=None, timeout=None):
            calls.append(1)
            return 401, b"{}", None

        monkeypatch.setattr(agentic, "_post_json", fake_post)
        with pytest.raises(RuntimeError, match="status 401"):
            agentic._chat("http://stub", "m", [{"role": "user", "content": "x"}])
        assert len(calls) == 4

    def test_single_shot_retries_401_then_succeeds(self, monkeypatch, tmp_path):
        import fusion_bench.swe_capability.runner as runner

        monkeypatch.setattr(runner.time, "sleep", lambda s: None)
        codes = [401, 200]
        calls = []

        def fake_post(url, headers=None, payload=None, timeout=None):
            calls.append(1)
            code = codes.pop(0)
            if code == 200:
                return code, json.dumps({"choices": [{"message": {"content": "diff --git a/f b/f\n"}}]}).encode(), None
            return code, b"{}", None

        monkeypatch.setattr(runner, "_post_json", fake_post)
        patch = runner.default_generate("prompt", "m", "http://stub")
        assert patch.startswith("diff --git")
        assert len(calls) == 2


class TestGenerationResilience:
    def test_retry_after_header_honored(self, monkeypatch):
        calls = {"n": 0}
        sleeps = []

        def fake_post(url, headers=None, payload=None, timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return 429, b"{}", 37.0
            return 200, json.dumps({"choices": [{"message": {"content": "diff --git a/f b/f\n"}}]}).encode(), None

        monkeypatch.setattr(runner_module, "_post_json", fake_post)
        monkeypatch.setattr(runner_module.time, "sleep", lambda s: sleeps.append(s))
        out = runner_module.default_generate("p", "m", "http://x/v1")
        assert calls["n"] == 2
        assert sleeps == [37.0]
        assert out.startswith("diff")

    def test_429_without_header_backs_off_exponentially(self, monkeypatch):
        calls = {"n": 0}
        sleeps = []

        def fake_post(url, headers=None, payload=None, timeout=None):
            calls["n"] += 1
            if calls["n"] <= 2:
                return 429, b"{}", None
            return 200, json.dumps({"choices": [{"message": {"content": "diff --git a/f b/f\n"}}]}).encode(), None

        monkeypatch.setattr(runner_module, "_post_json", fake_post)
        monkeypatch.setattr(runner_module.time, "sleep", lambda s: sleeps.append(s))
        monkeypatch.setattr(runner_module.random, "uniform", lambda a, b: 0.0)
        runner_module.default_generate("p", "m", "http://x/v1")
        assert calls["n"] == 3
        assert sleeps == [10.0, 20.0]

    def test_circuit_breaker_aborts_mixed_run_before_harness(self, tmp_path, monkeypatch):
        src = tmp_path / "src"
        src.mkdir()
        for i in range(10):
            (src / f"go__a__r{i}_dataset.jsonl").write_text(
                json.dumps(
                    {"instance_id": f"a__r{i}-1", "org": "a", "repo": f"r{i}", "number": 1, "title": "t", "body": "b"}
                )
                + "\n"
            )
        subset = {
            "subset_id": "t",
            "seed": 1,
            "target_size": 10,
            "instances": [
                {
                    "instance_id": f"a__r{i}-1",
                    "lang": "go",
                    "repo": f"a__r{i}",
                    "source_file": f"go__a__r{i}_dataset.jsonl",
                }
                for i in range(10)
            ],
            "sources": [{"file": f"go__a__r{i}_dataset.jsonl"} for i in range(10)],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))
        docker_called = []

        def fake_generate(prompt, row):
            if row["instance_id"] in {"a__r0-1", "a__r1-1", "a__r2-1", "a__r3-1"}:
                raise RuntimeError("429 Too Many Requests")
            return "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-x\n+y\n"

        monkeypatch.setattr(runner_module, "require_docker", lambda: docker_called.append(1))
        with pytest.raises(RuntimeError, match="circuit-breaker"):
            run_episodes(
                subset_path,
                "m",
                tmp_path / "ep.jsonl",
                sources_dir=src,
                workdir=tmp_path / "wd",
                harness_dir=tmp_path / "h",
                generate_fn=fake_generate,
            )
        assert not docker_called

    def test_generate_patches_resume_reuses_existing_patches(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        ids = ["a__b-1", "a__b-2"]
        with open(src / "go__a__b_dataset.jsonl", "w") as fh:
            for i in ids:
                fh.write(json.dumps({"instance_id": i, "title": "t", "body": "b"}) + "\n")
        subset = {
            "instances": [{"instance_id": i, "lang": "go", "repo": "b"} for i in ids],
            "sources": [{"file": "go__a__b_dataset.jsonl"}],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))
        # Prior run: instance 1 has a real patch, instance 2 failed with an
        # empty patch — resume must reuse 1 and regenerate only 2.
        out = tmp_path / "p.jsonl"
        prior = [
            {"org": "a", "repo": "b", "number": 1, "fix_patch": "diff --git a/kept"},
            {"org": "a", "repo": "b", "number": 2, "fix_patch": ""},
        ]
        out.write_text("".join(json.dumps(r) + "\n" for r in prior))
        calls = []

        def gen(prompt, row):
            calls.append(row["instance_id"])
            return f"diff --git a/new {row['instance_id']}"

        patches, failed = generate_patches(subset_path, src, out, "m", generate_fn=gen, resume=True)
        assert calls == ["a__b-2"]
        assert failed == []
        assert [p["fix_patch"] for p in patches] == ["diff --git a/kept", "diff --git a/new a__b-2"]


class TestEvaluateDatasetFilter:
    def test_stale_source_entries_excluded_from_harness_datasets(self, tmp_path, monkeypatch):
        # A subset source with zero instances (repo dropped during sampling)
        # must not reach the harness: its PR rows have no patch rows and the
        # resulting KeyError kills the whole eval via stop_on_error.
        from fusion_bench.swe_capability import runner as run_mod

        src = tmp_path / "src"
        src.mkdir()
        (src / "go__a__b_dataset.jsonl").write_text(
            json.dumps(
                {
                    "instance_id": "a__b-1",
                    "org": "a",
                    "repo": "b",
                    "number": 1,
                    "fix_patch": "diff",
                    "base": {"sha": "s1", "ref": "r1"},
                    "test_patch": "+++ b/tests/t.py\n",
                }
            )
            + "\n"
        )
        (src / "rust__c__d_dataset.jsonl").write_text(
            json.dumps(
                {
                    "instance_id": "c__d-986",
                    "org": "c",
                    "repo": "d",
                    "number": 986,
                    "fix_patch": "diff",
                    "base": {"sha": "s2", "ref": "r2"},
                    "test_patch": "+++ b/tests/t2.py\n",
                }
            )
            + "\n"
        )
        subset = {
            "instances": [
                {"instance_id": "a__b-1", "lang": "go", "repo": "b", "source_file": "go__a__b_dataset.jsonl"}
            ],
            "sources": [
                {"lang": "go", "file": "go__a__b_dataset.jsonl"},
                {"lang": "rust", "file": "rust__c__d_dataset.jsonl"},
            ],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))
        captured = {}

        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["docker", "build"] or cmd[:3] == ["docker", "image", "inspect"]:
                return type("R", (), {"returncode": 0, "stderr": ""})()
            config = json.loads((tmp_path / "cfg" / "config.json").read_text())
            captured["dataset_files"] = config["dataset_files"]
            out = tmp_path / "cfg" / "output"
            (out / "final_report.json").write_text(json.dumps({"resolved_ids": []}))
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        monkeypatch.setattr(run_mod, "preflight_harness_import", lambda *a, **k: None)
        monkeypatch.setattr(run_mod, "harness_repo", lambda: tmp_path / "harness")
        monkeypatch.setattr(run_mod, "require_docker", lambda: None)
        monkeypatch.setattr(run_mod, "_preclone_repos", lambda *a, **k: [])
        monkeypatch.setattr(run_mod.subprocess, "run", fake_run)
        run_mod.evaluate_patches(subset_path, src, tmp_path / "p.jsonl", tmp_path / "cfg")
        assert captured["dataset_files"] == [str((src / "go__a__b_dataset.jsonl").resolve())]


class TestDockerPlatformShim:
    def test_harness_subprocess_env_injects_shim_path(self, tmp_path, monkeypatch):
        # evaluate_patches must inject the docker_shim dir into the harness
        # subprocess PYTHONPATH so amd64 base images build on arm64 hosts
        # (containerd store re-resolves manifests on platform mismatch).
        from fusion_bench.swe_capability import runner as run_mod

        src = tmp_path / "src"
        src.mkdir()
        (src / "go__a__b_dataset.jsonl").write_text(
            json.dumps(
                {
                    "instance_id": "a__b-1",
                    "org": "a",
                    "repo": "b",
                    "number": 1,
                    "fix_patch": "diff",
                    "base": {"sha": "s1", "ref": "r1"},
                    "test_patch": "+++ b/tests/t.py\n",
                }
            )
            + "\n"
        )
        subset = {
            "instances": [
                {"instance_id": "a__b-1", "lang": "go", "repo": "b", "source_file": "go__a__b_dataset.jsonl"}
            ],
            "sources": [{"lang": "go", "file": "go__a__b_dataset.jsonl"}],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))
        captured = {}

        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["docker", "build"] or cmd[:3] == ["docker", "image", "inspect"]:
                return type("R", (), {"returncode": 0, "stderr": ""})()
            captured["env"] = kwargs["env"]
            out = tmp_path / "cfg" / "output"
            (out / "final_report.json").write_text(json.dumps({"resolved_ids": []}))
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        monkeypatch.setattr(run_mod, "require_docker", lambda: None)
        monkeypatch.setattr(run_mod, "_preclone_repos", lambda *a, **k: [])
        monkeypatch.setattr(run_mod.subprocess, "run", fake_run)
        fake_harness = tmp_path / "msw" / "multi_swe_bench" / "harness"
        fake_harness.mkdir(parents=True)
        monkeypatch.setenv("FUSION_MSW_HARNESS", str(tmp_path / "msw"))
        monkeypatch.setenv("PYTHONPATH", "/pre/existing")
        run_mod.evaluate_patches(subset_path, src, tmp_path / "p.jsonl", tmp_path / "cfg")
        shim_dir = str(Path(run_mod.__file__).resolve().parent / "docker_shim")
        assert captured["env"]["PYTHONPATH"].startswith(shim_dir)
        assert "/pre/existing" in captured["env"]["PYTHONPATH"]

    def test_shim_pins_build_platform(self):
        # The shim itself must exist and pin docker api.build to linux/amd64.
        shim = (
            Path(__file__).resolve().parent.parent
            / "fusion_bench"
            / "swe_capability"
            / "docker_shim"
            / "sitecustomize.py"
        )
        assert shim.is_file()
        source = shim.read_text(encoding="utf-8")
        assert 'BUILD_PLATFORM = "linux/amd64"' in source
        assert 'kwargs.setdefault("platform", BUILD_PLATFORM)' in source


class TestStaleReportCleanup:
    def test_evaluate_patches_clears_stale_reports(self, tmp_path, monkeypatch):
        # The harness skips any instance whose report.json already exists —
        # re-running an eval dir would silently reuse stale invalid verdicts
        # (W49 live repro: rebuilt images scored off 12:35 reports).
        from fusion_bench.swe_capability import runner as run_mod

        src = tmp_path / "src"
        src.mkdir()
        (src / "go__a__b_dataset.jsonl").write_text(
            json.dumps(
                {
                    "instance_id": "a__b-1",
                    "org": "a",
                    "repo": "b",
                    "number": 1,
                    "fix_patch": "diff",
                    "base": {"sha": "s1", "ref": "r1"},
                    "test_patch": "+++ b/tests/t.py\n",
                }
            )
            + "\n"
        )
        subset = {
            "instances": [
                {"instance_id": "a__b-1", "lang": "go", "repo": "b", "source_file": "go__a__b_dataset.jsonl"}
            ],
            "sources": [{"lang": "go", "file": "go__a__b_dataset.jsonl"}],
        }
        subset_path = tmp_path / "subset.json"
        subset_path.write_text(json.dumps(subset))
        stale_report = tmp_path / "cfg" / "a" / "b" / "evals" / "pr-1" / "report.json"
        stale_report.parent.mkdir(parents=True)
        stale_report.write_text('{"resolved": []}')

        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["docker", "build"] or cmd[:3] == ["docker", "image", "inspect"]:
                return type("R", (), {"returncode": 0, "stderr": ""})()
            out = tmp_path / "cfg" / "output"
            (out / "final_report.json").write_text(json.dumps({"resolved_ids": []}))
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        monkeypatch.setattr(run_mod, "preflight_harness_import", lambda *a, **k: None)
        monkeypatch.setattr(run_mod, "harness_repo", lambda: tmp_path / "harness")
        monkeypatch.setattr(run_mod, "require_docker", lambda: None)
        monkeypatch.setattr(run_mod, "_preclone_repos", lambda *a, **k: [])
        monkeypatch.setattr(run_mod.subprocess, "run", fake_run)
        run_mod.evaluate_patches(subset_path, src, tmp_path / "p.jsonl", tmp_path / "cfg")
        assert not stale_report.exists()


class TestPrebuildInstanceImages:
    def test_test_patch_files_extraction(self):
        from fusion_bench.swe_capability.runner import _test_patch_files

        diff = (
            "diff --git a/tests/a.py b/tests/a.py\n--- a/tests/a.py\n+++ b/tests/a.py\n"
            "--- /dev/null\n+++ b/tests/new.py\n+++ /dev/null\n"
        )
        assert _test_patch_files(diff) == "tests/a.py tests/new.py"

    def test_prebuild_skips_existing_image_and_writes_context(self, tmp_path, monkeypatch):
        from fusion_bench.swe_capability import runner as run_mod

        row = {
            "org": "pylint-dev",
            "repo": "pylint",
            "number": 6506,
            "base": {"sha": "abc123", "ref": "2.13"},
            "test_patch": "+++ b/tests/t.py\n",
        }

        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[:3] == ["docker", "image", "inspect"]:
                return type("R", (), {"returncode": 0})()
            raise AssertionError("docker build must not run when the image already exists")

        monkeypatch.setattr(run_mod.subprocess, "run", fake_run)
        built = run_mod._prebuild_instance_images(tmp_path, {"p__6506": row})
        assert built == []
        assert calls == [["docker", "image", "inspect", "mswebench/pylint-dev_m_pylint:pr-6506"]]

    def test_prebuild_writes_dockerfile_and_fixrun_then_builds(self, tmp_path, monkeypatch):
        from fusion_bench.swe_capability import runner as run_mod

        row = {
            "org": "pylint-dev",
            "repo": "pylint",
            "number": 6506,
            "base": {"sha": "abc123", "ref": "2.13"},
            "test_patch": "+++ b/tests/t.py\n",
        }

        def fake_run(cmd, **kwargs):
            if cmd[:3] == ["docker", "image", "inspect"]:
                return type("R", (), {"returncode": 1})()
            assert cmd[:2] == ["docker", "build"]
            assert "--platform" in cmd and "linux/amd64" in cmd
            assert "mswebench/pylint-dev_m_pylint:pr-6506" in cmd
            return type("R", (), {"returncode": 0, "stderr": ""})()

        monkeypatch.setattr(run_mod.subprocess, "run", fake_run)
        built = run_mod._prebuild_instance_images(tmp_path, {"p__6506": row})
        assert built == ["mswebench/pylint-dev_m_pylint:pr-6506"]
        dockerfile = (tmp_path / "pylint-dev" / "pylint" / "images" / "pr-6506" / "Dockerfile").read_text()
        assert dockerfile.startswith("FROM swebench/sweb.eval.x86_64.pylint-dev_1776_pylint-6506:latest")
        assert "COPY fix-run.sh /home/" in dockerfile
        fixrun = (tmp_path / "pylint-dev" / "pylint" / "images" / "pr-6506" / "fix-run.sh").read_text()
        assert "git apply --whitespace=nowarn /home/fix.patch" in fixrun
        assert "git checkout abc123 tests/t.py" in fixrun
        assert ": '>>>>> Start Test Output'" in fixrun
        # The test command must be a real pytest invocation over the test
        # files — the upstream fallback runs base.ref bare (a git tag like
        # "2.13"), which captures no test output and scores every instance 0.
        assert "python -m pytest tests/t.py -v -rA" in fixrun
        assert "\n2.13\n" not in fixrun

    def test_prebuild_failure_is_nonfatal(self, tmp_path, monkeypatch):
        from fusion_bench.swe_capability import runner as run_mod

        row = {
            "org": "pylint-dev",
            "repo": "pylint",
            "number": 6506,
            "base": {"sha": "abc123", "ref": "2.13"},
            "test_patch": "+++ b/tests/t.py\n",
        }

        def fake_run(cmd, **kwargs):
            if cmd[:3] == ["docker", "image", "inspect"]:
                return type("R", (), {"returncode": 1})()
            return type("R", (), {"returncode": 1, "stderr": "boom"})()

        monkeypatch.setattr(run_mod.subprocess, "run", fake_run)
        assert run_mod._prebuild_instance_images(tmp_path, {"p__6506": row}) == []
