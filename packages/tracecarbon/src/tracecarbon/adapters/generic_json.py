"""Generic JSON import adapter for already-normalised observations.

Many tools can export a JSON array of interval records. This adapter accepts a documented
flat shape so any exporter can be bridged without writing Python. It does **not** trust
the caller: every observation must declare its own method, direct/indirect status and
evidence is derived by the schema, exactly like the built-in adapters.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, tzinfo

from ..schemas import (
    EvidenceClass,
    MeasurementMethod,
    MeasurementObservation,
    MeasurementType,
    QualityAssessment,
    QualityGrade,
    RawReference,
    ResourceIdentity,
)
from .base import AdapterError, AdapterInfo, ImportOptions, register

ADAPTER_ID = "generic-json"

INFO = register(
    AdapterInfo(
        id=ADAPTER_ID,
        name="Generic JSON observations",
        kind="import",
        status="available",
        source="User-supplied exporter",
        source_version_checked="shape 1.0 (2026-12-27)",
        license="n/a (format)",
        capabilities=[
            "Imports an array of {source, measurement_type, value, unit, period_start, period_end, ...}",
            "Keeps every declaration (method, quality, target identity, hardware) verbatim",
            "Validates units, timestamps and evidence class against the same schema as built-in adapters",
        ],
        limitations=[
            "Garbage in, garbage out: TraceCarbon cannot verify how the exporter produced a value.",
            "The importer's own identity is never inferred; target identity must be in the JSON or supplied by flags.",
            "Timestamps without an offset are read as UTC unless --utc-offset / utc_offset is given.",
        ],
        required_permissions=["File read access only."],
        sample_command="tracecarbon import generic-json observations.json",
        documentation_url=None,
    )
)

_ALLOWED_METHODS = {m.value for m in MeasurementMethod}


def parse_generic_json(text: str, options: ImportOptions) -> list[MeasurementObservation]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AdapterError(f"invalid JSON: {exc}") from exc
    if isinstance(data, dict) and "observations" in data:
        data = data["observations"]
    if not isinstance(data, list) or not data:
        raise AdapterError("expected a non-empty JSON array of observations (or {observations: [...]})")

    tz = options.source_tz()
    observations: list[MeasurementObservation] = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise AdapterError(f"item {index}: expected an object")
        try:
            target_data = item.get("target") or {}
            merged = {**target_data}
            if not merged and options.has_identity():
                merged = options.target().model_dump(exclude_none=True)
            target = ResourceIdentity(**merged)
            method = str(item.get("method", ""))
            if method not in _ALLOWED_METHODS:
                raise AdapterError(f"item {index}: method must be one of {sorted(_ALLOWED_METHODS)}")
            direct = bool(item.get("direct_measurement", False))
            evidence_raw = item.get("evidence_class")
            evidence = EvidenceClass(evidence_raw) if evidence_raw else None
            period_start = _dt(item["period_start"], "period_start", index, tz)
            period_end = _dt(item["period_end"], "period_end", index, tz)
            sampled_at = _dt(item["sampled_at"], "sampled_at", index, tz) if item.get("sampled_at") else None
            quality_in = item.get("quality") or {}
            quality = QualityAssessment(
                grade=QualityGrade(quality_in.get("grade", "unknown")),
                warnings=list(quality_in.get("warnings", [])),
                limitations=list(quality_in.get("limitations", [])),
            )
            observations.append(
                MeasurementObservation(
                    source=str(item.get("source", "generic")),
                    source_version=item.get("source_version"),
                    adapter=ADAPTER_ID,
                    measurement_type=MeasurementType(item["measurement_type"]),
                    value=float(item["value"]),
                    unit=str(item["unit"]),
                    target=target,
                    period_start=period_start,
                    period_end=period_end,
                    sampled_at=sampled_at,
                    direct_measurement=direct,
                    method=MeasurementMethod(method),
                    evidence_class=evidence,
                    collection_method=str(item.get("collection_method", "generic-json import")),
                    hardware=dict(item.get("hardware") or {}),
                    quality=quality,
                    raw_reference=RawReference(
                        source_file=options.source_file,
                        row=index + 2,
                        imported_from=ADAPTER_ID,
                    ),
                )
            )
        except AdapterError:
            raise
        except Exception as exc:  # pydantic validation errors etc.
            raise AdapterError(f"item {index}: {exc}") from exc
    return observations


def _dt(value: object, field_name: str, index: int, tz: tzinfo) -> datetime:
    if not isinstance(value, str):
        raise AdapterError(f"item {index}: {field_name} must be an ISO-8601 string")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AdapterError(f"item {index}: invalid {field_name} {value!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(UTC)
