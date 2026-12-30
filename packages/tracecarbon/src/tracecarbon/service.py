"""Application service layer shared by the CLI and the HTTP API.

Keeping orchestration here means the CLI and API exercise exactly the same code paths.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from .adapters import AdapterError, ImportOptions, adapter_info
from .allocation import allocate, policy_registry_info
from .correlation import correlate_span
from .fetch import KeplerFetchResult
from .schemas import (
    ALLOCATION_BASIS,
    ALLOCATION_POLICY_ID,
    AllocationRecord,
    AllocationRun,
    CorrelationStatus,
    MeasurementObservation,
    MeasurementType,
    SCIReport,
    SpanRecord,
    ensure_utc,
    utcnow,
)
from .sci import calculate_sci
from .storage import Database

__all__ = [
    "ADAPTER_PARSERS",
    "allocation_policies_payload",
    "allocation_summary",
    "correlation_summary",
    "import_kepler_fetch",
    "ingest_observations",
    "list_services",
    "list_traces",
    "observation_correlation",
    "observation_coverage",
    "overview",
    "run_allocation",
    "trace_detail",
]

# adapter id -> parser function. Filled at import time from the adapters package.
from .adapters import PARSERS as ADAPTER_PARSERS  # noqa: E402

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _joules_from_observation(obs: MeasurementObservation) -> float:
    if obs.measurement_type == MeasurementType.energy:
        return obs.normalized_value
    if obs.measurement_type == MeasurementType.power:
        return obs.normalized_value * obs.duration_seconds()
    return 0.0


def _window_from_db(db: Database) -> tuple[datetime | None, datetime | None]:
    row = db.conn.execute("SELECT MIN(start_time) AS mn, MAX(end_time) AS mx FROM spans").fetchone()
    if not row or row["mn"] is None:
        return None, None
    return datetime.fromisoformat(row["mn"]), datetime.fromisoformat(row["mx"])


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    k = (len(ordered) - 1) * q
    lower = int(k)
    upper = min(lower + 1, len(ordered) - 1)
    frac = k - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * frac


# ---------------------------------------------------------------------------
# ingestion / import
# ---------------------------------------------------------------------------


def ingest_observations(db: Database, observations: list[MeasurementObservation]) -> dict[str, Any]:
    inserted, duplicates = db.insert_observations(observations)
    sources = sorted({o.source for o in observations})
    classes = sorted({(o.evidence_class.value if o.evidence_class else "unknown") for o in observations})
    return {
        "inserted": inserted,
        "duplicates_skipped": duplicates,
        "total_parsed": len(observations),
        "sources": sources,
        "evidence_classes": classes,
        "synthetic": "synthetic" in classes,
    }


def import_text(
    db: Database,
    adapter_id: str,
    text: str,
    *,
    options: ImportOptions | None = None,
) -> dict[str, Any]:
    parser = ADAPTER_PARSERS.get(adapter_id)
    if parser is None:
        known = ", ".join(sorted(ADAPTER_PARSERS))
        raise AdapterError(f"unknown or non-import adapter {adapter_id!r}. Available: {known}")
    opts = options or ImportOptions()
    observations = parser(text, opts)
    result = ingest_observations(db, observations)
    preview = [_observation_brief(o) for o in observations[:20]]
    return {**result, "adapter": adapter_id, "preview": preview, "preview_truncated": len(observations) > 20}


def import_kepler_fetch(
    db: Database,
    fetched: KeplerFetchResult,
    *,
    options: ImportOptions | None = None,
    saved_path: str | None = None,
) -> dict[str, Any]:
    """Import a fetched Kepler snapshot through the same pure parser as file import.

    The fetch provenance (query URL, PromQL, range and step) is merged into each
    observation's ``raw_reference.extra``; the adapter's own fields win on key clashes.
    """
    base = options or ImportOptions()
    opts = replace(
        base,
        metric=fetched.metric,
        zone=fetched.zone,
        source_file=saved_path if saved_path is not None else base.source_file,
        raw_extra={**base.raw_extra, **fetched.provenance()},
    )
    return import_text(db, "kepler-prometheus", fetched.snapshot, options=opts)


def _observation_brief(o: MeasurementObservation) -> dict[str, Any]:
    return {
        "observation_id": o.observation_id,
        "source": o.source,
        "measurement_type": o.measurement_type.value,
        "value": o.value,
        "unit": o.unit,
        "normalized_value": o.normalized_value,
        "normalized_unit": o.normalized_unit,
        "evidence_class": o.evidence_class.value if o.evidence_class else None,
        "method": o.method.value,
        "period_start": o.period_start.isoformat(),
        "period_end": o.period_end.isoformat(),
        "target": o.target.model_dump(exclude_none=True),
        "quality_grade": o.quality.grade.value,
        "warnings": o.quality.warnings,
    }


def observation_coverage(
    obs: MeasurementObservation, observations: list[MeasurementObservation]
) -> dict[str, Any]:
    """Describe stored-window coverage and gaps for the observation's exact series.

    The series is every stored observation with the same source, measurement type and
    target identity. Missing intervals are gaps *between* merged windows of that series.
    Nothing is claimed before the first or after the last stored window.
    """
    target_key = obs.target.model_dump_json()
    series = sorted(
        (
            o
            for o in observations
            if o.source == obs.source
            and o.measurement_type == obs.measurement_type
            and o.target.model_dump_json() == target_key
        ),
        key=lambda o: (o.period_start, o.period_end, o.observation_id),
    )
    merged: list[list[datetime]] = []
    for o in series:
        if merged and o.period_start <= merged[-1][1]:
            if o.period_end > merged[-1][1]:
                merged[-1][1] = o.period_end
        else:
            merged.append([o.period_start, o.period_end])
    gaps: list[dict[str, Any]] = []
    for (_, previous_end), (next_start, _) in zip(merged, merged[1:], strict=False):
        if next_start > previous_end:
            gaps.append(
                {
                    "start": previous_end.isoformat(),
                    "end": next_start.isoformat(),
                    "duration_seconds": (next_start - previous_end).total_seconds(),
                    "note": "No stored window of this series covers this interval.",
                }
            )
    max_gaps = 20
    series_start = series[0].period_start
    series_end = max(o.period_end for o in series)
    covered_seconds = sum((end - start).total_seconds() for start, end in merged)
    elapsed_seconds = max(0.0, (series_end - series_start).total_seconds())
    missing_seconds = sum(float(g["duration_seconds"]) for g in gaps)
    return {
        "series": {
            "source": obs.source,
            "measurement_type": obs.measurement_type.value,
            "target": obs.target.model_dump(exclude_none=True),
        },
        "series_observations": len(series),
        "series_start": series_start.isoformat(),
        "series_end": series_end.isoformat(),
        "covered_seconds": covered_seconds,
        "missing_seconds": missing_seconds,
        "coverage_ratio": (covered_seconds / elapsed_seconds) if elapsed_seconds > 0 else 1.0,
        "missing_intervals": gaps[:max_gaps],
        "missing_intervals_total": len(gaps),
        "missing_intervals_truncated": len(gaps) > max_gaps,
        "note": (
            "Missing intervals are gaps between consecutive stored windows with the same source, "
            "measurement type and exact target. Nothing is known about time before the first or after "
            "the last stored window; a gap in this ledger is not proof that no energy was used."
        ),
    }


def observation_correlation(db: Database, obs: MeasurementObservation) -> dict[str, Any]:
    """Find traces whose spans correlate with (or are ambiguous because of) this observation."""
    observations = db.all_observations()
    spans = db.all_spans()
    spans_by_trace: dict[str, list[SpanRecord]] = defaultdict(list)
    for span in spans:
        spans_by_trace[span.trace_id].append(span)
    correlated_spans = 0
    ambiguous_spans = 0
    by_trace: dict[str, dict[str, Any]] = {}
    for span in spans:
        corr = correlate_span(span, observations)
        if any(m.observation_id == obs.observation_id for m in corr.matches):
            correlated_spans += 1
            group = spans_by_trace[span.trace_id]
            roots = [s for s in group if s.parent_span_id is None]
            root = min(roots or group, key=lambda s: (s.start_time, s.span_id))
            entry = by_trace.get(span.trace_id)
            if entry is None:
                entry = {
                    "trace_id": span.trace_id,
                    "root_name": root.name,
                    "root_service": root.service_name,
                    "start_time": min(s.start_time for s in group).isoformat(),
                    "end_time": max(s.end_time for s in group).isoformat(),
                    "span_count": len(group),
                    "services": sorted({s.service_name for s in group}),
                    "correlated_spans": 0,
                }
                by_trace[span.trace_id] = entry
            entry["correlated_spans"] += 1
        elif (
            corr.status == CorrelationStatus.ambiguous
            and obs.observation_id in corr.candidate_observation_ids
        ):
            ambiguous_spans += 1
    ordered = sorted(by_trace.values(), key=lambda t: (t["start_time"], t["trace_id"]), reverse=True)
    max_traces = 20
    return {
        "correlated_spans": correlated_spans,
        "ambiguous_spans": ambiguous_spans,
        "traces_total": len(ordered),
        "traces": ordered[:max_traces],
        "traces_truncated": len(ordered) > max_traces,
        "note": (
            "Spans listed here currently correlate with this observation under the stored-data rules "
            "(strongest shared identity tier, half-open time overlap, no competing observation). "
            "Correlation is derived on demand and is not stored evidence. Ambiguous spans have this "
            "observation as a candidate but no single winner."
        ),
    }


# ---------------------------------------------------------------------------
# allocation
# ---------------------------------------------------------------------------


def run_allocation(
    db: Database,
    *,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
    policy: str = ALLOCATION_POLICY_ID,
) -> tuple[AllocationRun, list[AllocationRecord]]:
    if window_start is not None:
        window_start = ensure_utc(window_start)
    if window_end is not None:
        window_end = ensure_utc(window_end)
    observations = db.all_observations(start=window_start, end=window_end)
    spans = db.all_spans(start=window_start, end=window_end)
    records, run = allocate(
        observations,
        spans,
        policy=policy,
        window_start=window_start,
        window_end=window_end,
    )
    touched_observation_ids = sorted(
        {r.observation_ids[0] for r in records if r.observation_ids}
        | {u.observation_id for u in run.unattributed}
        | {
            o.observation_id
            for o in observations
            if o.measurement_type in (MeasurementType.energy, MeasurementType.power)
            and o.normalized_value > 0
        }
    )
    db.replace_allocations(touched_observation_ids, records, run)
    return run, records


def allocation_summary(
    db: Database,
    *,
    trace_id: str | None = None,
    service: str | None = None,
    span_id: str | None = None,
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if trace_id:
        clauses.append("trace_id = ?")
        params.append(trace_id)
    if service:
        clauses.append("service_name = ?")
        params.append(service)
    if span_id:
        clauses.append("span_id = ?")
        params.append(span_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = db.conn.execute(f"SELECT * FROM allocations {where}", params).fetchall()
    if not rows:
        return {
            "scope": {"trace_id": trace_id, "service_name": service, "span_id": span_id},
            "allocated_joules": 0.0,
            "allocated_kwh": 0.0,
            "spans": 0,
            "traces": 0,
            "allocations": 0,
            "observation_ids": [],
            "policy": ALLOCATION_POLICY_ID,
            "policy_parameters": {},
            "basis": ALLOCATION_BASIS,
            "assumptions": [],
            "limitations": [],
            "note": "No allocation records exist for this scope. Run an allocation first.",
        }
    joules = sum(r["allocated_joules"] for r in rows)
    span_ids = {r["span_id"] for r in rows}
    trace_ids = {r["trace_id"] for r in rows}
    observation_ids = sorted({r["observation_id"] for r in rows})
    run_ids = sorted({r["run_id"] for r in rows})
    sample = AllocationRecord.model_validate_json(rows[0]["payload"])
    out: dict[str, Any] = {
        "scope": {"trace_id": trace_id, "service_name": service, "span_id": span_id},
        "allocated_joules": joules,
        "allocated_kwh": joules / 3_600_000.0,
        "spans": len(span_ids),
        "traces": len(trace_ids),
        "allocations": len(rows),
        "observation_ids": observation_ids,
        "run_ids": run_ids,
        "policy": sample.policy,
        "policy_parameters": sample.policy_parameters,
        "basis": sample.basis,
        "assumptions": sample.assumptions,
        "limitations": sample.limitations,
        "evidence_class": "allocated",
    }
    runs = {r.run_id: r for r in db.allocation_runs(limit=100)}
    related_runs = [runs[rid] for rid in run_ids if rid in runs]
    if related_runs:
        out["window_start"] = min(r.window_start for r in related_runs).isoformat()
        out["window_end"] = max(r.window_end for r in related_runs).isoformat()
        out["unattributed_joules_total"] = sum(r.unattributed_joules_total for r in related_runs)
        out["conservation_ratio"] = sum(r.allocated_joules_total for r in related_runs) / max(
            sum(r.matched_observation_joules for r in related_runs), 1e-12
        )
    return out


# ---------------------------------------------------------------------------
# overview
# ---------------------------------------------------------------------------


def overview(db: Database) -> dict[str, Any]:
    span_row = db.conn.execute(
        "SELECT COUNT(*) AS c, COUNT(DISTINCT trace_id) AS t, COUNT(DISTINCT service_name) AS s, "
        "MIN(start_time) AS mn, MAX(end_time) AS mx FROM spans"
    ).fetchone()
    error_spans = int(
        db.conn.execute("SELECT COUNT(*) AS c FROM spans WHERE status_code = 'STATUS_CODE_ERROR'").fetchone()[
            "c"
        ]
    )

    observations = db.all_observations()
    obs_by_class: dict[str, dict[str, float]] = defaultdict(
        lambda: {"count": 0.0, "joules": 0.0, "carbon_g": 0.0}
    )
    sources: dict[str, dict[str, Any]] = {}
    for o in observations:
        cls = o.evidence_class.value if o.evidence_class else "unknown"
        bucket = obs_by_class[cls]
        bucket["count"] += 1
        if o.measurement_type in (MeasurementType.energy, MeasurementType.power):
            j = _joules_from_observation(o)
            bucket["joules"] += j
        if o.measurement_type == MeasurementType.carbon_emissions:
            bucket["carbon_g"] += o.normalized_value
        src = sources.setdefault(
            o.source,
            {
                "source": o.source,
                "observations": 0,
                "evidence_classes": set(),
                "measurement_types": set(),
                "normalized_joules": 0.0,
                "latest_period_end": None,
            },
        )
        src["observations"] += 1
        src["evidence_classes"].add(cls)
        src["measurement_types"].add(o.measurement_type.value)
        if o.measurement_type in (MeasurementType.energy, MeasurementType.power):
            src["normalized_joules"] += _joules_from_observation(o)
        if src["latest_period_end"] is None or o.period_end > src["latest_period_end"]:
            src["latest_period_end"] = o.period_end

    runs = db.allocation_runs(limit=1)
    latest_run: AllocationRun | None = runs[0] if runs else None
    latest_alloc = (
        db.conn.execute(
            "SELECT COUNT(*) AS allocations, COUNT(DISTINCT span_id) AS spans, COUNT(DISTINCT trace_id) AS traces, "
            "COALESCE(SUM(allocated_joules), 0) AS joules FROM allocations WHERE run_id = ?",
            (latest_run.run_id,),
        ).fetchone()
        if latest_run
        else None
    )
    sci_row = db.conn.execute(
        "SELECT COUNT(*) AS c, SUM(CASE WHEN status = 'complete' THEN 1 ELSE 0 END) AS complete FROM sci_reports"
    ).fetchone()

    span_count = int(span_row["c"] or 0)
    synthetic_present = "synthetic" in obs_by_class
    return {
        "generated_at": utcnow().isoformat(),
        "totals": {
            "spans": span_count,
            "traces": int(span_row["t"] or 0),
            "services": int(span_row["s"] or 0),
            "error_spans": error_spans,
            "observations": len(observations),
            "sci_reports": int(sci_row["c"] or 0),
            "sci_reports_complete": int(sci_row["complete"] or 0),
            "allocation_runs": int(
                db.conn.execute("SELECT COUNT(*) AS c FROM allocation_runs").fetchone()["c"]
            ),
            "allocations": int(db.conn.execute("SELECT COUNT(*) AS c FROM allocations").fetchone()["c"]),
        },
        "time_range": {
            "spans_start": span_row["mn"],
            "spans_end": span_row["mx"],
        },
        "observations_by_evidence_class": {k: dict(v) for k, v in sorted(obs_by_class.items())},
        "sources": [
            {
                **v,
                "evidence_classes": sorted(v["evidence_classes"]),
                "measurement_types": sorted(v["measurement_types"]),
                "latest_period_end": v["latest_period_end"].isoformat() if v["latest_period_end"] else None,
            }
            for v in sorted(sources.values(), key=lambda x: x["source"])
        ],
        "synthetic_data_present": synthetic_present,
        "synthetic_notice": (
            "Some stored measurements are SYNTHETIC FIXTURES generated for demonstration. They are not "
            "measurements of any real system."
            if synthetic_present
            else None
        ),
        "latest_allocation_run": latest_run.model_dump(mode="json") if latest_run else None,
        "latest_allocation_totals": (
            {
                "allocations": float(latest_alloc["allocations"]),
                "spans": float(latest_alloc["spans"]),
                "traces": float(latest_alloc["traces"]),
                "allocated_joules": float(latest_alloc["joules"] or 0.0),
            }
            if latest_alloc
            else None
        ),
    }


# ---------------------------------------------------------------------------
# services
# ---------------------------------------------------------------------------


def list_services(
    db: Database, *, start: datetime | None = None, end: datetime | None = None
) -> list[dict[str, Any]]:
    spans = db.all_spans(start=start, end=end)
    observations = db.all_observations()
    by_service: dict[str, list[SpanRecord]] = defaultdict(list)
    for s in spans:
        by_service[s.service_name].append(s)

    alloc_by_service: dict[str, dict[str, float]] = defaultdict(
        lambda: {"joules": 0.0, "spans": 0.0, "allocations": 0.0}
    )
    for row in db.conn.execute(
        "SELECT service_name, SUM(allocated_joules) AS j, COUNT(DISTINCT span_id) AS s, COUNT(*) AS c "
        "FROM allocations GROUP BY service_name"
    ).fetchall():
        alloc_by_service[row["service_name"]] = {
            "joules": float(row["j"] or 0.0),
            "spans": float(row["s"] or 0),
            "allocations": float(row["c"] or 0),
        }

    out: list[dict[str, Any]] = []
    for service, group in by_service.items():
        durations = [s.duration_ms for s in group]
        errors = sum(1 for s in group if s.status_code == "STATUS_CODE_ERROR")
        corr_counts: dict[str, int] = defaultdict(int)
        for s in group:
            c = correlate_span(s, observations)
            corr_counts[c.status.value] += 1
        alloc = alloc_by_service.get(service, {"joules": 0.0, "spans": 0.0, "allocations": 0.0})
        identities: dict[str, set[str]] = defaultdict(set)
        for s in group:
            for key in ("container_id", "container_name", "host_name", "k8s_pod_name", "service_instance_id"):
                val = getattr(s.resource, key)
                if val:
                    identities[key].add(str(val))
        out.append(
            {
                "service_name": service,
                "service_namespace": next(
                    (s.resource.service_namespace for s in group if s.resource.service_namespace), None
                ),
                "spans": len(group),
                "traces": len({s.trace_id for s in group}),
                "errors": errors,
                "error_rate": errors / len(group) if group else 0.0,
                "p50_duration_ms": _percentile(durations, 0.5),
                "p95_duration_ms": _percentile(durations, 0.95),
                "first_seen": min(s.start_time for s in group).isoformat(),
                "last_seen": max(s.end_time for s in group).isoformat(),
                "correlation": {
                    "correlated": corr_counts.get("correlated", 0),
                    "ambiguous": corr_counts.get("ambiguous", 0),
                    "unmatched": corr_counts.get("unmatched", 0),
                },
                "allocated_joules": alloc["joules"],
                "allocated_spans": alloc["spans"],
                "allocations": alloc["allocations"],
                "identities": {k: sorted(v)[:5] for k, v in identities.items()},
            }
        )
    out.sort(key=lambda x: (-x["spans"], x["service_name"]))
    return out


# ---------------------------------------------------------------------------
# traces
# ---------------------------------------------------------------------------


def _trace_alloc_totals(db: Database) -> dict[str, float]:
    rows = db.conn.execute(
        "SELECT trace_id, SUM(allocated_joules) AS j FROM allocations GROUP BY trace_id"
    ).fetchall()
    return {r["trace_id"]: float(r["j"] or 0.0) for r in rows}


def list_traces(
    db: Database,
    *,
    service: str | None = None,
    status: str | None = None,
    search: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 25,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    clauses: list[str] = []
    params: list[Any] = []
    if start:
        clauses.append("s.start_time >= ?")
        params.append(ensure_utc(start).isoformat())
    if end:
        clauses.append("s.end_time <= ?")
        params.append(ensure_utc(end).isoformat())
    if service:
        clauses.append(
            "EXISTS (SELECT 1 FROM spans s2 WHERE s2.trace_id = s.trace_id AND s2.service_name = ?)"
        )
        params.append(service)
    if status == "error":
        clauses.append(
            "EXISTS (SELECT 1 FROM spans s3 WHERE s3.trace_id = s.trace_id AND s3.status_code = 'STATUS_CODE_ERROR')"
        )
    elif status == "ok":
        clauses.append(
            "NOT EXISTS (SELECT 1 FROM spans s3 WHERE s3.trace_id = s.trace_id AND s3.status_code = 'STATUS_CODE_ERROR')"
        )
    if search:
        clauses.append(
            "EXISTS (SELECT 1 FROM spans s4 WHERE s4.trace_id = s.trace_id AND s4.name LIKE ? ESCAPE '\\')"
        )
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params.append(f"%{escaped}%")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    grouped = db.conn.execute(
        f"""
        SELECT s.trace_id AS trace_id, MIN(s.start_time) AS start_time, MAX(s.end_time) AS end_time,
               COUNT(*) AS span_count
        FROM spans s {where}
        GROUP BY s.trace_id
        ORDER BY start_time DESC, s.trace_id
        LIMIT ? OFFSET ?
        """,
        [*params, limit, offset],
    ).fetchall()
    total = int(
        db.conn.execute(
            f"SELECT COUNT(*) AS c FROM (SELECT s.trace_id FROM spans s {where} GROUP BY s.trace_id)",
            params,
        ).fetchone()["c"]
    )
    if not grouped:
        return [], total

    trace_ids = [r["trace_id"] for r in grouped]
    placeholders = ",".join("?" * len(trace_ids))
    rows = db.conn.execute(f"SELECT * FROM spans WHERE trace_id IN ({placeholders})", trace_ids).fetchall()
    spans_by_trace: dict[str, list[SpanRecord]] = defaultdict(list)
    for row in rows:
        spans_by_trace[row["trace_id"]].append(Database._row_to_span(row))

    allocations = _trace_alloc_totals(db)
    observations = db.all_observations()
    summaries: list[dict[str, Any]] = []
    for g in grouped:
        tid = g["trace_id"]
        spans = spans_by_trace.get(tid, [])
        roots = [s for s in spans if s.parent_span_id is None]
        root = min(roots or spans, key=lambda s: (s.start_time, s.span_id))
        errors = sum(1 for s in spans if s.status_code == "STATUS_CODE_ERROR")
        start_t = datetime.fromisoformat(g["start_time"])
        end_t = datetime.fromisoformat(g["end_time"])
        corr: dict[str, int] = defaultdict(int)
        for s in spans:
            corr[correlate_span(s, observations).status.value] += 1
        summaries.append(
            {
                "trace_id": tid,
                "root_name": root.name,
                "root_service": root.service_name,
                "root_kind": root.kind,
                "start_time": g["start_time"],
                "end_time": g["end_time"],
                "duration_ms": max(0.0, (end_t - start_t).total_seconds() * 1000.0),
                "span_count": len(spans),
                "services": sorted({s.service_name for s in spans}),
                "error_count": errors,
                "status": "error" if errors else "ok",
                "allocated_joules": allocations.get(tid, 0.0),
                "correlation": {
                    "correlated": corr.get("correlated", 0),
                    "ambiguous": corr.get("ambiguous", 0),
                    "unmatched": corr.get("unmatched", 0),
                },
            }
        )
    return summaries, total


def trace_detail(db: Database, trace_id: str) -> dict[str, Any] | None:
    spans = db.trace_spans(trace_id)
    if not spans:
        return None
    observations = db.all_observations()
    allocs, _ = db.query_allocations(trace_id=trace_id, limit=1000, offset=0)
    alloc_by_span: dict[str, list[AllocationRecord]] = defaultdict(list)
    for a in allocs:
        alloc_by_span[a.span_id].append(a)

    span_models: list[dict[str, Any]] = []
    for s in spans:
        corr = correlate_span(s, observations)
        span_allocs = alloc_by_span.get(s.span_id, [])
        allocated = sum(a.allocated_joules for a in span_allocs)
        span_models.append(
            {
                "span": s.model_dump(mode="json"),
                "correlation": corr.model_dump(mode="json"),
                "allocations": [a.model_dump(mode="json") for a in span_allocs],
                "allocated_joules": allocated,
                "allocated_share_of_trace": 0.0,
            }
        )
    total_allocated = sum(m["allocated_joules"] for m in span_models)
    for m in span_models:
        m["allocated_share_of_trace"] = (
            (m["allocated_joules"] / total_allocated) if total_allocated > 0 else 0.0
        )
    start_t = min(s.start_time for s in spans)
    end_t = max(s.end_time for s in spans)
    roots = [s for s in spans if s.parent_span_id is None]
    root = min(roots or spans, key=lambda s: (s.start_time, s.span_id))
    corr_totals: dict[str, int] = defaultdict(int)
    for m in span_models:
        corr_totals[m["correlation"]["status"]] += 1
    return {
        "trace_id": trace_id,
        "root": {
            "span_id": root.span_id,
            "name": root.name,
            "service_name": root.service_name,
            "start_time": start_t.isoformat(),
            "end_time": end_t.isoformat(),
            "duration_ms": (end_t - start_t).total_seconds() * 1000.0,
            "status": "error" if any(s.status_code == "STATUS_CODE_ERROR" for s in spans) else "ok",
        },
        "span_count": len(spans),
        "services": sorted({s.service_name for s in spans}),
        "correlation_totals": {
            "correlated": corr_totals.get("correlated", 0),
            "ambiguous": corr_totals.get("ambiguous", 0),
            "unmatched": corr_totals.get("unmatched", 0),
        },
        "allocated_joules_total": total_allocated,
        "allocated_note": (
            "Allocated values are shares of an observation produced by the "
            f"{', '.join(sorted({a.policy for a in allocs})) or ALLOCATION_POLICY_ID} policy. "
            "They are not measurements of these spans. Because overlapping spans share energy, summing "
            "the per-span shares equals the energy allocated to the trace, not the sum of independent costs."
        ),
        "spans": span_models,
    }


# ---------------------------------------------------------------------------
# correlation summary
# ---------------------------------------------------------------------------


def correlation_summary(
    db: Database, *, start: datetime | None = None, end: datetime | None = None, service: str | None = None
) -> dict[str, Any]:
    spans = db.all_spans(service_name=service, start=start, end=end)
    observations = db.all_observations()
    status_counts: dict[str, int] = defaultdict(int)
    basis_counts: dict[str, int] = defaultdict(int)
    by_service: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for s in spans:
        c = correlate_span(s, observations)
        status_counts[c.status.value] += 1
        if c.basis is not None and c.status != CorrelationStatus.unmatched:
            basis_counts[c.basis.value] += 1
        by_service[s.service_name][c.status.value] += 1
        by_service[s.service_name]["total"] += 1
    return {
        "spans_considered": len(spans),
        "observations_available": len(observations),
        "status_counts": {k: status_counts.get(k, 0) for k in ("correlated", "ambiguous", "unmatched")},
        "basis_counts": dict(basis_counts),
        "by_service": {k: dict(v) for k, v in sorted(by_service.items())},
        "policy_note": (
            "Correlation is a derived, on-demand result. A span counts as correlated when a stored observation "
            "matches its resource identity and overlaps its time window."
        ),
    }


# ---------------------------------------------------------------------------
# SCI
# ---------------------------------------------------------------------------


def create_sci_report(db: Database, request: Any) -> SCIReport:
    report = calculate_sci(request)
    db.save_sci_report(report)
    return report


def storage_status(db: Database) -> dict[str, Any]:
    return {
        "schema_version": db.schema_version(),
        "spans": db.count_spans(),
        "observations": int(db.conn.execute("SELECT COUNT(*) AS c FROM observations").fetchone()["c"]),
        "allocations": int(db.conn.execute("SELECT COUNT(*) AS c FROM allocations").fetchone()["c"]),
        "sci_reports": int(db.conn.execute("SELECT COUNT(*) AS c FROM sci_reports").fetchone()["c"]),
        "db_path": db.path,
    }


def utc_range(days: int = 0) -> tuple[datetime, datetime]:
    end = datetime.now(UTC)
    return end - timedelta(days=days), end


def make_identity_options(data: dict[str, Any]) -> ImportOptions:
    allowed = set(ImportOptions.__dataclass_fields__)
    clean = {k: v for k, v in data.items() if k in allowed and v not in (None, "")}
    for int_field in ("process_pid",):
        if int_field in clean:
            clean[int_field] = int(clean[int_field])
    return ImportOptions(**clean)


def adapters_payload() -> list[dict[str, Any]]:
    return adapter_info()


def allocation_policies_payload() -> dict[str, Any]:
    return policy_registry_info()
