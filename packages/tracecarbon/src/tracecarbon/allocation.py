"""Allocation policies: ``concurrent-equal-share/v1`` (default) and ``cpu-time-weighted/v1``.

What it does
------------
Takes each accepted energy (or constant-power) observation for a target resource and
distributes the observation's energy over its time window:

* the energy is treated as uniform in time inside the observation window;
* the window is cut into slices at every span start/end (half-open ``[start, end)``);
* in each slice, the active spans that belong to the observation's target share the
  slice's energy according to the selected policy:

  - ``concurrent-equal-share/v1`` divides the slice equally among the active spans;
  - ``cpu-time-weighted/v1`` divides the slice in proportion to each active span's
    weight, which is its recorded CPU time (span attribute ``tracecarbon.cpu_time_ms``)
    when that attribute is a positive finite number, otherwise its wall-clock duration
    in milliseconds as a documented CPU-time proxy;

* slices with no active span are recorded as **unattributed** energy and are never
  pushed onto other spans.

What it deliberately does not do
--------------------------------
* It does not claim a span's energy was measured.
* It does not treat CPU time or duration as energy; a weight only divides a slice.
* It does not sum overlapping spans: overlap shares, so parent/child or concurrent
  requests can never be charged more than the measured window total.
* It does not allocate the same window twice: overlapping observations for the same
  target are skipped with a warning, and container-scoped observations take precedence
  over host/service-scoped ones for the spans they cover.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import ENGINE_VERSION
from .correlation import identity_basis
from .schemas import (
    ALLOCATION_BASIS,
    ALLOCATION_POLICY_ID,
    BASIS_STRENGTH,
    AllocationRecord,
    AllocationRun,
    CorrelationBasis,
    MeasurementObservation,
    MeasurementType,
    QualityAssessment,
    QualityGrade,
    ResourceIdentity,
    SpanRecord,
    UnattributedSlice,
    new_id,
    utcnow,
)

POLICY_ID = ALLOCATION_POLICY_ID
POLICY_VERSION = "1"
DEFAULT_POLICY_ID = POLICY_ID
CPU_TIME_POLICY_ID = "cpu-time-weighted/v1"
CPU_TIME_ATTRIBUTE = "tracecarbon.cpu_time_ms"
CPU_TIME_WEIGHTED_BASIS = (
    "uniform_window_energy_shared_between_concurrent_spans_weighted_by_cpu_time_or_duration_proxy"
)

ASSUMPTIONS: list[str] = [
    "Energy inside an observation window is uniformly distributed in time (constant average power).",
    "Each time slice is divided equally among the eligible spans that are active in that slice.",
    "Only spans whose resource identity matches the observation target are eligible.",
    "Slices with no active eligible span are reported as unattributed and never reassigned.",
    "More specific identity tiers (container, pod) take precedence over host and service tiers for a span.",
    "A span can overlap several consecutive observations of the same target, but never two overlapping windows.",
    "Parent and child spans are treated alike: overlap is shared, never added, so a trace is charged at most "
    "the measured total of its windows.",
    "The result is an allocation of a measured or estimated total, not a measurement of the span's own energy.",
]

LIMITATIONS: list[str] = [
    "Concurrency is inferred from span start/end timestamps; untraced or unsampled work is not represented.",
    "Equal sharing is a policy choice, not a physical law: two concurrent spans with different resource intensity "
    "receive the same share.",
    "Spans that are very short compared with the observation window are weighted only by the time they occupy.",
    "Background energy inside a window that overlaps active spans is spread across those spans; it is not isolated.",
    "Identity mismatches or missing resource attributes prevent an otherwise valid span from being allocated.",
]

CPU_TIME_WEIGHTED_ASSUMPTIONS: list[str] = [
    "Energy inside an observation window is uniformly distributed in time (constant average power).",
    "Each time slice is divided among the eligible spans active in that slice in proportion to their weight.",
    "A span's weight is the tracecarbon.cpu_time_ms span attribute in milliseconds when that attribute is a "
    "positive finite number; otherwise it is the span's wall-clock duration in milliseconds as a documented "
    "CPU-time proxy. Both forms are expressed in milliseconds.",
    "Only spans whose resource identity matches the observation target are eligible.",
    "Slices with no active eligible span are reported as unattributed and never reassigned.",
    "More specific identity tiers (container, pod) take precedence over host and service tiers for a span.",
    "A span can overlap several consecutive observations of the same target, but never two overlapping windows.",
    "Parent and child spans are treated alike: overlap is shared, never added, so a trace is charged at most "
    "the measured total of its windows.",
    "The result is an allocation of a measured or estimated total, not a measurement of the span's own energy.",
]

CPU_TIME_WEIGHTED_LIMITATIONS: list[str] = [
    "Concurrency is inferred from span start/end timestamps; untraced or unsampled work is not represented.",
    "CPU-time weighting is a model, not a measurement: tracecarbon.cpu_time_ms is self-reported by the "
    "instrumented service and may be missing, coarse or wrong, while the wall-clock duration proxy includes "
    "waiting and I/O.",
    "Weights only describe relative shares within one observation's active span set; they are not comparable "
    "across observations or runs.",
    "Background energy inside a window that overlaps active spans is spread across those spans; it is not isolated.",
    "Identity mismatches or missing resource attributes prevent an otherwise valid span from being allocated.",
]

_GRADE_CAP: dict[QualityGrade, QualityGrade] = {
    QualityGrade.high: QualityGrade.medium,
    QualityGrade.medium: QualityGrade.medium,
    QualityGrade.low: QualityGrade.low,
    QualityGrade.unknown: QualityGrade.unknown,
}


class AllocationPolicyError(ValueError):
    """Unknown or unsupported allocation policy."""


@dataclass(frozen=True)
class PolicyParameter:
    """One documented, fixed parameter of a versioned allocation policy."""

    name: str
    value: Any
    description: str


@dataclass(frozen=True)
class AllocationPolicy:
    """A versioned allocation policy in the registry."""

    id: str
    version: str
    title: str
    description: str
    basis: str
    weighting: str
    assumptions: tuple[str, ...]
    limitations: tuple[str, ...]
    parameters: tuple[PolicyParameter, ...] = ()
    default: bool = False

    def parameter_values(self) -> dict[str, Any]:
        """The effective parameter mapping recorded on every run and allocation record."""
        return {p.name: p.value for p in self.parameters}

    def info(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "title": self.title,
            "description": self.description,
            "basis": self.basis,
            "default": self.default,
            "assumptions": list(self.assumptions),
            "limitations": list(self.limitations),
            "parameters": [
                {"name": p.name, "value": p.value, "description": p.description} for p in self.parameters
            ],
        }


_POLICY_REGISTRY: dict[str, AllocationPolicy] = {}


def register_policy(policy: AllocationPolicy, *, replace: bool = False) -> None:
    """Register a policy under its versioned id. Duplicate ids are refused unless ``replace``."""
    if policy.id in _POLICY_REGISTRY and not replace:
        raise AllocationPolicyError(f"allocation policy {policy.id!r} is already registered")
    _POLICY_REGISTRY[policy.id] = policy


def get_policy(policy_id: str) -> AllocationPolicy:
    try:
        return _POLICY_REGISTRY[policy_id]
    except KeyError:
        supported = ", ".join(_POLICY_REGISTRY)
        raise AllocationPolicyError(
            f"unknown allocation policy {policy_id!r}; supported: {supported}"
        ) from None


def allocation_policies() -> list[AllocationPolicy]:
    """Registered policies in registration order (default first)."""
    return list(_POLICY_REGISTRY.values())


def policy_registry_info() -> dict[str, Any]:
    return {
        "default": DEFAULT_POLICY_ID,
        "policies": [p.info() for p in allocation_policies()],
    }


register_policy(
    AllocationPolicy(
        id=POLICY_ID,
        version=POLICY_VERSION,
        title="Concurrent equal share",
        description=(
            "Each observation's energy is spread uniformly over its window and every time slice is divided "
            "equally among the eligible spans active in that slice."
        ),
        basis=ALLOCATION_BASIS,
        weighting="equal",
        assumptions=tuple(ASSUMPTIONS),
        limitations=tuple(LIMITATIONS),
        default=True,
    )
)

register_policy(
    AllocationPolicy(
        id=CPU_TIME_POLICY_ID,
        version="1",
        title="Concurrent share weighted by CPU time",
        description=(
            "Each observation's energy is spread uniformly over its window; every time slice is divided "
            "among the eligible spans active in that slice in proportion to their weight. A span's weight is "
            "its tracecarbon.cpu_time_ms attribute in milliseconds when that attribute is a positive finite "
            "number, otherwise its wall-clock duration in milliseconds as a CPU-time proxy."
        ),
        basis=CPU_TIME_WEIGHTED_BASIS,
        weighting="cpu_time",
        assumptions=tuple(CPU_TIME_WEIGHTED_ASSUMPTIONS),
        limitations=tuple(CPU_TIME_WEIGHTED_LIMITATIONS),
        parameters=(
            PolicyParameter(
                name="cpu_time_attribute",
                value=CPU_TIME_ATTRIBUTE,
                description=(
                    "Span attribute read as recorded CPU time in milliseconds. It is allow-listed by default; "
                    "when absent or not a positive finite number the span falls back to its duration."
                ),
            ),
            PolicyParameter(
                name="weight_unit",
                value="ms",
                description="Unit shared by the attribute value and the duration fallback so weights are comparable.",
            ),
            PolicyParameter(
                name="fallback_weight_basis",
                value="span_duration_ms",
                description=(
                    "Weight used when the attribute is missing or invalid: span end minus start in milliseconds, "
                    "a documented proxy for CPU time, not a measurement of it."
                ),
            ),
        ),
    )
)


@dataclass
class _SpanState:
    span: SpanRecord
    best_strength: int = 0
    windows_by_target: dict[str, list[tuple[float, float]]] = field(default_factory=lambda: defaultdict(list))


def _target_key(target: ResourceIdentity) -> str:
    return target.model_dump_json(exclude_none=True)


def _scope_rank(target: ResourceIdentity) -> int:
    if target.container_id:
        return BASIS_STRENGTH[CorrelationBasis.container_id]
    if target.k8s_pod_name:
        return BASIS_STRENGTH[CorrelationBasis.pod_name]
    if target.host_id:
        return BASIS_STRENGTH[CorrelationBasis.host_id]
    if target.host_name:
        return BASIS_STRENGTH[CorrelationBasis.host_name]
    if target.service_name:
        return BASIS_STRENGTH[CorrelationBasis.service_name]
    return 0


def _observation_energy_joules(obs: MeasurementObservation) -> float:
    if obs.measurement_type == MeasurementType.energy:
        return float(obs.normalized_value)  # base unit J
    if obs.measurement_type == MeasurementType.power:
        return float(obs.normalized_value) * obs.duration_seconds()  # W * s
    return 0.0


def _span_weight(span: SpanRecord, policy: AllocationPolicy) -> tuple[float, str]:
    """Return ``(weight, source)`` for one eligible span. Weights are always > 0."""
    if policy.weighting == "equal":
        return 1.0, "equal"
    raw = span.attributes.get(CPU_TIME_ATTRIBUTE)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(raw) and raw > 0:
        return float(raw), "cpu_time_attribute"
    duration_ms = (span.end_time - span.start_time).total_seconds() * 1000.0
    return duration_ms, "duration_proxy"


def allocate(
    observations: list[MeasurementObservation],
    spans: list[SpanRecord],
    *,
    policy: str = DEFAULT_POLICY_ID,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
) -> tuple[list[AllocationRecord], AllocationRun]:
    """Run the selected allocation policy and return ``(records, run)``."""
    policy_def = get_policy(policy)
    parameters = policy_def.parameter_values()

    run_id = new_id("alr")
    computed_at = utcnow()
    warnings: list[str] = []

    usable = [
        o
        for o in observations
        if o.measurement_type in (MeasurementType.energy, MeasurementType.power) and o.normalized_value > 0
    ]
    usable_ids = {o.observation_id for o in usable}
    for o in observations:
        if o.observation_id not in usable_ids or o.normalized_value <= 0:
            warnings.append(
                f"observation {o.observation_id} ({o.measurement_type.value}) is not an energy or power "
                "observation and was not allocated"
            )

    # Filter by optional run window (observations that intersect it).
    if isinstance(window_start, datetime) and isinstance(window_end, datetime):
        usable = [o for o in usable if o.period_end > window_start and o.period_start < window_end]
    else:
        window_start = min((o.period_start for o in usable), default=utcnow())
        window_end = max((o.period_end for o in usable), default=window_start)

    # Most specific observations first; deterministic tie-breaks.
    usable.sort(key=lambda o: (-_scope_rank(o.target), o.period_start, o.source, o.observation_id))

    spans_by_service: dict[str, list[SpanRecord]] = defaultdict(list)
    for s in spans:
        if s.end_time > s.start_time:
            spans_by_service[s.service_name].append(s)
    zero_duration = len(spans) - sum(len(v) for v in spans_by_service.values())
    if zero_duration:
        warnings.append(f"{zero_duration} zero-duration span(s) occupy no time and receive no allocation")

    span_state: dict[str, _SpanState] = {
        s.span_id: _SpanState(span=s) for group in spans_by_service.values() for s in group
    }

    accepted_intervals: dict[str, list[tuple[float, float]]] = defaultdict(list)
    records: list[AllocationRecord] = []
    unattributed: list[UnattributedSlice] = []
    matched_joules = 0.0
    allocated_total = 0.0
    unattributed_total = 0.0
    observations_allocated = 0

    for obs in usable:
        w0 = obs.period_start.timestamp()
        w1 = obs.period_end.timestamp()
        window_len = w1 - w0
        energy = _observation_energy_joules(obs)
        tkey = _target_key(obs.target)

        # 1. Never allocate two overlapping windows for the same target.
        clash = next(
            (iv for iv in accepted_intervals[tkey] if min(w1, iv[1]) - max(w0, iv[0]) > 1e-9),
            None,
        )
        if clash is not None:
            warnings.append(
                f"observation {obs.observation_id} overlaps an already allocated window for the same target "
                "and was skipped to avoid double counting"
            )
            continue

        # 2. Eligible spans with identity + time overlap, subject to precedence rules.
        eligible: list[tuple[SpanRecord, float, float, CorrelationBasis]] = []
        skipped_by_precedence = 0
        for s in spans:
            basis, _note = identity_basis(s.resource, obs.target)
            if basis == CorrelationBasis.none:
                continue
            strength = BASIS_STRENGTH[basis]
            cs = max(s.start_time.timestamp(), w0)
            ce = min(s.end_time.timestamp(), w1)
            if ce - cs <= 1e-9:
                continue
            state = span_state[s.span_id]
            if state.best_strength > strength:
                skipped_by_precedence += 1
                continue
            if state.best_strength == strength:
                other_overlap = any(
                    min(w1, iv[1]) - max(w0, iv[0]) > 1e-9
                    for other_key, intervals in state.windows_by_target.items()
                    if other_key != tkey
                    for iv in intervals
                )
                if other_overlap:
                    skipped_by_precedence += 1
                    continue
            eligible.append((s, cs, ce, basis))

        if skipped_by_precedence:
            warnings.append(
                f"{skipped_by_precedence} span(s) were not eligible for observation {obs.observation_id} "
                "because they already receive energy from a more specific or conflicting target"
            )

        matched_joules += energy
        observations_allocated += 1

        if not eligible:
            unattributed_total += energy
            unattributed.append(
                UnattributedSlice(
                    observation_id=obs.observation_id,
                    service_name=obs.target.service_name or obs.target.label(),
                    start=obs.period_start,
                    end=obs.period_end,
                    joules=energy,
                )
            )
            warnings.append(
                f"observation {obs.observation_id} has no active eligible spans; all {energy:.3f} J is unattributed"
            )
            accepted_intervals[tkey].append((w0, w1))
            continue

        weights = {s.span_id: _span_weight(s, policy_def) for s, _cs, _ce, _basis in eligible}

        # 3. Boundary sweep over half-open windows [start, end).
        boundaries = {w0, w1}
        for _s, cs, ce, _basis in eligible:
            boundaries.add(cs)
            boundaries.add(ce)
        points = sorted(boundaries)

        energy_per_span: dict[str, float] = defaultdict(float)
        slices_per_span: dict[str, int] = defaultdict(int)
        active_seconds_per_span: dict[str, float] = defaultdict(float)
        max_concurrency = 0
        obs_unattributed = 0.0

        for a, b in zip(points, points[1:], strict=False):
            if b - a <= 1e-12:
                continue
            active = [s for s, cs, ce, _basis in eligible if cs <= a and ce >= b]
            slice_energy = energy * (b - a) / window_len
            if not active:
                obs_unattributed += slice_energy
                continue
            max_concurrency = max(max_concurrency, len(active))
            total_weight = sum(weights[s.span_id][0] for s in active)
            for s in active:
                share = slice_energy * weights[s.span_id][0] / total_weight
                energy_per_span[s.span_id] += share
                slices_per_span[s.span_id] += 1
                active_seconds_per_span[s.span_id] += b - a

        unattributed_total += obs_unattributed
        if obs_unattributed > 0:
            # Report the contiguous unattributed part as [first start .. last end] kept simple:
            # record the whole window's unattributed share against the observation.
            unattributed.append(
                UnattributedSlice(
                    observation_id=obs.observation_id,
                    service_name=obs.target.service_name or obs.target.label(),
                    start=obs.period_start,
                    end=obs.period_end,
                    joules=obs_unattributed,
                )
            )

        accepted_intervals[tkey].append((w0, w1))
        quality_notes = list(obs.quality.warnings) + list(obs.quality.limitations)

        for s, _cs, _ce, basis in eligible:
            joules = energy_per_span.get(s.span_id, 0.0)
            if joules <= 0:
                continue
            state = span_state[s.span_id]
            state.best_strength = max(state.best_strength, BASIS_STRENGTH[basis])
            state.windows_by_target[tkey].append((w0, w1))

            allocated_total += joules
            weight, weight_source = weights[s.span_id]
            records.append(
                AllocationRecord(
                    allocation_id=new_id("alc"),
                    run_id=run_id,
                    policy=policy_def.id,
                    policy_version=policy_def.version,
                    policy_parameters=dict(parameters),
                    observation_ids=[obs.observation_id],
                    trace_id=s.trace_id,
                    span_id=s.span_id,
                    service_name=s.service_name,
                    target_basis=basis,
                    allocated_joules=joules,
                    allocated_unit="J",
                    basis=policy_def.basis,
                    inputs={
                        "observation_source": obs.source,
                        "observation_evidence_class": (
                            obs.evidence_class.value if obs.evidence_class else None
                        ),
                        "observation_window_seconds": window_len,
                        "observation_energy_joules": energy,
                        "observation_power_watts": energy / window_len,
                        "span_start": s.start_time.isoformat(),
                        "span_end": s.end_time.isoformat(),
                        "span_active_seconds_in_window": active_seconds_per_span[s.span_id],
                        "slices_charged": slices_per_span[s.span_id],
                        "max_concurrent_eligible_spans": max_concurrency,
                        "span_weight": weight,
                        "span_weight_source": weight_source,
                        "share_fraction_of_observation": joules / energy,
                    },
                    quality=QualityAssessment(
                        grade=_GRADE_CAP[obs.quality.grade],
                        warnings=quality_notes,
                        limitations=list(policy_def.limitations),
                    ),
                    assumptions=list(policy_def.assumptions),
                    limitations=list(policy_def.limitations),
                    engine_version=ENGINE_VERSION,
                    computed_at=computed_at,
                )
            )

    if not usable:
        warnings.append("no energy or power observations matched the requested window")

    spans_allocated = len({r.span_id for r in records})
    matched_total = allocated_total + unattributed_total
    conservation = (allocated_total / matched_total) if matched_total > 0 else 0.0

    run = AllocationRun(
        run_id=run_id,
        policy=policy_def.id,
        policy_version=policy_def.version,
        policy_parameters=dict(parameters),
        window_start=window_start,
        window_end=window_end,
        created_at=computed_at,
        observations_considered=len(observations),
        observations_allocated=observations_allocated,
        observations_skipped=len(observations) - observations_allocated,
        spans_considered=len(spans),
        spans_allocated=spans_allocated,
        matched_observation_joules=matched_joules,
        allocated_joules_total=allocated_total,
        unattributed_joules_total=unattributed_total,
        conservation_ratio=conservation,
        unattributed=unattributed,
        warnings=warnings,
        engine_version=ENGINE_VERSION,
    )
    return records, run
