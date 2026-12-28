"""Allocation policy ``concurrent-equal-share/v1``.

What it does
------------
Takes each accepted energy (or constant-power) observation for a target resource and
distributes the observation's energy over its time window:

* the energy is treated as uniform in time inside the observation window;
* the window is cut into slices at every span start/end (half-open ``[start, end)``);
* in each slice, the active spans that belong to the observation's target share the
  slice's energy equally;
* slices with no active span are recorded as **unattributed** energy and are never
  pushed onto other spans.

What it deliberately does not do
--------------------------------
* It does not claim a span's energy was measured.
* It does not treat CPU time or duration as energy.
* It does not sum overlapping spans: overlap shares, so parent/child or concurrent
  requests can never be charged more than the measured window total.
* It does not allocate the same window twice: overlapping observations for the same
  target are skipped with a warning, and container-scoped observations take precedence
  over host/service-scoped ones for the spans they cover.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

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

_GRADE_CAP: dict[QualityGrade, QualityGrade] = {
    QualityGrade.high: QualityGrade.medium,
    QualityGrade.medium: QualityGrade.medium,
    QualityGrade.low: QualityGrade.low,
    QualityGrade.unknown: QualityGrade.unknown,
}


class AllocationPolicyError(ValueError):
    """Unknown or unsupported allocation policy."""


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


def allocate(
    observations: list[MeasurementObservation],
    spans: list[SpanRecord],
    *,
    policy: str = POLICY_ID,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
) -> tuple[list[AllocationRecord], AllocationRun]:
    """Run the allocation policy and return ``(records, run)``."""
    if policy != POLICY_ID:
        raise AllocationPolicyError(f"unknown allocation policy {policy!r}; supported: {POLICY_ID}")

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
            active = [s.span_id for s, cs, ce, _basis in eligible if cs <= a and ce >= b]
            slice_energy = energy * (b - a) / window_len
            if not active:
                obs_unattributed += slice_energy
                continue
            max_concurrency = max(max_concurrency, len(active))
            share = slice_energy / len(active)
            for sid in active:
                energy_per_span[sid] += share
                slices_per_span[sid] += 1
                active_seconds_per_span[sid] += b - a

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
            records.append(
                AllocationRecord(
                    allocation_id=new_id("alc"),
                    run_id=run_id,
                    policy=POLICY_ID,
                    policy_version=POLICY_VERSION,
                    observation_ids=[obs.observation_id],
                    trace_id=s.trace_id,
                    span_id=s.span_id,
                    service_name=s.service_name,
                    target_basis=basis,
                    allocated_joules=joules,
                    allocated_unit="J",
                    basis=ALLOCATION_BASIS,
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
                        "share_fraction_of_observation": joules / energy,
                    },
                    quality=QualityAssessment(
                        grade=_GRADE_CAP[obs.quality.grade],
                        warnings=quality_notes,
                        limitations=list(LIMITATIONS),
                    ),
                    assumptions=list(ASSUMPTIONS),
                    limitations=list(LIMITATIONS),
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
        policy=POLICY_ID,
        policy_version=POLICY_VERSION,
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
