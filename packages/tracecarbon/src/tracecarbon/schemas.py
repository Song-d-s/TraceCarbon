"""Versioned data schemas for TraceCarbon (schema version 1.0).

The schemas keep five concepts strictly separate:

* raw measurement  -> :class:`MeasurementObservation` with ``evidence_class="measured"``
* estimate         -> :class:`MeasurementObservation` with ``evidence_class="estimated"``
* synthetic fixture-> :class:`MeasurementObservation` with ``evidence_class="synthetic"``
* allocation       -> :class:`AllocationRecord` with ``evidence_class="allocated"``
* SCI result       -> :class:`SCIReport` (a derived calculation, never an observation)

Nothing in this module silently converts one category into another.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import SCHEMA_VERSION
from .units import UNIT_DIMENSIONS, UnitError, carbon_to_grams, intensity_to_g_per_kwh, to_base

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

_CONTAINER_PREFIXES = (
    "containerd://",
    "docker://",
    "cri-o://",
    "cri-containerd://",
    "podman://",
    "crio://",
)

# OpenTelemetry resource attributes -> TraceCarbon ResourceIdentity fields.
# Verified against OpenTelemetry semantic conventions v1.46.0 (resource + process + container + k8s).
OTEL_RESOURCE_ATTRIBUTE_MAP: dict[str, str] = {
    "service.name": "service_name",
    "service.namespace": "service_namespace",
    "service.instance.id": "service_instance_id",
    "deployment.environment.name": "deployment_environment",
    "host.name": "host_name",
    "host.id": "host_id",
    "container.id": "container_id",
    "container.name": "container_name",
    "k8s.pod.name": "k8s_pod_name",
    "k8s.namespace.name": "k8s_namespace",
    "k8s.node.name": "k8s_node_name",
    "k8s.container.name": "k8s_container_name",
    "k8s.deployment.name": "k8s_deployment_name",
    "process.pid": "process_pid",
    "process.owner": "process_owner",
    "cloud.provider": "cloud_provider",
    "cloud.region": "cloud_region",
    "cloud.platform": "cloud_platform",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def normalize_container_id(value: str | None) -> str | None:
    """Strip container-runtime URL prefixes so ``docker://abc`` == ``abc``."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    lowered = text.lower()
    for prefix in _CONTAINER_PREFIXES:
        if lowered.startswith(prefix):
            return text[len(prefix) :] or None
    return text


def _clean_optional(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


# ---------------------------------------------------------------------------
# enums
# ---------------------------------------------------------------------------


class EvidenceClass(str, Enum):
    """Where a number sits in the evidence hierarchy. Never convert implicitly."""

    measured = "measured"
    estimated = "estimated"
    allocated = "allocated"
    synthetic = "synthetic"


class MeasurementType(str, Enum):
    energy = "energy"
    power = "power"
    carbon_emissions = "carbon_emissions"
    carbon_intensity = "carbon_intensity"


class MeasurementMethod(str, Enum):
    measured_platform_telemetry = "measured_platform_telemetry"
    measured_hardware_counter = "measured_hardware_counter"
    modeled_estimate = "modeled_estimate"
    synthetic_fixture = "synthetic_fixture"


class QualityGrade(str, Enum):
    high = "high"
    medium = "medium"
    low = "low"
    unknown = "unknown"


class CorrelationStatus(str, Enum):
    correlated = "correlated"
    ambiguous = "ambiguous"
    unmatched = "unmatched"


class SpanKind(str, Enum):
    unspecified = "SPAN_KIND_UNSPECIFIED"
    internal = "SPAN_KIND_INTERNAL"
    server = "SPAN_KIND_SERVER"
    client = "SPAN_KIND_CLIENT"
    producer = "SPAN_KIND_PRODUCER"
    consumer = "SPAN_KIND_CONSUMER"


# ---------------------------------------------------------------------------
# resource identity
# ---------------------------------------------------------------------------


class ResourceIdentity(_Model):
    """Identity signals used to align telemetry with measurement sources."""

    service_name: str | None = None
    service_namespace: str | None = None
    service_instance_id: str | None = None
    deployment_environment: str | None = None
    host_name: str | None = None
    host_id: str | None = None
    container_id: str | None = None
    container_name: str | None = None
    k8s_pod_name: str | None = None
    k8s_namespace: str | None = None
    k8s_node_name: str | None = None
    k8s_container_name: str | None = None
    k8s_deployment_name: str | None = None
    process_pid: int | None = None
    process_owner: str | None = None
    cloud_provider: str | None = None
    cloud_region: str | None = None
    cloud_platform: str | None = None

    @field_validator("container_id", mode="before")
    @classmethod
    def _norm_container_id(cls, v: Any) -> Any:
        return normalize_container_id(v) if isinstance(v, str) else v

    @field_validator(
        "service_name",
        "service_namespace",
        "service_instance_id",
        "deployment_environment",
        "host_name",
        "host_id",
        "container_name",
        "k8s_pod_name",
        "k8s_namespace",
        "k8s_node_name",
        "k8s_container_name",
        "k8s_deployment_name",
        "process_owner",
        "cloud_provider",
        "cloud_region",
        "cloud_platform",
        mode="before",
    )
    @classmethod
    def _clean(cls, v: Any) -> Any:
        return _clean_optional(v)

    def label(self) -> str:
        if self.container_name:
            return f"container/{self.container_name}"
        if self.container_id:
            return f"container/{self.container_id[:16]}"
        if self.k8s_pod_name:
            return f"pod/{self.k8s_namespace + '/' if self.k8s_namespace else ''}{self.k8s_pod_name}"
        if self.host_name:
            return f"host/{self.host_name}"
        if self.host_id:
            return f"host/{self.host_id}"
        if self.service_name:
            return f"service/{self.service_name}"
        return "unidentified target"


# ---------------------------------------------------------------------------
# trace records
# ---------------------------------------------------------------------------


class SpanRecord(_Model):
    schema_version: str = SCHEMA_VERSION
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    name: str
    kind: str = SpanKind.internal.value
    service_name: str
    start_time: datetime
    end_time: datetime
    duration_ms: float
    status_code: str = "STATUS_CODE_UNSET"
    attributes: dict[str, Any] = Field(default_factory=dict)
    resource_attributes: dict[str, Any] = Field(default_factory=dict)
    resource: ResourceIdentity
    scope_name: str | None = None
    scope_version: str | None = None
    ingested_at: datetime = Field(default_factory=utcnow)

    @field_validator("start_time", "end_time", "ingested_at")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)

    @model_validator(mode="after")
    def _check_window(self) -> SpanRecord:
        if self.end_time < self.start_time:
            raise ValueError("span end_time must not be earlier than start_time")
        return self


# ---------------------------------------------------------------------------
# measurement observations
# ---------------------------------------------------------------------------


class QualityAssessment(_Model):
    grade: QualityGrade = QualityGrade.unknown
    warnings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class RawReference(_Model):
    source_file: str | None = None
    row: int | None = None
    imported_from: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class MeasurementObservation(_Model):
    """One raw measurement or estimate as reported by a source.

    ``value``/``unit`` are what the source gave us. ``normalized_value``/``normalized_unit``
    are the same quantity in the dimension's base unit (J, W, gCO2e, gCO2e/kWh).
    """

    schema_version: str = SCHEMA_VERSION
    observation_id: str = ""
    source: str
    source_version: str | None = None
    adapter: str
    measurement_type: MeasurementType
    value: float
    unit: str
    normalized_value: float = 0.0
    normalized_unit: str = ""
    target: ResourceIdentity
    period_start: datetime
    period_end: datetime
    sampled_at: datetime | None = None
    direct_measurement: bool
    method: MeasurementMethod
    evidence_class: EvidenceClass | None = None
    collection_method: str
    hardware: dict[str, Any] = Field(default_factory=dict)
    quality: QualityAssessment = Field(default_factory=QualityAssessment)
    raw_reference: RawReference = Field(default_factory=RawReference)
    created_at: datetime = Field(default_factory=utcnow)

    @field_validator("period_start", "period_end", "sampled_at", "created_at")
    @classmethod
    def _utc(cls, v: datetime | None) -> datetime | None:
        return ensure_utc(v) if v is not None else None

    @model_validator(mode="after")
    def _derive(self) -> MeasurementObservation:
        if self.period_end <= self.period_start:
            raise ValueError("observation period_end must be later than period_start")
        info = UNIT_DIMENSIONS.get(self.unit)
        if info is None:
            raise ValueError(f"unknown unit {self.unit!r}")
        dimension, base = info
        expected = {
            MeasurementType.energy: "energy",
            MeasurementType.power: "power",
            MeasurementType.carbon_emissions: "carbon",
            MeasurementType.carbon_intensity: "carbon_intensity",
        }[self.measurement_type]
        if dimension != expected:
            raise ValueError(
                f"measurement_type {self.measurement_type.value!r} requires a {expected} unit, got {self.unit!r}"
            )
        base_value, base_unit = to_base(self.value, self.unit)
        self.normalized_value = base_value
        self.normalized_unit = base_unit

        if self.method == MeasurementMethod.synthetic_fixture:
            derived = EvidenceClass.synthetic
        elif self.direct_measurement and self.method in (
            MeasurementMethod.measured_platform_telemetry,
            MeasurementMethod.measured_hardware_counter,
        ):
            derived = EvidenceClass.measured
        else:
            derived = EvidenceClass.estimated
        if self.evidence_class is not None and self.evidence_class != derived:
            raise ValueError(
                f"evidence_class {self.evidence_class.value!r} contradicts method/direct_measurement "
                f"(derived {derived.value!r})"
            )
        self.evidence_class = derived
        if not self.observation_id:
            self.observation_id = make_observation_id(self)
        return self

    def duration_seconds(self) -> float:
        return (self.period_end - self.period_start).total_seconds()


def make_observation_id(obs: MeasurementObservation) -> str:
    """Deterministic id so re-importing the same source row is idempotent."""
    key = {
        "source": obs.source,
        "source_version": obs.source_version,
        "adapter": obs.adapter,
        "type": obs.measurement_type.value,
        "value": obs.value,
        "unit": obs.unit,
        "start": obs.period_start.isoformat(),
        "end": obs.period_end.isoformat(),
        "target": obs.target.model_dump(exclude_none=True),
        "raw": obs.raw_reference.model_dump(exclude_none=True),
        "row": obs.raw_reference.row,
    }
    digest = hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    return f"obs_{digest[:16]}"


# ---------------------------------------------------------------------------
# correlation result models (derived, not stored as evidence)
# ---------------------------------------------------------------------------


class CorrelationBasis(str, Enum):
    container_id = "container_id"
    pod_name = "pod_name"
    host_id = "host_id"
    host_name = "host_name"
    service_name = "service_name"
    none = "none"


BASIS_STRENGTH: dict[CorrelationBasis, int] = {
    CorrelationBasis.container_id: 5,
    CorrelationBasis.pod_name: 4,
    CorrelationBasis.host_id: 3,
    CorrelationBasis.host_name: 3,
    CorrelationBasis.service_name: 1,
    CorrelationBasis.none: 0,
}


class CorrelationMatch(_Model):
    observation_id: str
    basis: CorrelationBasis
    overlap_seconds: float
    observation_fraction_in_span_window: float
    source: str
    measurement_type: MeasurementType
    value: float
    unit: str
    evidence_class: EvidenceClass
    note: str


class SpanCorrelation(_Model):
    trace_id: str
    span_id: str
    service_name: str
    status: CorrelationStatus
    basis: CorrelationBasis | None = None
    matches: list[CorrelationMatch] = Field(default_factory=list)
    candidate_observation_ids: list[str] = Field(default_factory=list)
    reason: str = ""
    warnings: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# allocations
# ---------------------------------------------------------------------------

ALLOCATION_POLICY_ID = "concurrent-equal-share/v1"
ALLOCATION_BASIS = "uniform_window_energy_shared_equally_between_concurrent_spans"


class AllocationRecord(_Model):
    schema_version: str = SCHEMA_VERSION
    allocation_id: str
    run_id: str
    policy: str = ALLOCATION_POLICY_ID
    policy_version: str = "1"
    policy_parameters: dict[str, Any] = Field(default_factory=dict)
    observation_ids: list[str]
    trace_id: str
    span_id: str
    service_name: str
    target_basis: CorrelationBasis
    allocated_joules: float
    allocated_unit: str = "J"
    evidence_class: EvidenceClass = EvidenceClass.allocated
    basis: str = ALLOCATION_BASIS
    inputs: dict[str, Any] = Field(default_factory=dict)
    quality: QualityAssessment
    assumptions: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    engine_version: str
    computed_at: datetime = Field(default_factory=utcnow)


class UnattributedSlice(_Model):
    observation_id: str
    service_name: str
    start: datetime
    end: datetime
    joules: float


class AllocationRun(_Model):
    schema_version: str = SCHEMA_VERSION
    run_id: str
    policy: str = ALLOCATION_POLICY_ID
    policy_version: str = "1"
    policy_parameters: dict[str, Any] = Field(default_factory=dict)
    window_start: datetime
    window_end: datetime
    created_at: datetime = Field(default_factory=utcnow)
    observations_considered: int = 0
    observations_allocated: int = 0
    observations_skipped: int = 0
    spans_considered: int = 0
    spans_allocated: int = 0
    matched_observation_joules: float = 0.0
    allocated_joules_total: float = 0.0
    unattributed_joules_total: float = 0.0
    conservation_ratio: float = 0.0
    unattributed: list[UnattributedSlice] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    engine_version: str


# ---------------------------------------------------------------------------
# SCI calculation
# ---------------------------------------------------------------------------

SCI_SPEC_VERSION = "1.1.0"
SCI_ISO_REFERENCE = "ISO/IEC 21031:2024"
SCI_SPEC_CITATION = "Software Carbon Intensity (SCI) Specification v1.1.0, Green Software Foundation"
SCI_DISCLAIMER = (
    "TraceCarbon performs the SCI arithmetic on inputs you or your integrations provide. "
    "It does not certify compliance with ISO/IEC 21031:2024 and does not verify the inputs."
)


class SCIInputValue(_Model):
    value: float = Field(ge=0)
    unit: str
    source: str = Field(min_length=1, max_length=300)
    evidence_class: EvidenceClass
    note: str | None = Field(default=None, max_length=500)

    @field_validator("unit")
    @classmethod
    def _known_unit(cls, v: str) -> str:
        if v not in UNIT_DIMENSIONS:
            raise ValueError(f"unknown unit {v!r}")
        return v


class SCICalculationRequest(_Model):
    boundary: str = Field(min_length=3, max_length=2000)
    functional_unit: str = Field(min_length=1, max_length=160)
    r_value: float = Field(gt=0)
    period_start: datetime
    period_end: datetime
    energy: SCIInputValue | None = None
    carbon_intensity: SCIInputValue | None = None
    embodied: SCIInputValue | None = None
    assumptions: list[str] = Field(default_factory=list, max_length=30)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("period_start", "period_end")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)

    @field_validator("energy")
    @classmethod
    def _energy_unit(cls, v: SCIInputValue | None) -> SCIInputValue | None:
        if v is not None and UNIT_DIMENSIONS[v.unit][0] != "energy":
            raise ValueError(f"energy must use an energy unit (J, Wh, kWh, ...), got {v.unit!r}")
        return v

    @field_validator("carbon_intensity")
    @classmethod
    def _intensity_unit(cls, v: SCIInputValue | None) -> SCIInputValue | None:
        if v is not None and UNIT_DIMENSIONS[v.unit][0] != "carbon_intensity":
            raise ValueError(f"carbon_intensity must use gCO2e/kWh or a convertible unit, got {v.unit!r}")
        return v

    @field_validator("embodied")
    @classmethod
    def _embodied_unit(cls, v: SCIInputValue | None) -> SCIInputValue | None:
        if v is not None and UNIT_DIMENSIONS[v.unit][0] != "carbon":
            raise ValueError(f"embodied must use a carbon mass unit (gCO2e, kgCO2e, ...), got {v.unit!r}")
        return v

    @model_validator(mode="after")
    def _period(self) -> SCICalculationRequest:
        if self.period_end <= self.period_start:
            raise ValueError("period_end must be later than period_start")
        return self


class SCIStep(_Model):
    step: str
    description: str
    formula: str
    value: float | None = None
    unit: str | None = None


class SCIResult(_Model):
    sci_value: float
    unit: str  # "gCO2e per <functional_unit>"


class SCIReport(_Model):
    schema_version: str = SCHEMA_VERSION
    report_id: str
    specification: str = SCI_SPEC_CITATION
    specification_version: str = SCI_SPEC_VERSION
    iso_reference: str = SCI_ISO_REFERENCE
    status: Literal["complete", "incomplete"]
    inputs: SCICalculationRequest
    normalized: dict[str, float | None] = Field(default_factory=dict)
    missing_inputs: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    steps: list[SCIStep] = Field(default_factory=list)
    operational_emissions_g: float | None = None
    embodied_emissions_g: float | None = None
    total_emissions_g: float | None = None
    result: SCIResult | None = None
    assumptions: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    disclaimer: str = SCI_DISCLAIMER
    created_at: datetime = Field(default_factory=utcnow)
    engine_version: str
    report_sha256: str = ""


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


__all__ = [
    "ALLOCATION_BASIS",
    "ALLOCATION_POLICY_ID",
    "BASIS_STRENGTH",
    "OTEL_RESOURCE_ATTRIBUTE_MAP",
    "SCI_DISCLAIMER",
    "SCI_ISO_REFERENCE",
    "SCI_SPEC_CITATION",
    "SCI_SPEC_VERSION",
    "AllocationRecord",
    "AllocationRun",
    "CorrelationBasis",
    "CorrelationMatch",
    "CorrelationStatus",
    "EvidenceClass",
    "MeasurementMethod",
    "MeasurementObservation",
    "MeasurementType",
    "QualityAssessment",
    "QualityGrade",
    "RawReference",
    "ResourceIdentity",
    "SCIInputValue",
    "SCICalculationRequest",
    "SCIReport",
    "SCIResult",
    "SCIStep",
    "SpanCorrelation",
    "SpanKind",
    "SpanRecord",
    "UnattributedSlice",
    "UnitError",
    "carbon_to_grams",
    "ensure_utc",
    "intensity_to_g_per_kwh",
    "make_observation_id",
    "new_id",
    "normalize_container_id",
    "utcnow",
]
