from datetime import UTC, datetime, timedelta

import pytest

from tracecarbon.adapters.synthetic import DEMO_TARGET, generate_demo_observations
from tracecarbon.service import observation_correlation, observation_coverage
from tracecarbon.storage import Database

START = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def _db(tmp_path) -> Database:
    db = Database(tmp_path / "service.db")
    db.migrate()
    return db


def test_observation_coverage_reports_gap_between_windows(tmp_path):
    db = _db(tmp_path)
    obs = generate_demo_observations(START, windows=4, window_minutes=5, seed=7)
    # Drop the third window (12:10-12:15). Another container's series must not fill it.
    db.insert_observations([obs[0], obs[1], obs[3]])
    other_target = DEMO_TARGET.model_copy(update={"container_id": "ctr-other"})
    other = generate_demo_observations(START, windows=4, window_minutes=5, seed=7, target=other_target)
    db.insert_observations(other)

    cov = observation_coverage(obs[0], db.all_observations())
    assert cov["series_observations"] == 3
    assert cov["missing_intervals_total"] == 1
    assert cov["missing_intervals_truncated"] is False
    gap = cov["missing_intervals"][0]
    assert gap["start"] == "2026-03-01T12:10:00+00:00"
    assert gap["end"] == "2026-03-01T12:15:00+00:00"
    assert gap["duration_seconds"] == 300.0
    assert cov["covered_seconds"] == 900.0
    assert cov["missing_seconds"] == 300.0
    # Series spans 12:00-12:20 = 1200 s; nothing is claimed before or after.
    assert cov["series_start"] == "2026-03-01T12:00:00+00:00"
    assert cov["series_end"] == "2026-03-01T12:20:00+00:00"
    assert cov["coverage_ratio"] == pytest.approx(0.75)
    assert cov["series"]["target"]["container_id"] == "ctr-storefront-01"


def test_observation_coverage_merges_touching_and_overlapping_windows(tmp_path):
    db = _db(tmp_path)
    obs = generate_demo_observations(START, windows=3, window_minutes=5, seed=1)
    overlapping = obs[1].model_copy(
        update={
            "observation_id": "obs-overlap",
            "period_start": START + timedelta(minutes=3),
            "period_end": START + timedelta(minutes=10),
        }
    )
    # 12:00-12:05, 12:03-12:10 (overlapping) and 12:10-12:15 (touching, half-open)
    db.insert_observations([obs[0], overlapping, obs[2]])
    cov = observation_coverage(obs[0], db.all_observations())
    assert cov["series_observations"] == 3
    assert cov["missing_intervals"] == []
    assert cov["missing_seconds"] == 0.0
    assert cov["covered_seconds"] == 900.0  # 12:00-12:15, overlap counted once
    assert cov["coverage_ratio"] == pytest.approx(1.0)


def test_observation_correlation_lists_traces_and_counts_spans(tmp_path):
    from tracecarbon.demo import seed_demo

    db = _db(tmp_path)
    seed_demo(db, now=START + timedelta(minutes=30), windows=4, window_minutes=5, seed=42)
    observations = db.all_observations()
    details = [observation_correlation(db, o) for o in observations]
    correlated = [d for d in details if d["correlated_spans"] > 0]
    assert correlated, "seeded demo must correlate at least one observation to spans"
    detail = correlated[0]
    assert len(detail["traces"]) == min(detail["traces_total"], 20)
    assert detail["traces_truncated"] == (detail["traces_total"] > 20)
    trace = detail["traces"][0]
    assert trace["trace_id"] and set(trace["trace_id"]) != {"0"}
    assert trace["correlated_spans"] >= 1
    assert trace["span_count"] >= trace["correlated_spans"]
    assert trace["services"]
    # Every listed trace is a real stored trace.
    stored_ids = {s.trace_id for s in db.all_spans()}
    assert {t["trace_id"] for t in detail["traces"]} <= stored_ids
    # An observation with no matching spans still returns the full shape.
    empty = next((d for d in details if d["correlated_spans"] == 0), None)
    if empty is not None:
        assert empty["traces"] == []
        assert empty["traces_total"] == 0


def test_observation_correlation_is_empty_on_empty_database(tmp_path):
    db = _db(tmp_path)
    obs = generate_demo_observations(START, windows=1, window_minutes=5, seed=3)[0]
    db.insert_observations([obs])
    res = observation_correlation(db, obs)
    assert res["correlated_spans"] == 0
    assert res["ambiguous_spans"] == 0
    assert res["traces_total"] == 0
    assert res["traces"] == []
