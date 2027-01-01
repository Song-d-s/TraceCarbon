from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from tracecarbon.cli import main
from tracecarbon.retention import RetentionError, cutoff_from_now, parse_duration
from tracecarbon.schemas import (
    ResourceIdentity,
    SCICalculationRequest,
    SCIInputValue,
)
from tracecarbon.sci import calculate_sci
from tracecarbon.service import run_allocation

API = ResourceIdentity(container_id="c1", container_name="app", host_name="h1", service_name="api")
WORKER = ResourceIdentity(container_id="c1", container_name="app", host_name="h1", service_name="worker")


def _run_cli(capsys, *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _sci_request() -> SCICalculationRequest:
    return SCICalculationRequest(
        boundary="test boundary",
        functional_unit="request",
        r_value=10.0,
        period_start="2026-03-01T00:00:00Z",
        period_end="2026-03-02T00:00:00Z",
        energy=SCIInputValue(value=1.0, unit="kWh", source="fixture", evidence_class="measured"),
        carbon_intensity=SCIInputValue(
            value=100.0, unit="gCO2e/kWh", source="fixture", evidence_class="estimated"
        ),
    )


# ---------------------------------------------------------------------------
# duration/cutoff parsing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1s", timedelta(seconds=1)),
        ("90s", timedelta(seconds=90)),
        ("45m", timedelta(minutes=45)),
        ("12h", timedelta(hours=12)),
        ("30d", timedelta(days=30)),
        ("2w", timedelta(weeks=2)),
        (" 7d ", timedelta(days=7)),
    ],
)
def test_parse_duration_units(text, expected):
    assert parse_duration(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "0s", "10", "d", "-1d", "1.5h", "1d2h", "10x", "1D", "  ", "999999999999999999999999d"],
)
def test_parse_duration_rejects_invalid_or_zero_values(text):
    with pytest.raises((RetentionError, OverflowError)):
        parse_duration(text)


def test_cutoff_is_strictly_before_now_in_utc(t0):
    naive = t0.replace(tzinfo=None)
    assert cutoff_from_now(t0, "2h") == t0 - timedelta(hours=2)
    assert cutoff_from_now(naive, "2h") == t0 - timedelta(hours=2)


def test_parse_duration_non_string_rejected():
    with pytest.raises(RetentionError, match="older than value"):
        parse_duration(30)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# storage prune semantics
# ---------------------------------------------------------------------------


def _seed_mixed(db, make_observation, make_span, old: datetime, boundary: datetime, new: datetime):
    """Seed old / boundary / fresh rows across every pruned table.

    Returns the ids of the rows that must survive.
    """
    old_obs = make_observation(
        value=10.0, start=old - timedelta(seconds=10), end=old, target=API, source="old.src"
    )
    boundary_obs = make_observation(
        value=20.0,
        start=boundary - timedelta(seconds=10),
        end=boundary,
        target=API,
        source="boundary.src",
    )
    new_obs = make_observation(
        value=30.0, start=new - timedelta(seconds=10), end=new, target=API, source="new.src"
    )
    old_span = make_span(
        span_id="old-span",
        trace_id="t-old",
        resource=API,
        start=old - timedelta(seconds=5),
        end=old - timedelta(seconds=1),
    )
    boundary_span = make_span(
        span_id="boundary-span",
        trace_id="t-b",
        resource=API,
        start=boundary - timedelta(seconds=5),
        end=boundary,
    )
    new_span = make_span(
        span_id="new-span",
        trace_id="t-new",
        resource=API,
        start=new - timedelta(seconds=5),
        end=new,
    )
    db.insert_spans([old_span, boundary_span, new_span])
    db.insert_observations([old_obs, boundary_obs, new_obs])

    # Current allocations and unattributed slices for old, boundary and new windows.
    # Old window: fully covered -> only shares. Boundary window: fully covered.
    # New window: span covers half -> shares plus an unattributed slice.
    run_allocation(db, window_start=old - timedelta(seconds=10), window_end=old)
    run_allocation(db, window_start=boundary - timedelta(seconds=10), window_end=boundary)
    partial_span = make_span(
        span_id="partial",
        trace_id="t-partial",
        resource=API,
        start=new - timedelta(seconds=10),
        end=new - timedelta(seconds=5),
    )
    db.insert_spans([partial_span])
    run_allocation(db, window_start=new - timedelta(seconds=10), window_end=new)

    for created_at in (old, boundary, new):
        report = calculate_sci(_sci_request())
        db.save_sci_report(report.model_copy(update={"created_at": created_at}))
    return {
        "obs": (old_obs.observation_id, boundary_obs.observation_id, new_obs.observation_id),
        "spans": ("old-span", "boundary-span", "new-span", "partial"),
        "new_run_span": "partial",
    }


def test_prune_deletes_strictly_older_rows_and_derived_records(db, make_observation, make_span, t0):
    cutoff = t0 - timedelta(hours=1)
    old = cutoff - timedelta(hours=1)
    boundary = cutoff
    new = cutoff + timedelta(hours=1)
    ids = _seed_mixed(db, make_observation, make_span, old, boundary, new)

    # Three runs were created; the old-window run ages out, boundary/fresh remain.
    runs_before = db.allocation_runs()
    assert len(runs_before) == 3

    dry = db.prune(cutoff, dry_run=True)
    assert dry["dry_run"] is True and dry["vacuumed"] is False
    assert dry["total_rows"] == sum(dry["counts"].values()) > 0
    # Nothing changed by the dry run.
    assert db.count_spans() == 4
    assert len(db.export_observations()) == 3
    assert len(db.export_allocations()) > 0
    assert len(db.query_sci_reports()[0]) == 3

    result = db.prune(cutoff)
    assert result["dry_run"] is False and result["vacuumed"] is False
    assert result["counts"] == dry["counts"]
    assert result["total_rows"] == dry["total_rows"]

    # Old observation gone; boundary and fresh remain.
    obs_ids = {o.observation_id for o in db.export_observations()}
    assert obs_ids == set(ids["obs"][1:])
    # Old span gone; boundary/fresh/partial remain.
    span_ids = {s.span_id for s in db.all_spans()}
    assert span_ids == set(ids["spans"][1:])

    # No current allocation or unattributed slice may reference a missing observation.
    for record, obs in db.export_allocations():
        assert obs is not None
        assert set(record.observation_ids) <= obs_ids
    unattr = db.export_unattributed()
    assert all(row["observation_id"] in obs_ids for row in unattr)
    assert len(unattr) == 1
    # Boundary observation's share survives; old observation's share was removed.
    assert any(
        obs_id == ids["obs"][1]
        for record, obs in db.export_allocations()
        for obs_id in record.observation_ids
    )
    # Archived shares follow the same evidence: no archived share may reference a
    # removed observation or a removed run.
    surviving_runs = {run.run_id for run in db.allocation_runs()}
    for run in db.allocation_runs():
        archived, _total = db.query_allocation_history(run_id=run.run_id, limit=500)
        for record in archived:
            assert set(record.observation_ids) <= obs_ids
            assert record.run_id in surviving_runs
    archived_total = db.conn.execute("SELECT COUNT(*) AS c FROM allocation_history").fetchone()["c"]
    assert archived_total > 0
    assert dry["counts"]["allocation_history"] == result["counts"]["allocation_history"] > 0

    # The old-window run was removed; the other runs remain.
    run_ids = {run.run_id for run in db.allocation_runs()}
    assert len(run_ids) == 2
    assert all(run.window_end >= boundary for run in db.allocation_runs())

    # SCI reports: old removed, exact-boundary and fresh kept.
    reports = db.query_sci_reports()[0]
    assert len(reports) == 2
    assert all(r.created_at >= boundary for r in reports)

    # Idempotent: a second prune has nothing left to delete.
    second = db.prune(cutoff)
    assert second["total_rows"] == 0
    assert all(value == 0 for value in second["counts"].values())


def test_prune_removes_orphan_allocations_without_observation(db, make_observation, make_span, t0):
    _seed_mixed(db, make_observation, make_span, t0 - timedelta(hours=2), t0 - timedelta(hours=1), t0)
    db.conn.execute(
        "DELETE FROM observations WHERE observation_id = ?",
        (db.export_observations()[0].observation_id,),
    )
    db.conn.commit()
    # The deleted old observation leaves one orphaned current share; a prune before
    # that observation's window still removes it because its evidence is gone.
    cutoff = t0 - timedelta(hours=3)
    dry = db.prune(cutoff, dry_run=True)
    assert dry["counts"]["allocations"] == 1
    assert dry["counts"]["allocation_unattributed"] == 1
    assert dry["counts"]["allocation_history"] >= 1
    assert dry["counts"]["observations"] == 0
    orphan_pruned = db.prune(cutoff)
    assert orphan_pruned["counts"]["allocations"] == 1
    assert all(obs is not None for _record, obs in db.export_allocations())
    orphan_history = db.conn.execute(
        "SELECT COUNT(*) AS c FROM allocation_history "
        "WHERE observation_id NOT IN (SELECT observation_id FROM observations)"
    ).fetchone()["c"]
    assert orphan_history == 0
    # With a cutoff after everything, they are counted and removed even with no obs rows left.
    future = t0 + timedelta(days=1)
    result = db.prune(future)
    assert result["counts"]["allocations"] > 0
    assert result["counts"]["allocation_unattributed"] > 0
    assert result["counts"]["allocation_history"] > 0
    assert db.export_allocations() == []
    assert db.export_unattributed() == []
    assert db.conn.execute("SELECT COUNT(*) AS c FROM allocation_history").fetchone()["c"] == 0


def test_prune_removes_history_when_only_the_run_is_old(db, make_observation, make_span, t0):
    obs = make_observation(value=30.0, start=t0 - timedelta(seconds=30), end=t0, target=API, source="new.src")
    span = make_span(
        span_id="new-span",
        trace_id="t-new",
        resource=API,
        start=t0 - timedelta(seconds=30),
        end=t0,
    )
    db.insert_spans([span])
    db.insert_observations([obs])
    run_allocation(db, window_start=t0 - timedelta(seconds=30), window_end=t0)
    run = db.allocation_runs()[0]
    old_window_end = (t0 - timedelta(hours=2)).isoformat()
    # Simulate a run whose own window end is old while its observation is still fresh.
    db.conn.execute(
        "UPDATE allocation_runs SET window_end = ? WHERE run_id = ?", (old_window_end, run.run_id)
    )
    db.conn.commit()
    counts = db.prune_counts(t0 - timedelta(hours=1))
    assert counts["allocation_runs"] == 1
    assert counts["allocation_history"] > 0
    assert counts["observations"] == 0
    result = db.prune(t0 - timedelta(hours=1))
    assert result["counts"]["allocation_runs"] == 1
    assert result["counts"]["allocation_history"] > 0
    assert db.get_allocation_run(run.run_id) is None
    assert db.query_allocation_history(run_id=run.run_id, limit=100) == ([], 0)
    assert len(db.export_observations()) == 1


def test_prune_on_empty_database_and_vacuum(db, t0):
    dry = db.prune(t0, dry_run=True)
    assert dry["total_rows"] == 0
    assert set(dry["counts"]) == {
        "allocations",
        "allocation_unattributed",
        "allocation_history",
        "observations",
        "spans",
        "allocation_runs",
        "sci_reports",
    }
    result = db.prune(t0, vacuum=True)
    assert result["vacuumed"] is True
    assert result["total_rows"] == 0


def test_prune_vacuum_after_deleting_rows_keeps_database_usable(db, make_observation, make_span, t0):
    _seed_mixed(db, make_observation, make_span, t0 - timedelta(hours=2), t0 - timedelta(hours=1), t0)
    result = db.prune(t0 - timedelta(hours=1), vacuum=True)
    assert result["vacuumed"] is True and result["total_rows"] > 0
    # Boundary rows are kept along with the newer window.
    assert len(db.export_observations()) == 2
    assert db.schema_version() == 3
    # Writes still work after VACUUM.
    obs = make_observation(value=5.0, start=t0, end=t0 + timedelta(seconds=5), target=API)
    assert db.insert_observations([obs]) == (1, 0)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_prune_dry_run_then_real(tmp_path, capsys, make_observation, make_span, t0):
    db_path = str(tmp_path / "prune.db")
    from tracecarbon.storage import Database

    database = Database(db_path)
    database.migrate()
    _seed_mixed(
        database,
        make_observation,
        make_span,
        t0 - timedelta(days=10),
        t0 - timedelta(days=5),
        t0 - timedelta(days=1),
    )
    database.close()

    # Without --now the cutoff is relative to current time; use an explicit anchor for determinism.
    code, out, err = _run_cli(
        capsys,
        "prune",
        "--db",
        db_path,
        "--older-than",
        "7d",
        "--now",
        t0.isoformat(),
        "--dry-run",
    )
    assert code == 0 and err == ""
    summary = json.loads(out)
    assert summary["dry_run"] is True
    assert summary["older_than"] == "7d"
    assert summary["cutoff"] == (t0 - timedelta(days=7)).isoformat()
    assert summary["total_rows"] > 0

    code, out, err = _run_cli(capsys, "prune", "--db", db_path, "--older-than", "7d", "--now", t0.isoformat())
    assert code == 0
    summary = json.loads(out)
    assert summary["dry_run"] is False and summary["vacuumed"] is False
    assert "NOTE: pruning removes stored rows" in err
    assert "secure-delete" in err

    # Second run is a no-op.
    code, out, err = _run_cli(capsys, "prune", "--db", db_path, "--older-than", "7d", "--now", t0.isoformat())
    assert code == 0
    assert json.loads(out)["total_rows"] == 0

    code, out, err = _run_cli(
        capsys,
        "prune",
        "--db",
        db_path,
        "--older-than",
        "3650d",
        "--now",
        t0.isoformat(),
        "--vacuum",
    )
    assert code == 0
    assert json.loads(out)["vacuumed"] is True


def test_cli_prune_rejects_bad_duration_and_datetime(tmp_path, capsys):
    db_path = str(tmp_path / "prune-errors.db")
    code, out, err = _run_cli(capsys, "prune", "--db", db_path, "--older-than", "30")
    assert code == 2 and out == ""
    assert "error:" in err and "positive duration" in err

    code, out, err = _run_cli(capsys, "prune", "--db", db_path, "--older-than", "0d")
    assert code == 2 and out == ""
    assert "error:" in err

    code, out, err = _run_cli(capsys, "prune", "--db", db_path, "--older-than", "1d", "--now", "not-a-date")
    assert code == 2 and out == ""
    assert "error: --now must be an ISO-8601 datetime" in err

    with pytest.raises(SystemExit) as exc:
        _run_cli(capsys, "prune", "--db", db_path)
    assert exc.value.code == 2
    assert "required" in capsys.readouterr().err
