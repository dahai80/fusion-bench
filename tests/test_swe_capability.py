"""SWE capability tests (issue #74). Deterministic, no live services or docker."""

from __future__ import annotations

import json

import pytest

from fusion_bench.swe_capability import (
    MIN_EPISODES,
    SUBSET_SEED,
    select_subset,
)
from fusion_bench.swe_capability.report import build_report, render_markdown, verify_report, write_report
from fusion_bench.swe_capability.runner import harness_repo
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
        assert "ByteDance-Seed/Multi-SWE-bench" in report["config"]["harness"]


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
        (tmp_path / "multi_swe_bench").mkdir()
        monkeypatch.setenv("FUSION_MSW_HARNESS", str(tmp_path))
        assert harness_repo() == tmp_path
