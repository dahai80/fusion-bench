"""Tests for the external hard-benchmark task source (issue #90)."""

from pathlib import Path

import pytest

from fusion_bench.external_bench import swebench


def _swe_row(instance_id: str, repo: str = "django/django", **overrides) -> dict:
    row = {
        "repo": repo,
        "instance_id": instance_id,
        "base_commit": "abc123def4567890",
        "patch": "diff --git a/f.py b/f.py\n--- a/f.py\n+++ b/f.py\n@@ -1 +1 @@\n-x\n+y\n",
        "test_patch": "diff --git a/t.py b/t.py\n",
        "problem_statement": "Something is broken in the resolver.",
        "hints_text": "",
        "version": "4.0",
        "FAIL_TO_PASS": '["test_resolver"]',
        "PASS_TO_PASS": '["test_other"]',
    }
    row.update(overrides)
    return row


class TestConvertRow:
    def test_maps_to_mswb_schema(self):
        import pandas as pd

        row = swebench.convert_row(pd.Series(_swe_row("django__django-16379")))
        assert row["org"] == "django"
        assert row["repo"] == "django"
        assert row["number"] == 16379
        assert row["base"]["sha"] == "abc123def4567890"
        assert row["f2p_tests"]["test_resolver"] == {"run": "PASS", "test": "FAIL", "fix": "PASS"}
        assert row["p2p_tests"]["test_other"] == {"run": "PASS", "test": "PASS", "fix": "PASS"}
        assert row["s2p_tests"] == {} and row["n2p_tests"] == {}
        assert row["run_result"]["passed_count"] == 0
        assert row["fix_patch"].startswith("diff --git")
        assert "broken in the resolver" in row["body"]
        assert row["instance_id"] == "django__django-16379"

    def test_fail_closed_on_empty_problem_statement(self):
        import pandas as pd

        with pytest.raises(ValueError, match="empty problem_statement"):
            swebench.convert_row(pd.Series(_swe_row("django__django-1", problem_statement="")))

    def test_fail_closed_on_no_f2p_tests(self):
        import pandas as pd

        with pytest.raises(ValueError, match="no FAIL_TO_PASS"):
            swebench.convert_row(pd.Series(_swe_row("django__django-2", FAIL_TO_PASS="[]")))

    def test_fail_closed_on_bad_instance_id(self):
        import pandas as pd

        with pytest.raises(ValueError, match="numeric PR suffix"):
            swebench.convert_row(pd.Series(_swe_row("django__django-nopr")))


class TestSelectSubset:
    def _rows(self, n=60):
        return [_swe_row(f"django__django-{100 + i}", repo="django/django") for i in range(n)] + [
            _swe_row(f"sympy__sympy-{200 + i}", repo="sympy/sympy") for i in range(10)
        ]

    def test_quota_spreads_and_respects_small_pools(self):
        picked = swebench.select_subset(self._rows(), target_size=50)
        repos = {r["repo"] for r in picked}
        assert repos == {"django/django", "sympy/sympy"}
        sympy = sum(1 for r in picked if r["repo"] == "sympy/sympy")
        django = sum(1 for r in picked if r["repo"] == "django/django")
        # sympy's pool only holds 10 — its surplus flows back to django.
        assert (django, sympy) == (40, 10)

    def test_quota_balances_equal_pools(self):
        rows = [_swe_row(f"django__django-{100 + i}", repo="django/django") for i in range(30)]
        rows += [_swe_row(f"sympy__sympy-{200 + i}", repo="sympy/sympy") for i in range(30)]
        picked = swebench.select_subset(rows, target_size=20)
        counts = sorted(sum(1 for r in picked if r["repo"] == repo) for repo in ("django/django", "sympy/sympy"))
        assert counts == [10, 10]

    def test_deterministic_for_same_seed(self):
        a = swebench.select_subset(self._rows(), target_size=20)
        b = swebench.select_subset(self._rows(), target_size=20)
        assert [r["instance_id"] for r in a] == [r["instance_id"] for r in b]

    def test_fail_closed_when_pool_too_small(self):
        with pytest.raises(ValueError, match="only 5 convertible"):
            swebench.select_subset(self._rows(5)[:5], target_size=50)


class TestLoadExternalSubset:
    def test_swebench_lite_manifest_verifies(self):
        manifest_path = Path(__file__).resolve().parents[1] / "bench" / "external" / "swebench-lite-50.json"
        if not manifest_path.exists():
            pytest.skip("swebench-lite-50 manifest not generated yet")
        manifest, sources_dir = swebench.load_external_subset("swebench-lite")
        assert len(manifest["instances"]) == 50
        assert len(manifest["sources"]) >= 1
        assert all((sources_dir / s["file"]).exists() for s in manifest["sources"])

    def test_unknown_suite_fails_closed(self):
        with pytest.raises(ValueError, match="unknown external suite"):
            swebench.load_external_subset("nope")

    def test_sha256_drift_fails_closed(self, tmp_path, monkeypatch):
        fake_root = tmp_path
        src_dir = fake_root / "sources" / "swebench-lite"
        src_dir.mkdir(parents=True)
        (src_dir / "py__django__django_dataset.jsonl").write_text('{"instance_id": "x"}\n')
        manifest = {
            "sources": [
                {
                    "lang": "python",
                    "file": "sources/swebench-lite/py__django__django_dataset.jsonl",
                    "sha256": "deadbeef",
                }
            ],
            "instances": [],
        }
        (fake_root / "swebench-lite-50.json").write_text(__import__("json").dumps(manifest))
        monkeypatch.setattr(swebench, "EXTERNAL_SUITES", {"swebench-lite": ("swebench-lite-50.json", fake_root)})
        with pytest.raises(ValueError, match="sha256 drift"):
            swebench.load_external_subset("swebench-lite")


class TestDatasetSchemaShape:
    def test_convert_row_emits_dict_shaped_test_collections(self):
        import pandas as pd

        from fusion_bench.external_bench.swebench import convert_row

        row = pd.Series(
            {
                "repo": "django/django",
                "instance_id": "django__django-100",
                "problem_statement": "bug",
                "FAIL_TO_PASS": '["t1", "t2"]',
                "PASS_TO_PASS": '["t3"]',
                "base_commit": "abc",
                "patch": "p",
                "test_patch": "tp",
            }
        )
        converted = convert_row(row)
        for field in ("f2p_tests", "p2p_tests", "fixed_tests", "s2p_tests", "n2p_tests"):
            assert isinstance(converted[field], dict), field
        assert converted["f2p_tests"]["t1"] == {"run": "PASS", "test": "FAIL", "fix": "PASS"}
        assert converted["p2p_tests"]["t3"] == {"run": "PASS", "test": "PASS", "fix": "PASS"}
        assert converted["run_result"]["passed_count"] == 0

    def test_all_manifest_rows_decode_through_upstream_dataset(self):
        # Acceptance #105: every emitted row roundtrips through the unmodified
        # upstream Dataset decoder (skip when the harness tree is absent).
        pytest.importorskip("multi_swe_bench.harness.dataset")
        import glob

        from multi_swe_bench.harness.dataset import Dataset

        from fusion_bench.external_bench.swebench import BENCH_ROOT

        sources = sorted(glob.glob(str(BENCH_ROOT / "sources" / "swebench-lite" / "*.jsonl")))
        assert sources, "swebench-lite sources missing — run build_subset_manifest first"
        n = 0
        for path in sources:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        Dataset.from_json(line)
                        n += 1
        assert n == 50
