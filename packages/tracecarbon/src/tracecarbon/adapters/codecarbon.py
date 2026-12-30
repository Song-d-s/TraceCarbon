"""CodeCarbon CSV import adapter (emissions.csv).

Verified against CodeCarbon v3.3.3 output documentation (docs/reference/output.md,
checked 2026-12-27). Every row is one tracked run. Columns used: timestamp, duration,
energy_consumed (kWh), codecarbon_version plus hardware/region metadata for provenance.

CodeCarbon is an estimator: it reads some hardware counters where available and models
the rest. Imported observations are therefore ``estimated`` (never ``measured``).
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime, timedelta, tzinfo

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

SOURCE = "codecarbon"
ADAPTER_ID = "codecarbon-csv"

INFO = register(
    AdapterInfo(
        id=ADAPTER_ID,
        name="CodeCarbon emissions.csv",
        kind="import",
        status="available",
        source="CodeCarbon",
        source_version_checked="v3.3.3 (2026-11-22)",
        license="MIT",
        capabilities=[
            "Imports CodeCarbon CSV rows (emissions.csv, live or final rows)",
            "Uses energy_consumed (kWh) or falls back to cpu_energy + gpu_energy + ram_energy",
            "Derives the run window as [timestamp - duration, timestamp)",
            "Keeps hardware, region and tracking_mode metadata as provenance",
        ],
        limitations=[
            "CodeCarbon mixes hardware counters and models; rows are classified as estimated.",
            "CSV rows do not contain a hostname; pass --host / --container-id / --service explicitly.",
            "For live_output_file rows, only the last row per run_id is the run total; earlier rows are partial totals.",
            "The row timestamp is treated as the end of the run.",
        ],
        required_permissions=["Read access to the CSV file only; no elevated permissions."],
        sample_command=(
            "tracecarbon import codecarbon-csv emissions.csv --host demo-host "
            "--container-id ctr-storefront-01 --service storefront"
        ),
        documentation_url="https://docs.codecarbon.io/latest/reference/output/",
    )
)

_LIMITATIONS = [
    "CodeCarbon estimates energy by combining hardware counters and models (RAM power is modelled on most "
    "platforms; CPU/GPU backends vary), so the value is an estimate, not a direct measurement.",
    "energy_consumed is the total for the tracked scope (machine, process or container per tracking_mode), "
    "not a per-request value.",
    "The CSV timestamp is interpreted as the end of the run; the window is [timestamp - duration, timestamp).",
    "Any PUE configured in CodeCarbon is already included in the reported energy.",
    "Host/container identity is supplied by the importer because the CSV row does not contain it.",
    "For live output files, rows with the same run_id are running totals; only the final row per run is complete.",
    "CodeCarbon writes the timestamp as local wall-clock time without an offset (datetime.now() in v3.3.3). "
    "Naive timestamps are read as UTC unless --utc-offset / utc_offset names the producing host's offset, "
    "so on a non-UTC host pass that offset to align the window with traces.",
]


def _parse_timestamp(value: str, tz: tzinfo) -> datetime:
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise AdapterError(f"unrecognised timestamp {value!r} (expected ISO-8601)") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(UTC)


def parse_codecarbon(text: str, options: ImportOptions) -> list[MeasurementObservation]:
    if not options.has_identity():
        raise AdapterError(
            "CodeCarbon rows carry no host/container identity. Pass at least one of: "
            "--host, --host-id, --container-id, --container-name, --pod, --service."
        )
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise AdapterError("CodeCarbon CSV is empty")
    reader.fieldnames = [f.strip() for f in reader.fieldnames if f is not None]
    required = {"timestamp", "duration"}
    missing = required - set(reader.fieldnames)
    if missing:
        raise AdapterError(f"CodeCarbon CSV is missing required column(s): {', '.join(sorted(missing))}")
    has_energy_consumed = "energy_consumed" in reader.fieldnames
    component_columns = [c for c in ("cpu_energy", "gpu_energy", "ram_energy") if c in reader.fieldnames]
    if not has_energy_consumed and not component_columns:
        raise AdapterError("CodeCarbon CSV has neither 'energy_consumed' nor cpu/gpu/ram_energy columns")

    tz = options.source_tz()
    observations: list[MeasurementObservation] = []
    for row in reader:
        line = reader.line_num
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        energy_consumed_text = (row.get("energy_consumed") or "").strip() if has_energy_consumed else ""
        if energy_consumed_text or not component_columns:
            energy_columns: list[str] = ["energy_consumed"]
        else:
            energy_columns = list(component_columns)
        try:
            end = _parse_timestamp(row["timestamp"] or "", tz)
            duration = float(row["duration"])
            energy_kwh = sum(float(row[c]) for c in energy_columns if (row.get(c) or "").strip() != "")
        except (ValueError, TypeError) as exc:
            raise AdapterError(f"row {line}: {exc}") from exc
        if duration <= 0:
            raise AdapterError(f"row {line}: duration must be positive, got {duration}")
        if energy_kwh < 0:
            raise AdapterError(f"row {line}: energy values must not be negative")
        start = end - timedelta(seconds=duration)

        tracking_mode = (row.get("tracking_mode") or "").strip() or None
        notes = list(_LIMITATIONS)
        if tracking_mode:
            notes.append(f"CodeCarbon tracking_mode={tracking_mode!r} defines the scope of this estimate.")
        if len(energy_columns) > 1:
            notes.append(
                "energy_consumed was absent; the value is the sum of cpu_energy + gpu_energy + ram_energy."
            )

        hardware = {
            key: row.get(key)
            for key in (
                "cpu_model",
                "gpu_model",
                "cpu_count",
                "gpu_count",
                "ram_total_size",
                "os",
                "python_version",
                "country_name",
                "country_iso_code",
                "region",
                "cloud_provider",
                "cloud_region",
                "tracking_mode",
            )
            if (row.get(key) or "").strip()
        }
        target = options.target()
        observations.append(
            MeasurementObservation(
                source=SOURCE,
                source_version=(row.get("codecarbon_version") or options.source_version or "").strip()
                or None,
                adapter=ADAPTER_ID,
                measurement_type=MeasurementType.energy,
                value=energy_kwh,
                unit="kWh",
                target=target,
                period_start=start,
                period_end=end,
                sampled_at=end,
                direct_measurement=False,
                method=MeasurementMethod.modeled_estimate,
                evidence_class=EvidenceClass.estimated,
                collection_method=(
                    "CodeCarbon emissions.csv row: energy_consumed (cpu + gpu + ram energy, kWh, PUE-scaled as "
                    "reported); modelled estimate."
                ),
                hardware=hardware,
                quality=QualityAssessment(
                    grade=QualityGrade.medium,
                    warnings=[],
                    limitations=notes,
                ),
                raw_reference=RawReference(
                    source_file=options.source_file,
                    row=line,
                    imported_from="codecarbon-csv",
                    extra={
                        "run_id": row.get("run_id"),
                        "project_name": row.get("project_name"),
                        "tracking_mode": tracking_mode,
                        "energy_columns": energy_columns,
                        "emissions_kg_reported": row.get("emissions"),
                    },
                ),
            )
        )
    if not observations:
        raise AdapterError("CodeCarbon CSV contained no data rows")
    return observations
