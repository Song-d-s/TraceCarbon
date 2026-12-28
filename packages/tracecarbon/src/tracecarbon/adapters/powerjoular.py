"""PowerJoular CSV import adapter.

Verified against PowerJoular 2.0.0 documentation (Exporting Power Data, checked 2026-12-27):

* system file:  ``Timestamp,CPU Usage,Total Power,CPU Power,GPU Power``
* process file: ``Timestamp,CPU Usage,CPU Power``

Each row is a power sample. TraceCarbon turns consecutive samples into constant-power
intervals ``[t_i, t_{i+1})`` using the power of sample ``i`` (left Riemann sum). The
last sample has no known duration and is therefore not imported.
"""

from __future__ import annotations

import csv
import io
import statistics
from datetime import UTC, datetime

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
        ],
        limitations=[
            "PowerJoular hardware access varies by OS/CPU; counter-based readings are platform telemetry.",
            "The final sample is dropped because its interval is unknown.",
            "One-second sampling is coarse relative to sub-second spans.",
            "A gap longer than 60 s between samples is kept but flagged as a sampling gap.",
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
]


def _parse_ts(raw: str) -> float:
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
        dt = dt.replace(tzinfo=UTC)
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

    rows: list[tuple[int, float, float, float | None]] = []
    for row in reader:
        line = reader.line_num
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        try:
            ts = _parse_ts(row[ts_col] or "")
            power = float(row[power_col] or "")
            usage = float(row[usage_col]) if usage_col and (row.get(usage_col) or "").strip() else None
        except ValueError as exc:
            raise AdapterError(f"row {line}: {exc}") from exc
        if power < 0:
            raise AdapterError(f"row {line}: power must not be negative")
        rows.append((line, ts, power, usage))

    if len(rows) < 2:
        raise AdapterError("PowerJoular CSV needs at least two samples to form an interval")

    deltas = [b[1] - a[1] for a, b in zip(rows, rows[1:], strict=False) if b[1] > a[1]]
    median_delta = statistics.median(deltas) if deltas else 1.0

    scope = "process CPU power" if is_process_file else "system Total Power"
    target = options.target()
    observations: list[MeasurementObservation] = []
    for (line, ts, power, usage), (_next_line, next_ts, _p, _u) in zip(rows, rows[1:], strict=False):
        if next_ts <= ts:
            raise AdapterError(f"row {_next_line}: timestamp is not strictly increasing")
        delta = next_ts - ts
        notes = list(_LIMITATIONS)
        warnings: list[str] = []
        if delta > max(60.0, 10 * median_delta):
            warnings.append(
                f"sampling gap: this interval spans {delta:.1f} s while the median sampling interval is "
                f"{median_delta:.3f} s"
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
