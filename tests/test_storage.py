import json
import sqlite3
from datetime import UTC, timedelta
from pathlib import Path

import pytest

from tracecarbon.allocation import CPU_TIME_POLICY_ID, allocate
from tracecarbon.schemas import (
    ResourceIdentity,
    SCICalculationRequest,
    SCIInputValue,
)
from tracecarbon.sci import calculate_sci
from tracecarbon.storage import MIGRATIONS, Database


def test_migration_is_idempotent_and_reports_schema_version(tmp_path: Path):
    db = Database(tmp_path / "m.db")
    db.migrate()
    db.migrate()
    assert db.schema_version() == 3
    tables = {
        r["name"] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    assert {
        "spans",
        "observations",
        "allocation_runs",
        "allocations",
        "allocation_history",
        "allocation_unattributed",
        "sci_reports",
        "schema_migrations",
    } <= tables
    assert db.conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    db.close()


def test_span_insert_deduplicates_on_span_id(db: Database, make_span):
    span = make_span(span_id="dup", trace_id="t1")
    assert db.insert_spans([span]) == 1
    # Same span_id, different content: INSERT OR IGNORE keeps the first copy.
    altered = make_span(span_id="dup", trace_id="t2", name="changed")
    assert db.insert_spans([altered]) == 0
    stored = db.trace_spans("t1")
    assert len(stored) == 1 and stored[0].name == "op"
    assert db.trace_spans("t2") == []
    assert db.count_spans() == 1


def test_span_roundtrip_preserves_identity_and_attributes(db: Database, make_span, t0):
    span = make_span(
        attributes={"http.request.method": "POST", "http.response.status_code": 201, "nested": {"a": 1}},
        resource=ResourceIdentity(
            container_id="docker://ctr-9",
            container_name="api",
            host_name="node-9",
            service_name="checkout",
            k8s_pod_name="checkout-0",
            process_pid=77,
        ),
    )
    db.insert_spans([span])
    loaded = db.trace_spans(span.trace_id)[0]
    assert loaded.span_id == span.span_id
    assert loaded.attributes == span.attributes
    assert loaded.resource.container_id == "ctr-9"
    assert loaded.resource.k8s_pod_name == "checkout-0"
    assert loaded.resource.process_pid == 77
    assert loaded.start_time == t0


def test_allocations_replace_previous_records_for_same_observations(
    db: Database, make_observation, make_span, t0
):
    obs = make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    span = make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=5))
    db.insert_spans([span])
    db.insert_observations([obs])
    records, run = allocate([obs], [span])
    db.replace_allocations([obs.observation_id], records, run)
    assert len(db.query_allocations(limit=100)[0]) == 1
    # Re-running the same observation does not duplicate allocation rows.
    records2, run2 = allocate([obs], [span])
    db.replace_allocations([obs.observation_id], records2, run2)
    allocations, total = db.query_allocations(limit=100)
    assert total == 1
    assert allocations[0].allocated_joules == pytest.approx(30.0)
    assert allocations[0].run_id == run2.run_id
    runs = db.allocation_runs(limit=10)
    # Both runs stay in the audit history; the second is the latest.
    assert len(runs) == 2
    assert runs[0].run_id == run2.run_id
    assert db.conn.execute("SELECT COUNT(*) AS c FROM allocation_runs").fetchone()["c"] == 2
    # Both runs' per-span shares are archived, even though only the latest is current.
    first_history, first_total = db.query_allocation_history(run_id=run.run_id, limit=100)
    second_history, second_total = db.query_allocation_history(run_id=run2.run_id, limit=100)
    assert first_total == 1 and second_total == 1
    assert first_history[0].run_id == run.run_id
    assert second_history[0].run_id == run2.run_id
    assert first_history[0].allocation_id != second_history[0].allocation_id
    # Re-writing the same record objects is idempotent in the archive.
    db.replace_allocations([obs.observation_id], records2, run2)
    assert db.conn.execute("SELECT COUNT(*) AS c FROM allocation_history").fetchone()["c"] == 2


def test_allocations_switch_policy_without_double_counting(db: Database, make_observation, make_span, t0):
    obs = make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    span = make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=10))
    db.insert_spans([span])
    db.insert_observations([obs])
    equal_records, equal_run = allocate([obs], [span])
    db.replace_allocations([obs.observation_id], equal_records, equal_run)

    weighted_records, weighted_run = allocate([obs], [span], policy=CPU_TIME_POLICY_ID)
    db.replace_allocations([obs.observation_id], weighted_records, weighted_run)

    # Only the latest policy's shares remain for the touched observation; no sum doubles to 120 J.
    allocations, total = db.query_allocations(limit=100)
    assert total == 1
    assert allocations[0].policy == CPU_TIME_POLICY_ID
    assert allocations[0].policy_parameters["weight_unit"] == "ms"
    assert allocations[0].allocated_joules == pytest.approx(60.0)
    by_equal, equal_total = db.query_allocations(policy="concurrent-equal-share/v1", limit=100)
    assert equal_total == 0 and by_equal == []
    by_weighted, weighted_total = db.query_allocations(policy=CPU_TIME_POLICY_ID, limit=100)
    assert weighted_total == 1
    assert by_weighted[0].run_id == weighted_run.run_id
    # Both runs remain in the append-only run history.
    assert len(db.allocation_runs(limit=10)) == 2
    # Per-run archived shares keep the replaced policy's result for its own run only.
    equal_history, equal_history_total = db.query_allocation_history(run_id=equal_run.run_id, limit=100)
    weighted_history, weighted_history_total = db.query_allocation_history(
        run_id=weighted_run.run_id, limit=100
    )
    assert equal_history_total == 1 and weighted_history_total == 1
    assert equal_history[0].policy == "concurrent-equal-share/v1"
    assert equal_history[0].allocated_joules == pytest.approx(60.0)
    assert weighted_history[0].policy == CPU_TIME_POLICY_ID
    assert weighted_history[0].allocated_joules == pytest.approx(60.0)
    filtered, filtered_total = db.query_allocation_history(
        run_id=equal_run.run_id, policy="concurrent-equal-share/v1", limit=100
    )
    assert filtered_total == 1 and filtered[0].allocation_id == equal_history[0].allocation_id
    none, none_total = db.query_allocation_history(
        run_id=equal_run.run_id, policy=CPU_TIME_POLICY_ID, limit=100
    )
    assert none == [] and none_total == 0


def test_allocation_runs_with_equal_timestamps_list_newest_insert_first(
    db: Database, make_observation, make_span, t0
):
    # Regression: on coarse clocks two runs can share created_at; the later-inserted run
    # must still be reported as the latest one (deterministic rowid tie-break).
    obs = make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    span = make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=5))
    db.insert_spans([span])
    db.insert_observations([obs])
    records1, run1 = allocate([obs], [span])
    db.replace_allocations([obs.observation_id], records1, run1)
    records2, run2 = allocate([obs], [span])
    db.replace_allocations([obs.observation_id], records2, run2)
    fixed = run1.created_at.isoformat()
    db.conn.execute("UPDATE allocation_runs SET created_at = ?", (fixed,))
    runs = db.allocation_runs(limit=10)
    assert [r.run_id for r in runs] == [run2.run_id, run1.run_id]


def test_query_allocations_filters_and_pagination(db: Database, make_observation, make_span, t0):
    observations = [make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))]
    spans = [
        make_span(span_id="a1", trace_id="t1", start=t0, end=t0 + timedelta(seconds=10)),
        make_span(span_id="a2", trace_id="t2", start=t0, end=t0 + timedelta(seconds=10)),
    ]
    records, run = allocate(observations, spans)
    db.insert_spans(spans)
    db.insert_observations(observations)
    db.replace_allocations([observations[0].observation_id], records, run)
    by_trace, total = db.query_allocations(trace_id="t1", limit=100)
    assert total == 1 and by_trace[0].span_id == "a1"
    by_service, total = db.query_allocations(service="svc", limit=100)
    assert total == 2
    page1, total = db.query_allocations(limit=1, offset=0)
    page2, _ = db.query_allocations(limit=1, offset=1)
    assert total == 2
    assert {page1[0].span_id, page2[0].span_id} == {"a1", "a2"}
    assert db.query_allocations(trace_id="missing", limit=10) == ([], 0)


def test_get_allocation_run_and_history_pagination(db: Database, make_observation, make_span, t0):
    observations = [make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))]
    spans = [
        make_span(span_id="a1", trace_id="t1", start=t0, end=t0 + timedelta(seconds=10)),
        make_span(span_id="a2", trace_id="t2", start=t0, end=t0 + timedelta(seconds=10)),
    ]
    records, run = allocate(observations, spans)
    db.insert_spans(spans)
    db.insert_observations(observations)
    db.replace_allocations([observations[0].observation_id], records, run)
    stored = db.get_allocation_run(run.run_id)
    assert stored is not None and stored.run_id == run.run_id
    assert db.get_allocation_run("alr_missing") is None
    page1, total = db.query_allocation_history(run_id=run.run_id, limit=1, offset=0)
    page2, _ = db.query_allocation_history(run_id=run.run_id, limit=1, offset=1)
    assert total == 2
    assert {page1[0].span_id, page2[0].span_id} == {"a1", "a2"}
    assert db.query_allocation_history(run_id="alr_missing", limit=10) == ([], 0)
    assert db.query_allocation_history(run_id=run.run_id, service="svc", limit=10)[1] == 2
    assert db.query_allocation_history(run_id=run.run_id, service="other", limit=10) == ([], 0)


def test_sci_report_roundtrip_and_listing(db: Database):
    request = SCICalculationRequest(
        boundary="unit test boundary",
        functional_unit="request",
        r_value=10,
        period_start="2026-03-01T00:00:00Z",
        period_end="2026-03-02T00:00:00Z",
        energy=SCIInputValue(value=1, unit="kWh", source="fixture", evidence_class="measured"),
        carbon_intensity=SCIInputValue(
            value=100, unit="gCO2e/kWh", source="fixture", evidence_class="measured"
        ),
        embodied=None,
    )
    report = calculate_sci(request)
    db.save_sci_report(report)
    loaded = db.get_sci_report(report.report_id)
    assert loaded is not None
    assert loaded.report_sha256 == report.report_sha256
    assert loaded.status == "incomplete"
    listed, total = db.query_sci_reports(limit=10)
    assert total == 1
    assert [r.report_id for r in listed] == [report.report_id]
    assert db.get_sci_report("missing") is None
    assert db.query_sci_reports(limit=10, offset=5) == ([], 1)


def test_observation_filters(db: Database, make_observation, t0):

    early = make_observation(
        start=t0,
        end=t0 + timedelta(seconds=10),
        source="s.early",
        target=ResourceIdentity(host_name="h1"),
    )
    late = make_observation(
        start=t0 + timedelta(hours=2),
        end=t0 + timedelta(hours=2, seconds=10),
        source="s.late",
        target=ResourceIdentity(host_name="other-host"),
    )
    db.insert_observations([early, late])
    assert db.query_observations(source="s.early")[1] == 1
    assert len(db.all_observations(start=t0.astimezone(UTC) + timedelta(hours=1))) == 1
    assert len(db.all_observations(end=t0 + timedelta(hours=1))) == 1


def test_v1_database_migrates_and_backfills_current_unattributed(
    tmp_path: Path, make_observation, make_span, t0
):
    path = tmp_path / "legacy.db"
    raw = sqlite3.connect(path)
    raw.executescript(MIGRATIONS[0][2])
    raw.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    raw.execute("INSERT INTO schema_migrations VALUES (1, 'initial schema', ?)", (t0.isoformat(),))
    raw.commit()
    raw.close()

    legacy = Database(path)
    obs = make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    span = make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=5))
    legacy.insert_spans([span])
    legacy.insert_observations([obs])
    records, run = allocate([obs], [span])
    assert len(records) == 1 and len(run.unattributed) == 1
    # Simulate v1 storage: run history and current shares exist, the unattributed table does not.
    legacy.conn.execute(
        "INSERT INTO allocation_runs(run_id, policy, window_start, window_end, created_at, payload) "
        "VALUES (?,?,?,?,?,?)",
        (
            run.run_id,
            run.policy,
            run.window_start.isoformat(),
            run.window_end.isoformat(),
            run.created_at.isoformat(),
            run.model_dump_json(),
        ),
    )
    for r in records:
        legacy.conn.execute(
            """
            INSERT INTO allocations(
                allocation_id, run_id, policy, policy_version, observation_id, trace_id, span_id,
                service_name, target_basis, allocated_joules, allocated_unit, evidence_class, basis,
                inputs, quality, assumptions, limitations, engine_version, computed_at, payload
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                r.allocation_id,
                r.run_id,
                r.policy,
                r.policy_version,
                r.observation_ids[0],
                r.trace_id,
                r.span_id,
                r.service_name,
                r.target_basis.value,
                r.allocated_joules,
                r.allocated_unit,
                r.evidence_class.value,
                r.basis,
                json.dumps(r.inputs, default=str),
                r.quality.model_dump_json(),
                json.dumps(r.assumptions),
                json.dumps(r.limitations),
                r.engine_version,
                r.computed_at.isoformat(),
                r.model_dump_json(),
            ),
        )
    legacy.conn.commit()
    legacy.close()

    upgraded = Database(path)
    assert upgraded.migrate() == [2, 3]
    assert upgraded.schema_version() == 3
    row = upgraded.conn.execute("SELECT * FROM allocation_unattributed").fetchone()
    assert row["observation_id"] == obs.observation_id
    assert row["run_id"] == run.run_id
    assert row["policy"] == run.policy
    assert row["policy_version"] == run.policy_version
    assert row["service_name"] == run.unattributed[0].service_name
    assert row["joules"] == pytest.approx(30.0)
    # The migration also archives the shares that were current at upgrade time.
    archived, total = upgraded.query_allocation_history(run_id=run.run_id)
    assert total == len(records)
    assert [r.allocation_id for r in archived] == [r.allocation_id for r in records]
    assert archived[0].run_id == run.run_id
    upgraded.close()


def test_replace_allocations_clears_stale_unattributed_slice(db: Database, make_observation, make_span, t0):
    obs = make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    short = make_span(span_id="short", start=t0, end=t0 + timedelta(seconds=5))
    full = make_span(span_id="full", start=t0, end=t0 + timedelta(seconds=10))
    db.insert_spans([short, full])
    db.insert_observations([obs])

    records, run = allocate([obs], [short])
    db.replace_allocations([obs.observation_id], records, run)
    assert len(run.unattributed) == 1
    count = db.conn.execute("SELECT COUNT(*) AS c FROM allocation_unattributed").fetchone()["c"]
    assert count == 1

    # A rerun that covers the whole observation leaves no unattributed slice behind.
    records2, run2 = allocate([obs], [full])
    assert run2.unattributed == []
    db.replace_allocations([obs.observation_id], records2, run2)
    assert db.conn.execute("SELECT COUNT(*) AS c FROM allocation_unattributed").fetchone()["c"] == 0
    assert db.allocation_runs(limit=10)[0].run_id == run2.run_id
