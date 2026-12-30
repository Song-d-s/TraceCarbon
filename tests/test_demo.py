from datetime import UTC, datetime

import pytest

from tracecarbon.demo import clear_demo_data, seed_demo
from tracecarbon.schemas import EvidenceClass
from tracecarbon.service import overview

NOW = datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC)


def test_seed_is_deterministic_for_fixed_inputs(tmp_path):
    from tracecarbon.storage import Database

    a = Database(tmp_path / "a.db")
    a.migrate()
    b = Database(tmp_path / "b.db")
    b.migrate()
    ra = seed_demo(a, now=NOW, windows=3, window_minutes=2, seed=42)
    rb = seed_demo(b, now=NOW, windows=3, window_minutes=2, seed=42)
    for key in (
        "seeded",
        "synthetic",
        "spans",
        "traces",
        "storefront_traces",
        "observations",
        "observation_energy_joules",
        "allocated_joules",
        "window_start",
        "window_end",
    ):
        assert ra[key] == rb[key], key
    assert ra["seeded"] is True and ra["synthetic"] is True
    assert ra["window_start"] == "2026-03-01T11:54:00+00:00"
    assert ra["window_end"] == "2026-03-01T12:00:00+00:00"
    assert ra["observations"] == 3
    # Every stored observation is synthetic; nothing pretends to be a measurement.
    assert all(o.evidence_class == EvidenceClass.synthetic for o in a.all_observations())
    # Every span carries the synthetic resource marker.
    assert all(s.resource_attributes.get("demo.data") == "synthetic" for s in a.all_spans())
    assert ra["allocation_run"]["spans_allocated"] > 0
    assert 0 < ra["allocation_run"]["conservation_ratio"] < 1
    assert len(ra["sci_reports"]) == 2

    ov = overview(a)
    assert ov["synthetic_data_present"] is True
    assert "SYNTHETIC" in ov["synthetic_notice"]
    assert ov["totals"]["sci_reports"] == 2
    assert ov["totals"]["sci_reports_complete"] == 1
    complete = a.get_sci_report(ra["sci_reports"][0])
    incomplete = a.get_sci_report(ra["sci_reports"][1])
    assert complete is not None and complete.status == "complete"
    assert complete.result is not None
    assert complete.result.unit == "gCO2e per API request"
    assert "SYNTHETIC DEMO" in complete.inputs.boundary
    assert incomplete is not None and incomplete.status == "incomplete"
    assert incomplete.missing_inputs == ["embodied emissions (M)"]
    assert incomplete.result is None
    a.close()
    b.close()


def test_different_seed_changes_fixture_values(tmp_path):
    from tracecarbon.storage import Database

    a = Database(tmp_path / "a.db")
    a.migrate()
    b = Database(tmp_path / "b.db")
    b.migrate()
    ra = seed_demo(a, now=NOW, windows=2, window_minutes=2, seed=1)
    rb = seed_demo(b, now=NOW, windows=2, window_minutes=2, seed=2)
    assert ra["observation_energy_joules"] != rb["observation_energy_joules"]
    a.close()
    b.close()


def test_reseeding_without_reset_refuses_to_destroy_data(db):
    first = seed_demo(db, now=NOW, windows=2, window_minutes=2, seed=42)
    assert first["seeded"] is True
    spans_before = db.count_spans()
    second = seed_demo(db, now=NOW, windows=4, window_minutes=2, seed=42)
    assert second["seeded"] is False
    assert "reset" in second["reason"]
    assert db.count_spans() == spans_before

    third = seed_demo(db, now=NOW, windows=2, window_minutes=2, seed=42, reset=True)
    assert third["seeded"] is True
    # reset replaced the data rather than adding to it
    assert db.count_spans() == first["spans"]
    assert db.conn.execute("SELECT COUNT(*) AS c FROM observations").fetchone()["c"] == first["observations"]
    assert db.conn.execute("SELECT COUNT(*) AS c FROM allocation_runs").fetchone()["c"] == 1
    assert db.conn.execute("SELECT COUNT(*) AS c FROM sci_reports").fetchone()["c"] == 2


def test_clear_demo_data_removes_all_rows_but_keeps_schema(db):
    seed_demo(db, now=NOW, windows=2, window_minutes=2, seed=42)
    clear_demo_data(db)
    for table in (
        "spans",
        "observations",
        "allocations",
        "allocation_unattributed",
        "allocation_runs",
        "sci_reports",
    ):
        assert db.conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"] == 0
    assert db.schema_version() == 2


def test_invalid_windows_are_rejected(db):
    with pytest.raises(ValueError):
        seed_demo(db, now=NOW, windows=0)
    with pytest.raises(ValueError):
        seed_demo(db, now=NOW, window_minutes=0)
