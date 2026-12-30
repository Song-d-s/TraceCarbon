"""PowerJoular CSV import adapter.

Verified against PowerJoular 2.0.0 documentation (Exporting Power Data, checked 2026-12-27):

* system file:  ``Timestamp,CPU Usage,Total Power,CPU Power,GPU Power``
* process file: ``Timestamp,CPU Usage,CPU Power``

Each row is a power sample. TraceCarbon turns consecutive samples into constant-power
intervals ``[t_i, t_{i+1})`` using the power of sample ``i`` (left Riemann sum). The
last sample has no known duration and is therefore not imported.

PowerJoular writes ``-1.0000`` in both value columns of a process file for a second in
which the monitored process could not be read (for example after it exited). Such samples
are a sentinel, not a measurement: any interval touching one is skipped and counted, and
the imported observations carry a warning. A file with only sentinel samples is refused.
"""

from __future__ import annotations

import csv
import io
import statistics
from datetime import UTC, datetime, tzinfo

from ..schemas import (
    EvidenceClass,
    MeasurementMethod,
    MeasurementObservation,
    MeasurementType,
    QualityAssessment,
    QualityGrade,
    RawReference,
)
from .base import AdapterError, AdapterInfo, ImportOptions, register

SOURCE = "powerjoular"
ADAPTER_ID = "powerjoular-csv"

INFO = register(
    AdapterInfo(
        id=ADAPTER_ID,
        name="PowerJoular CSV (system or process power)",
        kind="import",
        status="available",
        source="PowerJoular",
        source_version_checked="2.0.0",
        license="GPL-3.0 (format import only; no PowerJoular code is linked or redistributed)",
        capabilities=[
            "Imports system-wide CSV rows (Total Power, watts) as power observations",
            "Imports per-process CSV rows (CPU Power, watts) as power observations",
            "Converts consecutive samples into [t_i, t_i+1) constant-power windows",
            "Accepts Unix seconds or ISO-8601 timestamps",
            "Skips and counts process-file -1.0000 sentinel samples (process could not be read)",
        ],
        limitations=[
            "PowerJoular hardware access varies by OS/CPU; counter-based readings are platform telemetry.",
            "The final sample is dropped because its interval is unknown.",
            "One-second sampling is coarse relative to sub-second spans.",
            "A gap longer than 60 s between samples is kept but flagged as a sampling gap.",
            "Process-file -1.0000 rows mean the process could not be read; intervals touching them are "
            "not imported (and a file containing only them is refused).",
        ],
        required_permissions=[
            "Import needs file read access only. Collecting the CSV on Linux may require powercap/RAPL access, "
            "which is a host-level permission; see PowerJoular documentation.",
        ],
        sample_command="tracecarbon import powerjoular-csv power.csv --host demo-host --container-id ctr-storefront-01",
        documentation_url="https://joular.github.io/powerjoular/ref/exports.html",
    )
)

_LIMITATIONS = [
    "PowerJoular reads platform power counters (e.g. RAPL) or models depending on OS/CPU; availability and "
    "accuracy vary by machine. Counter readings are platform telemetry, not a per-request measurement.",
    "Each sample is treated as constant power over [sample_i, sample_i+1); the final sample is dropped because "
    "its duration is unknown.",
    "Sampling is typically one second, which is coarse relative to sub-second spans.",
    "PowerJoular 2.0.0 writes Unix epoch seconds (timezone-independent); an ISO timestamp without an offset is "
    "read as UTC unless --utc-offset / utc_offset is given.",
]


def _parse_ts(raw: str, tz: tzinfo) -> float:
    text = raw.strip()
    try:
        return float(text)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AdapterError(f"unrecognised timestamp {raw!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.timestamp()


def parse_powerjoular(text: str, options: ImportOptions) -> list[MeasurementObservation]:
    if not options.has_identity():
        raise AdapterError(
            "PowerJoular CSV rows carry no host/container identity. Pass at least one of: "
            "--host, --host-id, --container-id, --container-name, --pod, --service."
        )
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise AdapterError("PowerJoular CSV is empty")
    header_map = {f.strip().lower(): f.strip() for f in reader.fieldnames if f is not None}

    def col(name: str) -> str | None:
        return header_map.get(name.lower())

    ts_col = col("Timestamp")
    if ts_col is None:
        raise AdapterError("PowerJoular CSV is missing the 'Timestamp' column")
    is_process_file = col("Total Power") is None
    power_col = col("CPU Power") if is_process_file else col("Total Power")
    if power_col is None:
        raise AdapterError(
            "PowerJoular CSV must contain either 'Total Power' (system file) or 'CPU Power' (process file)"
        )
    usage_col = col("CPU Usage")

    tz = options.source_tz()
    # (line, timestamp, power, cpu_usage, unreadable_sentinel)
    rows: list[tuple[int, float, float, float | None, bool]] = []
    for row in reader:
        line = reader.line_num
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        try:
            ts = _parse_ts(row[ts_col] or "", tz)
            power = float(row[power_col] or "")
            usage = float(row[usage_col]) if usage_col and (row.get(usage_col) or "").strip() else None
        except ValueError as exc:
            raise AdapterError(f"row {line}: {exc}") from exc
        # PowerJoular process files write -1.0000 in both value columns when the monitored
        # process could not be read; that is a sentinel, not a negative measurement.
        sentinel = is_process_file and (power == -1.0 or usage == -1.0)
        if power < 0 and not sentinel:
            raise AdapterError(f"row {line}: power must not be negative")
        rows.append((line, ts, power, usage, sentinel))

    if len(rows) < 2:
        raise AdapterError("PowerJoular CSV needs at least two samples to form an interval")

    deltas = [b[1] - a[1] for a, b in zip(rows, rows[1:], strict=False) if b[1] > a[1]]
    median_delta = statistics.median(deltas) if deltas else 1.0

    intervals: list[tuple[int, float, float, float | None, float]] = []
    skipped_sentinel = 0
    for a, b in zip(rows, rows[1:], strict=False):
        line, ts, power, usage, sentinel = a
        _next_line, next_ts, _p, _u, next_sentinel = b
        if next_ts <= ts:
            raise AdapterError(f"row {_next_line}: timestamp is not strictly increasing")
        if sentinel or next_sentinel:
            skipped_sentinel += 1
            continue
        intervals.append((line, ts, next_ts, usage, power))
    if not intervals:
        raise AdapterError(
            "PowerJoular process CSV has no readable intervals: every interval touches a -1.0000 "
            "sentinel sample (the monitored process could not be read)"
        )

    scope = "process CPU power" if is_process_file else "system Total Power"
    target = options.target()
    observations: list[MeasurementObservation] = []
    for line, ts, next_ts, usage, power in intervals:
        delta = next_ts - ts
        notes = list(_LIMITATIONS)
        warnings: list[str] = []
        if delta > max(60.0, 10 * median_delta):
            warnings.append(
                f"sampling gap: this interval spans {delta:.1f} s while the median sampling interval is "
                f"{median_delta:.3f} s"
            )
        if skipped_sentinel:
            warnings.append(
                f"skipped {skipped_sentinel} interval(s) where PowerJoular reported -1.0000 "
                "(the monitored process could not be read)"
            )
        if is_process_file:
            notes.append(
                "Process file: only process CPU power is reported; GPU and RAM energy are not included."
            )
        observations.append(
            MeasurementObservation(
                source=SOURCE,
                source_version=options.source_version,
                adapter=ADAPTER_ID,
                measurement_type=MeasurementType.power,
                value=power,
                unit="W",
                target=target,
                period_start=datetime.fromtimestamp(ts, tz=UTC),
                period_end=datetime.fromtimestamp(next_ts, tz=UTC),
                sampled_at=datetime.fromtimestamp(ts, tz=UTC),
                direct_measurement=True,
                method=MeasurementMethod.measured_platform_telemetry,
                evidence_class=EvidenceClass.measured,
                collection_method=(
                    f"PowerJoular CSV column '{power_col}' ({scope}); treated as constant power over "
                    "[sample_i, sample_i+1)."
                ),
                hardware={
                    "source_file_kind": "process" if is_process_file else "system",
                    "column": power_col,
                },
                quality=QualityAssessment(grade=QualityGrade.medium, warnings=warnings, limitations=notes),
                raw_reference=RawReference(
                    source_file=options.source_file,
                    row=line,
                    imported_from=ADAPTER_ID,
                    extra={"cpu_usage": usage, "interval_seconds": delta},
                ),
            )
        )
    return observations
