import json

import pytest

from fusion_bench.mining import hardcase


@pytest.fixture
def gw_rows():
    return [
        {"correlation_id": "c1", "retries": 0, "timeouts": 1, "error_5xx": 2},
        {"correlation_id": "c2", "retries": 3, "timeouts": 0, "error_5xx": 0},
        {"correlation_id": "c3", "retries": 0, "timeouts": 0, "error_5xx": 0},
        {"bad line marker": True},
    ]


@pytest.fixture
def outcomes():
    return [
        {"correlation_id": "c1", "outcome": "reverted", "repo": "fusion-code", "file_path": "a.py", "symptom": "s1"},
        {"correlation_id": "c2", "outcome": "edited_after_accept", "repo": "fusion-rag", "file": "b.py"},
        {"correlation_id": "c3", "outcome": "rejected", "repo": "x", "file_path": "c.py"},
        {"correlation_id": "c4", "outcome": "accepted", "repo": "x"},
        {"correlation_id": "c5", "outcome": "reverted", "repo": "y"},
    ]


class TestMineCandidates:
    def test_ranked_candidates_join_on_correlation_id(self, gw_rows, outcomes):
        candidates = hardcase.mine_candidates(outcomes, gw_rows)
        # c1 reverted (sev 3) with timeouts+5xx anomaly 1*0+1*2+2*2=6 -> 3*(1+6)=21
        # c2 edited_after_accept (sev 2) anomaly 3 -> 2*4=8
        # c3 rejected sev 1, zero anomaly -> dropped as noise
        # c4 accepted -> never a candidate; c5 reverted but no gateway rows -> still candidate
        ids = [c["correlation_id"] for c in candidates]
        assert ids == ["c1", "c2", "c5"]
        assert candidates[0]["rank_score"] == 21.0
        assert candidates[0]["evidence"]["timeouts"] == 1
        assert candidates[0]["evidence"]["error_5xx"] == 2

    def test_zero_effect_on_empty_sources(self):
        assert hardcase.mine_candidates([], []) == []

    def test_zero_effect_when_capture_off(self, tmp_path):
        # No outcomes dir, no gateway export -> zero candidates, no error.
        result = hardcase.run_mine(
            49, outcomes_dir=tmp_path / "none", gateway_export=tmp_path / "none.jsonl", out=tmp_path / "q.json"
        )
        assert result["candidates"] == 0
        queue = json.loads((tmp_path / "q.json").read_text())
        assert queue["candidate_count"] == 0
        assert queue["triage_required"] is True
        assert queue["auto_promotion"] is False

    def test_malformed_lines_skipped_not_fatal(self, tmp_path):
        p = tmp_path / "o.jsonl"
        p.write_text('{"correlation_id": "c1", "outcome": "reverted"}\nnot json\n\n')
        events = hardcase.load_outcome_events(p)
        assert len(events) == 1

    def test_triage_queue_no_auto_promotion(self, tmp_path, outcomes):
        out = tmp_path / "queue.json"
        hardcase.write_triage_queue(hardcase.mine_candidates(outcomes, []), 49, out)
        queue = json.loads(out.read_text())
        assert queue["triage_required"] and not queue["auto_promotion"]
        assert queue["candidates"][0]["correlation_id"]


class TestWeeklyAggregation:
    def test_daily_capture_files_filtered_by_iso_week(self, tmp_path):
        # fusion-code writes daily outcomes-YYYY-MM-DD.jsonl since the consent
        # layer went live; the miner must aggregate them by ISO week of `ts`.
        d = tmp_path / "outcomes"
        d.mkdir()
        (d / "outcomes-2026-12-02.jsonl").write_text(
            json.dumps({"ts": "2026-12-02T19:42:04Z", "correlation_id": "c1", "outcome": "reverted"})
            + "\n"
            + json.dumps({"ts": "2026-11-25T10:00:00Z", "correlation_id": "c-old", "outcome": "reverted"})
            + "\n"
            + "not json\n"
        )
        (d / "outcomes-2026-11-24.jsonl").write_text(
            json.dumps({"ts": "2026-11-24T10:00:00Z", "correlation_id": "c-w48", "outcome": "rejected"}) + "\n"
        )
        # ISO: 2026-12-02 -> week 49, 2026-11-24/25 -> week 48
        w49 = hardcase.load_outcome_events_for_week(d, 49)
        assert sorted(e["correlation_id"] for e in w49) == ["c1"]
        w48 = hardcase.load_outcome_events_for_week(d, 48)
        assert sorted(e["correlation_id"] for e in w48) == ["c-old", "c-w48"]

    def test_legacy_week_file_still_loaded(self, tmp_path):
        d = tmp_path / "outcomes"
        d.mkdir()
        (d / "week-49.jsonl").write_text(json.dumps({"correlation_id": "c-legacy", "outcome": "reverted"}) + "\n")
        events = hardcase.load_outcome_events_for_week(d, 49)
        assert [e["correlation_id"] for e in events] == ["c-legacy"]

    def test_bad_ts_skipped_not_fatal(self, tmp_path):
        d = tmp_path / "outcomes"
        d.mkdir()
        (d / "outcomes-2026-12-02.jsonl").write_text(
            json.dumps({"ts": "not-a-date", "correlation_id": "c-bad"})
            + "\n"
            + json.dumps({"ts": "2026-12-03T08:00:00Z", "correlation_id": "c-ok"})
            + "\n"
        )
        events = hardcase.load_outcome_events_for_week(d, 49)
        assert [e["correlation_id"] for e in events] == ["c-ok"]
