import pytest

from fusion_bench.office_bench.subsets import OFFICE_OP_TAXONOMY, REDUCED_V1, SUBSETS, select_subset
from fusion_bench.office_bench.tasks import OFFICE_TASKS


class TestTaxonomy:
    def test_taxonomy_partitions_core_tasks(self):
        all_ids = {t.task_id for t in OFFICE_TASKS}
        tagged = {tid for ids in OFFICE_OP_TAXONOMY.values() for tid in ids}
        assert tagged == all_ids
        flat = [tid for ids in OFFICE_OP_TAXONOMY.values() for tid in ids]
        assert len(flat) == len(set(flat))

    def test_taxonomy_categories_nonempty(self):
        for cat, ids in OFFICE_OP_TAXONOMY.items():
            assert ids, cat


class TestSelectSubset:
    def test_reduced_v1_exists_and_sizes(self):
        assert "reduced-v1" in SUBSETS
        assert 8 <= len(REDUCED_V1) <= 12

    def test_reduced_v1_full_category_coverage(self):
        wanted = set(REDUCED_V1)
        covered = {cat for cat, ids in OFFICE_OP_TAXONOMY.items() if wanted & set(ids)}
        assert covered == set(OFFICE_OP_TAXONOMY)

    def test_select_returns_canonical_order(self):
        tasks = select_subset("reduced-v1")
        assert {t.task_id for t in tasks} == set(REDUCED_V1)
        canonical = [t.task_id for t in OFFICE_TASKS]
        got = [t.task_id for t in tasks]
        assert got == sorted(got, key=canonical.index)

    def test_unknown_subset_raises(self):
        with pytest.raises(ValueError, match="unknown office-bench subset"):
            select_subset("no-such-subset")

    def test_unknown_task_id_in_subset_raises(self, monkeypatch):
        monkeypatch.setitem(SUBSETS, "broken", ["xlsx-total-formula", "not-a-task"])
        with pytest.raises(ValueError, match="unknown task ids"):
            select_subset("broken")

    def test_select_subset_of_full_suite(self):
        all_ids = {t.task_id for t in OFFICE_TASKS}
        assert set(REDUCED_V1) <= all_ids


class TestRunOfficeSubsetWiring:
    async def test_run_office_unknown_subset_fails_before_network(self, tmp_path):
        from fusion_bench.office_bench.runner import run_office

        with pytest.raises(ValueError, match="unknown office-bench subset"):
            await run_office(mlx_url="http://127.0.0.1:1/v1", model="m", out_dir=tmp_path, subset="bogus")
