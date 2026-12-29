"""Deterministic trace-to-measurement correlation.

Rules
-----
1. Identity is compared on the strongest signal available, in this order:
   ``container_id`` > ``k8s.pod.name`` > ``host.id`` / ``host.name`` > ``service.name``.
2. A span and an observation must overlap in time. Windows are half-open ``[start, end)``;
   an observation ending exactly when a span starts does not overlap.
3. Service name alone is only used when the observation carries no stronger identity.
   A host-level observation (e.g. a machine-wide CodeCarbon run) may be matched to a
   container-scoped span through the shared host, but it is reported as a coarse match.
4. A container-scoped observation never matches a span that cannot be confirmed to be
   in that container.
5. If the strongest matching basis yields observations with conflicting target
   declarations (different target identity), or two overlapping observations from the
   same source and measurement type, the span is reported as ``ambiguous`` rather than
   silently picking one. Target conflicts are refused even when the observations do not
   overlap in time: a container whose observations disagree about their scope needs
   cleaning up before energy can be attributed to it.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from .schemas import (
    BASIS_STRENGTH,
    CorrelationBasis,
    CorrelationMatch,
    CorrelationStatus,
    EvidenceClass,
    MeasurementObservation,
    ResourceIdentity,
    SpanCorrelation,
    SpanRecord,
)

__all__ = [
    "correlate_span",
    "correlate_spans",
    "identity_basis",
    "windows_overlap",
]

_COARSE_HOST_NOTE = (
    "Host-level observation matched to a more narrowly scoped span through host identity; "
    "this is a coarse correlation."
)


def _obs_is_container_scoped(target: ResourceIdentity) -> bool:
    return bool(target.container_id or target.k8s_pod_name)


def _span_is_container_scoped(res: ResourceIdentity) -> bool:
    return bool(res.container_id or res.k8s_pod_name)


def identity_basis(span_res: ResourceIdentity, target: ResourceIdentity) -> tuple[CorrelationBasis, str]:
    """Return the strongest identity basis linking a span resource to an observation target.

    Returns ``(CorrelationBasis.none, reason)`` when identity does not match.
    """
    # --- level: container ---------------------------------------------------
    if target.container_id and span_res.container_id:
        if target.container_id != span_res.container_id:
            return CorrelationBasis.none, (
                f"container id conflict: observation targets {target.container_id!r}, "
                f"span runs in {span_res.container_id!r}"
            )
        return CorrelationBasis.container_id, "container.id matches"

    # --- level: pod ---------------------------------------------------------
    if target.k8s_pod_name and span_res.k8s_pod_name:
        if target.k8s_pod_name != span_res.k8s_pod_name:
            return CorrelationBasis.none, (
                f"pod name conflict: observation targets {target.k8s_pod_name!r}, "
                f"span runs in {span_res.k8s_pod_name!r}"
            )
        ns_ok = not (target.k8s_namespace and span_res.k8s_namespace) or (
            target.k8s_namespace == span_res.k8s_namespace
        )
        container_ok = not (target.k8s_container_name and span_res.k8s_container_name) or (
            target.k8s_container_name == span_res.k8s_container_name
        )
        if ns_ok and container_ok:
            return CorrelationBasis.pod_name, "k8s.pod.name matches"
        if not ns_ok:
            return CorrelationBasis.none, "pod namespace conflict"
        return CorrelationBasis.none, "pod container name conflict"

    # A container-scoped observation can only be attached through container/pod identity.
    if _obs_is_container_scoped(target) and not _span_is_container_scoped(span_res):
        return CorrelationBasis.none, (
            "observation is container/pod scoped but the span carries no container or pod identity"
        )

    # --- level: host --------------------------------------------------------
    if target.host_id and span_res.host_id:
        if target.host_id != span_res.host_id:
            return CorrelationBasis.none, "host.id conflict"
        return CorrelationBasis.host_id, "host.id matches"
    if target.host_name and span_res.host_name:
        if target.host_name != span_res.host_name:
            return CorrelationBasis.none, "host.name conflict"
        note = "host.name matches"
        if _span_is_container_scoped(span_res):
            note = f"{note}; {_COARSE_HOST_NOTE}"
        return CorrelationBasis.host_name, note

    # An observation that identifies a host cannot fall back to service name when the
    # host is unknown on the span or conflicts with it.
    if target.host_id or target.host_name:
        return CorrelationBasis.none, (
            "observation is host-scoped but span has no matching host identity; "
            "service name alone is not sufficient"
        )

    # --- level: service (weak, observation carries no stronger identity) ----
    if target.service_name and span_res.service_name and target.service_name == span_res.service_name:
        return CorrelationBasis.service_name, (
            "service.name matches and the observation carries no stronger identity signal"
        )

    return CorrelationBasis.none, "no shared identity signal"


def windows_overlap(
    span_start: datetime, span_end: datetime, obs_start: datetime, obs_end: datetime
) -> tuple[bool, float, float]:
    """Half-open overlap ``[start, end)``.

    Returns ``(overlaps, overlap_seconds, observation_fraction)``. A zero-duration span
    is treated as a point in time that overlaps only if ``obs_start <= t < obs_end``.
    """
    if span_end > span_start:
        overlap = (min(span_end, obs_end) - max(span_start, obs_start)).total_seconds()
        if overlap <= 0:
            return False, 0.0, 0.0
        obs_duration = (obs_end - obs_start).total_seconds()
        return True, overlap, overlap / obs_duration if obs_duration > 0 else 0.0
    # zero-duration span: point inside the half-open observation window
    if obs_start <= span_start < obs_end:
        return True, 0.0, 0.0
    return False, 0.0, 0.0


def _same_series_overlap(a: MeasurementObservation, b: MeasurementObservation) -> bool:
    if a.observation_id == b.observation_id:
        return False
    if a.source != b.source or a.measurement_type != b.measurement_type:
        return False
    return (min(a.period_end, b.period_end) - max(a.period_start, b.period_start)).total_seconds() > 0 or (
        a.period_start == b.period_start and a.period_end == b.period_end
    )


def correlate_span(span: SpanRecord, observations: list[MeasurementObservation]) -> SpanCorrelation:
    """Correlate one span against the observation store."""
    if not observations:
        return SpanCorrelation(
            trace_id=span.trace_id,
            span_id=span.span_id,
            service_name=span.service_name,
            status=CorrelationStatus.unmatched,
            reason="no measurement observations are stored",
        )

    identity_matches: list[tuple[MeasurementObservation, CorrelationBasis, str]] = []
    identity_reasons: list[str] = []
    for obs in observations:
        basis, note = identity_basis(span.resource, obs.target)
        if basis == CorrelationBasis.none:
            if obs.target.container_id == span.resource.container_id and span.resource.container_id:
                identity_reasons.append(note)
            continue
        identity_matches.append((obs, basis, note))

    if not identity_matches:
        return SpanCorrelation(
            trace_id=span.trace_id,
            span_id=span.span_id,
            service_name=span.service_name,
            status=CorrelationStatus.unmatched,
            reason=(
                "identity did not match any stored observation for this span "
                f"(container_id={span.resource.container_id!r}, host_name={span.resource.host_name!r}, "
                f"service_name={span.resource.service_name!r})"
            ),
            warnings=sorted(set(identity_reasons)),
        )

    strongest = max(BASIS_STRENGTH[b] for _, b, _ in identity_matches)
    top_group = [(o, b, n) for o, b, n in identity_matches if BASIS_STRENGTH[b] == strongest]
    basis = top_group[0][1]

    if len({o.target.model_dump_json() for o, _, _ in top_group}) > 1:
        return SpanCorrelation(
            trace_id=span.trace_id,
            span_id=span.span_id,
            service_name=span.service_name,
            status=CorrelationStatus.ambiguous,
            basis=basis,
            candidate_observation_ids=[o.observation_id for o, _, _ in top_group],
            reason=(
                f"{len(top_group)} observations match at basis {basis.value!r} with different targets; "
                "refusing to pick one silently"
            ),
        )

    timed: list[tuple[MeasurementObservation, CorrelationBasis, str, float, float]] = []
    identity_only = 0
    for obs, b, note in top_group:
        ok, overlap_s, fraction = windows_overlap(
            span.start_time, span.end_time, obs.period_start, obs.period_end
        )
        if not ok:
            identity_only += 1
            continue
        timed.append((obs, b, note, overlap_s, fraction))

    if not timed:
        return SpanCorrelation(
            trace_id=span.trace_id,
            span_id=span.span_id,
            service_name=span.service_name,
            status=CorrelationStatus.unmatched,
            basis=basis,
            candidate_observation_ids=[o.observation_id for o, _, _ in top_group],
            reason=(
                f"identity matched on {basis.value} ({identity_only} observation(s)) "
                "but no observation window overlaps this span"
            ),
        )

    # Ambiguity: overlapping observations from the same source & measurement type.
    overlapping_pairs: list[tuple[str, str]] = []
    for i in range(len(timed)):
        for j in range(i + 1, len(timed)):
            if _same_series_overlap(timed[i][0], timed[j][0]):
                overlapping_pairs.append((timed[i][0].observation_id, timed[j][0].observation_id))
    if overlapping_pairs:
        ids = sorted({x for pair in overlapping_pairs for x in pair})
        return SpanCorrelation(
            trace_id=span.trace_id,
            span_id=span.span_id,
            service_name=span.service_name,
            status=CorrelationStatus.ambiguous,
            basis=basis,
            candidate_observation_ids=ids,
            reason=(
                f"{len(ids)} overlapping observations from the same source/type match on "
                f"{basis.value}; an allocation would double count"
            ),
        )

    matches = [
        CorrelationMatch(
            observation_id=obs.observation_id,
            basis=b,
            overlap_seconds=round(overlap_s, 6),
            observation_fraction_in_span_window=round(fraction, 6),
            source=obs.source,
            measurement_type=obs.measurement_type,
            value=obs.value,
            unit=obs.unit,
            evidence_class=obs.evidence_class or EvidenceClass.estimated,
            note=note,
        )
        for obs, b, note, overlap_s, fraction in sorted(
            timed, key=lambda x: (x[0].period_start, x[0].observation_id)
        )
    ]
    warnings: list[str] = []
    if basis in (CorrelationBasis.host_id, CorrelationBasis.host_name):
        warnings.append(_COARSE_HOST_NOTE)
    if basis == CorrelationBasis.service_name:
        warnings.append(
            "Correlated on service name only (weakest basis): attribution cannot distinguish instances."
        )
    return SpanCorrelation(
        trace_id=span.trace_id,
        span_id=span.span_id,
        service_name=span.service_name,
        status=CorrelationStatus.correlated,
        basis=basis,
        matches=matches,
        candidate_observation_ids=[m.observation_id for m in matches],
        reason=f"correlated on {basis.value}",
        warnings=warnings,
    )


def correlate_spans(
    spans: list[SpanRecord], observations: list[MeasurementObservation]
) -> dict[str, SpanCorrelation]:
    """Correlate many spans, returning a mapping keyed by span id."""
    return {span.span_id: correlate_span(span, observations) for span in spans}


def coverage_by_service(
    spans: list[SpanRecord], correlations: dict[str, SpanCorrelation]
) -> dict[str, dict[str, int]]:
    """Small helper used by API/UI: counts of statuses per service."""
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for span in spans:
        status = correlations[span.span_id].status.value
        out[span.service_name][status] += 1
        out[span.service_name]["total"] += 1
    return {k: dict(v) for k, v in out.items()}
