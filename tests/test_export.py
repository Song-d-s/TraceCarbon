from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from tracecarbon.allocation import CPU_TIME_POLICY_ID, AllocationPolicyError
from tracecarbon.api import create_app
from tracecarbon.cli import main
from tracecarbon.export import (
    ALLOCATION_COLUMNS,
    OBSERVATION_COLUMNS,
    UNATTRIBUTED_COLUMNS,
)
from tracecarbon.schemas import (
    ALLOCATION_POLICY_ID,
    MeasurementMethod,
    MeasurementType,
    RawReference,
    ResourceIdentity,
)
from tracecarbon.service import (
    export_allocations_csv,
    export_observations_csv,
    export_unattributed_csv,
    run_allocation,
)

API = ResourceIdentity(container_id="c1", container_name="app", host_name="h1", service_name="api")
WORKER = ResourceIdentity(container_id="c1", container_name="app", host_name="h1", service_name="worker")


def _rows(text: str) -> tuple[list[str], list[dict[str, str]]]:
    reader = csv.DictReader(io.StringIO(text, newline=""))
    return list(reader.fieldnames or []), list(reader)


def _seed_two_windows(db, make_observation, make_span, t0):
    obs1 = make_observation(
        value=100.0, unit="J", start=t0, end=t0 + timedelta(seconds=10), target=API, source="src.a"
    )
    obs2 = make_observation(
        value=60.0,
        unit="J",
        start=t0 + timedelta(seconds=20),
        end=t0 + timedelta(seconds=30),
        target=API,
        source="src.a",
    )
    spans = [
        make_span(
            span_id="a1",
            trace_id="t1",
            service="api",
            resource=API,
            start=t0,
            end=t0 + timedelta(seconds=10),
        ),
        make_span(
            span_id="w1",
            trace_id="t2",
            service="worker",
            resource=WORKER,
            start=t0,
            end=t0 + timedelta(seconds=10),
        ),
        make_span(
            span_id="a2",
            trace_id="t3",
            service="api",
            resource=API,
            start=t0 + timedelta(seconds=20),
            end=t0 + timedelta(seconds=25),
        ),
    ]
    db.insert_spans(spans)
    db.insert_observations([obs1, obs2])
    return obs1, obs2


def _run_cli(capsys, *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# ---------------------------------------------------------------------------
# serialization
# ---------------------------------------------------------------------------


def test_observation_csv_has_fixed_columns_and_exact_escaping(db, make_observation, t0):
    obs = make_observation(
        value=12.5,
        unit="W",
        mtype=MeasurementType.power,
        start=t0,
        end=t0 + timedelta(seconds=30),
        target=ResourceIdentity(
            container_id="c1",
            container_name="app, with comma",
            host_name='hôte-"naïve"\nline2',
            service_name="api",
        ),
        source="power,source",
        method=MeasurementMethod.measured_platform_telemetry,
        direct=True,
        grade="high",
        warnings=["first, warning", "second"],
    ).model_copy(
        update={
            "collection_method": 'méthode "quoted", line\nbreak',
            "raw_reference": RawReference(
                source_file="f.csv", row=2, imported_from="cli", extra={"z": 1, "a": "é"}
            ),
        }
    )
    db.insert_observations([obs])

    text = export_observations_csv(db)
    assert "\r" not in text
    assert text.endswith("\n")
    columns, rows = _rows(text)
    assert columns == list(OBSERVATION_COLUMNS)
    assert len(rows) == 1
    row = rows[0]
    assert row["observation_id"] == obs.observation_id
    assert row["measurement_type"] == "power"
    assert row["value"] == "12.5" and row["unit"] == "W"
    # Normalized power stays power (W); the export does not derive window energy.
    assert row["normalized_value"] == "12.5" and row["normalized_unit"] == "W"
    assert row["window_duration_seconds"] == "30.0"
    assert row["direct_measurement"] == "true"
    assert row["method"] == "measured_platform_telemetry"
    assert row["evidence_class"] == "measured"
    assert row["quality_grade"] == "high"
    assert json.loads(row["quality_warnings"]) == ["first, warning", "second"]
    assert row["source"] == "power,source"
    assert row["collection_method"] == 'méthode "quoted", line\nbreak'
    assert row["container_name"] == "app, with comma"
    assert row["host_name"] == 'hôte-"naïve"\nline2'
    assert row["service_name"] == "api"
    assert row["target_label"] == "container/app, with comma"
    assert json.loads(row["raw_extra"]) == {"a": "é", "z": 1}
    assert row["raw_row"] == "2"
    assert row["raw_imported_from"] == "cli"
    assert datetime.fromisoformat(row["period_start"]) == t0
    assert datetime.fromisoformat(row["period_end"]) == t0 + timedelta(seconds=30)
    assert "allocated_joules" not in columns and "sci_value" not in columns


def test_empty_exports_are_header_only(db):
    for text, columns in (
        (export_observations_csv(db), OBSERVATION_COLUMNS),
        (export_allocations_csv(db), ALLOCATION_COLUMNS),
        (export_unattributed_csv(db), UNATTRIBUTED_COLUMNS),
    ):
        assert text == ",".join(columns) + "\n"
        header, rows = _rows(text)
        assert header == list(columns)
        assert rows == []


def test_observation_export_is_deterministic_and_ordered_by_window(db, make_observation, t0):
    later = make_observation(
        value=20.0, start=t0 + timedelta(seconds=100), end=t0 + timedelta(seconds=160), source="s2"
    )
    earlier = make_observation(value=10.0, start=t0, end=t0 + timedelta(seconds=60), source="s1")
    # Insert in reverse window order; export order must follow the window, then id.
    db.insert_observations([later, earlier])

    first = export_observations_csv(db)
    second = export_observations_csv(db)
    assert first == second
    _, rows = _rows(first)
    assert [r["source"] for r in rows] == ["s1", "s2"]
    assert [r["observation_id"] for r in rows] == [earlier.observation_id, later.observation_id]


# ---------------------------------------------------------------------------
# allocations and unattributed slices
# ---------------------------------------------------------------------------


def test_allocation_export_joins_observation_and_labels_policy(db, make_observation, make_span, t0):
    obs1, obs2 = _seed_two_windows(db, make_observation, make_span, t0)
    run, _records = run_allocation(db)

    alloc_text = export_allocations_csv(db)
    columns, rows = _rows(alloc_text)
    assert columns == list(ALLOCATION_COLUMNS)
    assert len(rows) > 0
    by_span = {r["span_id"]: r for r in rows}
    assert set(by_span) == {"a1", "w1", "a2"}
    # Ordered by observation window first, so a1/w1 (window 1) precede a2 (window 2).
    assert [r["span_id"] for r in rows][:2] == ["a1", "w1"]
    assert all(r["policy"] == ALLOCATION_POLICY_ID for r in rows)
    assert all(r["run_id"] == run.run_id for r in rows)
    assert all(r["evidence_class"] == "allocated" for r in rows)
    assert all(r["target_basis"] == "container_id" for r in rows)
    a1 = by_span["a1"]
    assert json.loads(a1["observation_ids"]) == [obs1.observation_id]
    assert a1["observation_source"] == "src.a"
    assert a1["observation_evidence_class"] == "measured"
    assert a1["observation_measurement_type"] == "energy"
    assert a1["observation_normalized_unit"] == "J"
    assert datetime.fromisoformat(a1["observation_period_start"]) == obs1.period_start
    assert datetime.fromisoformat(a1["observation_period_end"]) == obs1.period_end
    assert float(a1["allocated_joules"]) == pytest.approx(50.0)
    assert float(a1["allocated_kwh"]) == pytest.approx(50.0 / 3_600_000.0)
    assert a1["allocated_unit"] == "J"
    assert json.loads(a1["policy_parameters"]) == {}
    assert json.loads(a1["inputs"])["span_weight_source"] == "equal"
    assert json.loads(a1["quality_warnings"]) == []
    assert a1["computed_at"] and a1["engine_version"]

    unattr_text = export_unattributed_csv(db)
    u_columns, u_rows = _rows(unattr_text)
    assert u_columns == list(UNATTRIBUTED_COLUMNS)
    assert len(u_rows) == 1
    assert u_rows[0]["observation_id"] == obs2.observation_id
    assert u_rows[0]["service_name"] == "api"  # observation target's label, per breakdown semantics
    assert u_rows[0]["policy"] == ALLOCATION_POLICY_ID
    assert u_rows[0]["run_id"] == run.run_id
    assert float(u_rows[0]["unattributed_joules"]) == pytest.approx(30.0)
    assert float(u_rows[0]["unattributed_kwh"]) == pytest.approx(30.0 / 3_600_000.0)
    assert u_rows[0]["observation_source"] == "src.a"
    assert u_rows[0]["observation_measurement_type"] == "energy"
    assert u_rows[0]["observation_evidence_class"] == "measured"


def test_allocation_export_is_current_state_and_policy_isolated(db, make_observation, make_span, t0):
    _seed_two_windows(db, make_observation, make_span, t0)
    run_allocation(db)
    default_rows = _rows(export_allocations_csv(db))[1]
    assert {r["policy"] for r in default_rows} == {ALLOCATION_POLICY_ID}

    run, _ = run_allocation(db, policy=CPU_TIME_POLICY_ID)
    current = _rows(export_allocations_csv(db))[1]
    assert {r["policy"] for r in current} == {CPU_TIME_POLICY_ID}
    assert {r["run_id"] for r in current} == {run.run_id}
    first = current[0]
    params = json.loads(first["policy_parameters"])
    assert params["weight_unit"] == "ms"
    assert params["fallback_weight_basis"] == "span_duration_ms"
    assert json.loads(first["inputs"])["span_weight_source"] == "duration_proxy"

    # Filtering for the replaced policy yields only the header, not stale history.
    replaced = export_allocations_csv(db, policy=ALLOCATION_POLICY_ID)
    assert replaced == ",".join(ALLOCATION_COLUMNS) + "\n"
    filtered = _rows(export_allocations_csv(db, policy=CPU_TIME_POLICY_ID))[1]
    assert len(filtered) == len(current)
    with pytest.raises(AllocationPolicyError):
        export_allocations_csv(db, policy="no-such-policy/v9")
    with pytest.raises(AllocationPolicyError):
        export_unattributed_csv(db, policy="no-such-policy/v9")


def test_export_filters_window_service_and_source(db, make_observation, make_span, t0):
    obs1, obs2 = _seed_two_windows(db, make_observation, make_span, t0)
    run_allocation(db)

    # Window filter selects overlapping observations and keeps each full stored window.
    windowed = _rows(export_observations_csv(db, start=t0 + timedelta(seconds=15)))[1]
    assert [r["observation_id"] for r in windowed] == [obs2.observation_id]
    assert datetime.fromisoformat(windowed[0]["period_start"]) == obs2.period_start
    assert datetime.fromisoformat(windowed[0]["period_end"]) == obs2.period_end

    assert len(_rows(export_observations_csv(db, service="api"))[1]) == 2
    assert _rows(export_observations_csv(db, service="worker"))[1] == []
    assert len(_rows(export_observations_csv(db, evidence_class="measured"))[1]) == 2
    assert _rows(export_observations_csv(db, evidence_class="synthetic"))[1] == []
    assert len(_rows(export_observations_csv(db, measurement_type="energy"))[1]) == 2
    assert _rows(export_observations_csv(db, measurement_type="power"))[1] == []
    assert len(_rows(export_observations_csv(db, source="src.a"))[1]) == 2
    assert _rows(export_observations_csv(db, source="other"))[1] == []

    worker_shares = _rows(export_allocations_csv(db, service="worker"))[1]
    assert [r["span_id"] for r in worker_shares] == ["w1"]
    assert _rows(export_allocations_csv(db, source="other"))[1] == []
    assert _rows(export_allocations_csv(db, source="src.a"))[1] == _rows(export_allocations_csv(db))[1]
    late = _rows(export_allocations_csv(db, start=t0 + timedelta(seconds=15)))[1]
    assert {r["span_id"] for r in late} == {"a2"}
    assert len(_rows(export_allocations_csv(db, end=t0 + timedelta(seconds=15)))[1]) == 2
    unattr_late = _rows(export_unattributed_csv(db, start=t0 + timedelta(seconds=15)))[1]
    assert len(unattr_late) == 1
    assert _rows(export_unattributed_csv(db, service="worker"))[1] == []
    assert _rows(export_unattributed_csv(db, source="other"))[1] == []

    with pytest.raises(ValueError, match="end must be later than start"):
        export_observations_csv(db, start=t0, end=t0)
    with pytest.raises(ValueError, match="end must be later than start"):
        export_allocations_csv(db, start=t0 + timedelta(seconds=1), end=t0)
    with pytest.raises(ValueError, match="end must be later than start"):
        export_unattributed_csv(db, start=t0 + timedelta(seconds=1), end=t0)


def test_observation_export_rejects_unknown_enum_filters(db):
    with pytest.raises(ValueError, match="unknown measurement_type"):
        export_observations_csv(db, measurement_type="bogus")
    with pytest.raises(ValueError, match="unknown evidence_class"):
        export_observations_csv(db, evidence_class="bogus")


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------


def test_export_api_returns_csv_with_headers_and_filters(seeded_client):
    response = seeded_client.get("/api/v1/export/observations")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.headers["content-disposition"] == 'attachment; filename="tracecarbon-observations.csv"'
    assert response.headers["cache-control"] == "no-store"
    columns, rows = _rows(response.text)
    assert columns == list(OBSERVATION_COLUMNS)
    assert len(rows) > 0

    allocations = seeded_client.get("/api/v1/export/allocations")
    assert allocations.status_code == 200
    assert allocations.headers["content-disposition"] == 'attachment; filename="tracecarbon-allocations.csv"'
    a_columns, a_rows = _rows(allocations.text)
    assert a_columns == list(ALLOCATION_COLUMNS)
    assert len(a_rows) > 0

    unattributed = seeded_client.get("/api/v1/export/unattributed")
    assert unattributed.status_code == 200
    u_columns, _u_rows = _rows(unattributed.text)
    assert u_columns == list(UNATTRIBUTED_COLUMNS)

    filtered = seeded_client.get("/api/v1/export/observations?source=synthetic.fixture")
    assert filtered.status_code == 200
    _, filtered_rows = _rows(filtered.text)
    assert len(filtered_rows) == len(rows) and {r["source"] for r in filtered_rows} == {"synthetic.fixture"}
    assert seeded_client.get("/api/v1/export/observations?source=nope").text == (
        ",".join(OBSERVATION_COLUMNS) + "\n"
    )

    by_policy = seeded_client.get(f"/api/v1/export/allocations?policy={ALLOCATION_POLICY_ID}")
    assert by_policy.status_code == 200
    assert {r["policy"] for r in _rows(by_policy.text)[1]} == {ALLOCATION_POLICY_ID}

    unknown = seeded_client.get("/api/v1/export/allocations?policy=nope/v1")
    assert unknown.status_code == 422
    assert "unknown allocation policy" in unknown.json()["detail"]
    assert seeded_client.get("/api/v1/export/unattributed?policy=nope/v1").status_code == 422

    inverted = seeded_client.get(
        "/api/v1/export/observations?start=2026-03-01T12:00:00Z&end=2026-03-01T11:00:00Z"
    )
    assert inverted.status_code == 422
    bad_dt = seeded_client.get("/api/v1/export/allocations?start=yesterday")
    assert bad_dt.status_code == 422
    assert seeded_client.get("/api/v1/export/observations?measurement_type=bogus").status_code == 422
    assert seeded_client.get("/api/v1/export/allocations?start=2026-03-02T00:00:00Z").text == (
        ",".join(ALLOCATION_COLUMNS) + "\n"
    )


def test_export_api_requires_bearer_token_when_auth_enabled(tmp_path):
    from tracecarbon.demo import seed_demo
    from tracecarbon.storage import Database

    db_path = tmp_path / "auth-export.db"
    database = Database(db_path)
    database.migrate()
    seed_demo(database, now=datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC), windows=2, window_minutes=2)
    database.close()
    token = "export-test-token-0123456789"
    app = create_app(str(db_path), api_token=token)
    with TestClient(app) as client:
        for path in (
            "/api/v1/export/observations",
            "/api/v1/export/allocations",
            "/api/v1/export/unattributed",
        ):
            unauth = client.get(path)
            assert unauth.status_code == 401
            assert unauth.headers["www-authenticate"] == 'Bearer realm="TraceCarbon"'
            assert unauth.headers["content-type"].startswith("application/json")
            ok = client.get(path, headers={"Authorization": f"Bearer {token}"})
            assert ok.status_code == 200
            assert ok.headers["content-type"] == "text/csv; charset=utf-8"
        # Rejected before routing/filter validation, so even a malformed query is a 401.
        assert client.get("/api/v1/export/allocations?policy=nope").status_code == 401
        schema = client.get("/openapi.json").json()
        assert "/api/v1/export/observations" in schema["paths"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_export_writes_stdout_and_file(tmp_path, capsys):
    db = str(tmp_path / "export.db")
    code, out, err = _run_cli(
        capsys,
        "demo",
        "seed",
        "--db",
        db,
        "--windows",
        "2",
        "--window-minutes",
        "2",
        "--now",
        "2026-03-01T12:00:00Z",
        "--seed",
        "7",
    )
    assert code == 0, err

    code, out, err = _run_cli(capsys, "export", "observations", "--db", db)
    assert code == 0 and err == ""
    columns, rows = _rows(out)
    assert columns == list(OBSERVATION_COLUMNS)
    assert len(rows) > 0
    assert "\r" not in out
    assert out.endswith("\n")

    # --out writes UTF-8 without BOM or CR and prints a JSON summary instead of the CSV.
    target = tmp_path / "allocations.csv"
    code, summary_out, err = _run_cli(
        capsys,
        "export",
        "allocations",
        "--db",
        db,
        "--policy",
        ALLOCATION_POLICY_ID,
        "--out",
        str(target),
    )
    assert code == 0 and err == ""
    summary = json.loads(summary_out)
    assert summary == {"export": "allocations", "rows": summary["rows"], "out": str(target)}
    raw = target.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw
    a_columns, a_rows = _rows(raw.decode("utf-8"))
    assert a_columns == list(ALLOCATION_COLUMNS)
    assert len(a_rows) == summary["rows"] > 0
    assert {r["policy"] for r in a_rows} == {ALLOCATION_POLICY_ID}

    # "-" means stdout even when an empty --out value is not accepted as a file.
    code, out, err = _run_cli(capsys, "export", "unattributed", "--db", db, "--out", "-")
    assert code == 0 and err == ""
    assert _rows(out)[0] == list(UNATTRIBUTED_COLUMNS)


def test_cli_export_errors_and_empty_database(tmp_path, capsys):
    db = str(tmp_path / "empty.db")
    code, out, err = _run_cli(capsys, "export", "observations", "--db", db)
    assert code == 0 and err == ""
    assert out == ",".join(OBSERVATION_COLUMNS) + "\n"

    code, out, err = _run_cli(capsys, "export", "allocations", "--db", db, "--policy", "no-such-policy/v9")
    assert code == 2 and out == ""
    assert "error:" in err and "no-such-policy/v9" in err

    code, out, err = _run_cli(capsys, "export", "observations", "--db", db, "--start", "yesterday")
    assert code == 2 and out == ""
    assert "error:" in err and "ISO-8601" in err

    code, out, err = _run_cli(
        capsys,
        "export",
        "unattributed",
        "--db",
        db,
        "--start",
        "2026-03-01T12:00:00Z",
        "--end",
        "2026-03-01T12:00:00Z",
    )
    assert code == 2 and out == ""
    assert "error: --end must be later than --start" in err

    with pytest.raises(SystemExit) as exc:
        _run_cli(
            capsys,
            "export",
            "observations",
            "--db",
            db,
            "--measurement-type",
            "bogus",
        )
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err

    code, out, err = _run_cli(
        capsys,
        "export",
        "observations",
        "--db",
        db,
        "--out",
        str(tmp_path),
    )
    assert code == 2 and out == ""
    assert "error: could not write CSV" in err
