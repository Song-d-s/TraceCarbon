from datetime import timedelta

import pytest

from tracecarbon.correlation import correlate_span, identity_basis, windows_overlap
from tracecarbon.schemas import (
    CorrelationBasis,
    CorrelationStatus,
    ResourceIdentity,
)


def test_identity_basis_prefers_container(make_target, make_observation):
    span_res = ResourceIdentity(container_id="c1", host_name="h1", k8s_pod_name="p1", service_name="svc")
    basis, _ = identity_basis(span_res, make_target())
    assert basis == CorrelationBasis.container_id


def test_identity_basis_container_conflict_is_rejected(make_target):
    span_res = ResourceIdentity(container_id="c2", host_name="h1", k8s_pod_name="p1")
    basis, reason = identity_basis(span_res, make_target(container_id="c1"))
    assert basis == CorrelationBasis.none
    assert "container" in reason


def test_identity_basis_pod_then_host_then_service(make_observation):
    pod_target = ResourceIdentity(k8s_pod_name="p1", host_name="h1", service_name="svc")
    span_pod = ResourceIdentity(k8s_pod_name="p1", host_name="h1")
    assert identity_basis(span_pod, pod_target)[0] == CorrelationBasis.pod_name
    # conflicting pod names must not silently downgrade to host
    span_other_pod = ResourceIdentity(k8s_pod_name="p2", host_name="h1")
    basis, reason = identity_basis(span_other_pod, pod_target)
    assert basis == CorrelationBasis.none
    assert "pod" in reason
    host_target = ResourceIdentity(host_name="h1", service_name="svc")
    assert identity_basis(ResourceIdentity(host_name="h1"), host_target)[0] == CorrelationBasis.host_name
    assert identity_basis(ResourceIdentity(host_name="h2"), host_target)[0] == CorrelationBasis.none
    service_target = ResourceIdentity(service_name="svc")
    assert (
        identity_basis(ResourceIdentity(service_name="svc"), service_target)[0]
        == CorrelationBasis.service_name
    )
    assert identity_basis(ResourceIdentity(service_name="other"), service_target)[0] == CorrelationBasis.none


def test_container_scoped_observation_never_matches_containerless_span(make_target):
    span_res = ResourceIdentity(host_name="h1", service_name="svc")
    basis, reason = identity_basis(span_res, make_target())
    assert basis == CorrelationBasis.none
    assert "container" in reason


def test_host_scoped_observation_does_not_fall_back_to_service():
    span_res = ResourceIdentity(host_name="h2", service_name="svc")
    basis, _ = identity_basis(span_res, ResourceIdentity(host_name="h1", service_name="svc"))
    assert basis == CorrelationBasis.none


def test_host_level_observation_matching_container_span_is_coarse(make_target):
    span_res = ResourceIdentity(container_id="c1", host_name="h1", service_name="svc")
    basis, note = identity_basis(span_res, make_target(container_id=None))
    assert basis == CorrelationBasis.host_name
    assert "coarse" in note


def test_half_open_window_overlap(t0):
    ok, overlap, _ = windows_overlap(
        t0, t0 + timedelta(seconds=10), t0 + timedelta(seconds=10), t0 + timedelta(seconds=20)
    )
    assert not ok and overlap == 0.0
    ok, overlap, fraction = windows_overlap(
        t0 + timedelta(seconds=5), t0 + timedelta(seconds=15), t0, t0 + timedelta(seconds=20)
    )
    assert ok and overlap == pytest.approx(10) and fraction == pytest.approx(0.5)
    # zero-duration span is a point inside the half-open window
    ok, _, _ = windows_overlap(t0, t0, t0, t0 + timedelta(seconds=20))
    assert ok
    ok, _, _ = windows_overlap(
        t0 + timedelta(seconds=20), t0 + timedelta(seconds=20), t0, t0 + timedelta(seconds=20)
    )
    assert not ok


def test_correlate_span_happy_path_and_unmatched(make_span, make_observation, t0):
    obs = make_observation(start=t0, end=t0 + timedelta(seconds=60))
    span = make_span(start=t0 + timedelta(seconds=10), end=t0 + timedelta(seconds=12))
    result = correlate_span(span, [obs])
    assert result.status == CorrelationStatus.correlated
    assert result.basis == CorrelationBasis.container_id
    assert len(result.matches) == 1
    assert result.matches[0].overlap_seconds == pytest.approx(2.0)
    assert result.matches[0].evidence_class.value == "measured"

    outside = make_span(span_id="s2", start=t0 + timedelta(seconds=70), end=t0 + timedelta(seconds=72))
    result = correlate_span(outside, [obs])
    assert result.status == CorrelationStatus.unmatched
    assert "overlap" in result.reason

    other = make_span(
        span_id="s3",
        start=t0 + timedelta(seconds=10),
        end=t0 + timedelta(seconds=12),
        resource=ResourceIdentity(container_id="c-other", host_name="h1", service_name="svc"),
    )
    assert correlate_span(other, [obs]).status == CorrelationStatus.unmatched


def test_correlate_span_ambiguous_when_overlapping_same_source_observations(make_span, make_observation, t0):
    a = make_observation(start=t0, end=t0 + timedelta(seconds=60))
    b = make_observation(start=t0 + timedelta(seconds=30), end=t0 + timedelta(seconds=90))
    span = make_span(start=t0 + timedelta(seconds=35), end=t0 + timedelta(seconds=40))
    result = correlate_span(span, [a, b])
    assert result.status == CorrelationStatus.ambiguous
    assert set(result.candidate_observation_ids) == {a.observation_id, b.observation_id}
    assert "double count" in result.reason


def test_correlate_span_ambiguous_when_top_basis_targets_conflict(make_span, make_observation, t0):
    # Two observations agree on the strongest basis (container id) but declare different
    # targets (here a different service name), even though their windows do not overlap.
    a = make_observation(
        start=t0,
        end=t0 + timedelta(seconds=60),
        target=ResourceIdentity(container_id="c1", host_name="h1", service_name="svc"),
    )
    b = make_observation(
        start=t0 + timedelta(hours=2),
        end=t0 + timedelta(hours=2, seconds=60),
        target=ResourceIdentity(container_id="c1", host_name="h1", service_name="other"),
    )
    span = make_span(start=t0 + timedelta(seconds=10), end=t0 + timedelta(seconds=12))
    result = correlate_span(span, [a, b])
    assert result.status == CorrelationStatus.ambiguous
    assert result.basis == CorrelationBasis.container_id
    assert set(result.candidate_observation_ids) == {a.observation_id, b.observation_id}
    assert "different targets" in result.reason
    assert "refusing to pick one silently" in result.reason


def test_correlate_span_allows_non_overlapping_consecutive_observations(make_span, make_observation, t0):
    a = make_observation(start=t0, end=t0 + timedelta(seconds=60))
    b = make_observation(start=t0 + timedelta(seconds=60), end=t0 + timedelta(seconds=120))
    span = make_span(start=t0 + timedelta(seconds=59), end=t0 + timedelta(seconds=62))
    result = correlate_span(span, [a, b])
    assert result.status == CorrelationStatus.correlated
    assert len(result.matches) == 2


def test_correlate_span_does_not_use_ambiguous_weak_basis_when_stronger_matches(
    make_span, make_observation, t0
):
    strong = make_observation(start=t0, end=t0 + timedelta(seconds=60))
    weak = make_observation(
        start=t0, end=t0 + timedelta(seconds=60), target=ResourceIdentity(service_name="svc")
    )
    span = make_span(start=t0 + timedelta(seconds=5), end=t0 + timedelta(seconds=8))
    result = correlate_span(span, [strong, weak])
    assert result.status == CorrelationStatus.correlated
    assert [m.basis for m in result.matches] == [CorrelationBasis.container_id]


def test_correlate_span_service_only_is_weak_and_warned(make_span, make_observation, t0):
    obs = make_observation(
        target=ResourceIdentity(service_name="svc"), start=t0, end=t0 + timedelta(seconds=60)
    )
    span = make_span(start=t0 + timedelta(seconds=1), end=t0 + timedelta(seconds=2))
    result = correlate_span(span, [obs])
    assert result.status == CorrelationStatus.correlated
    assert result.basis == CorrelationBasis.service_name
    assert any("weakest" in w for w in result.warnings)


def test_correlate_span_no_observations(make_span):
    result = correlate_span(make_span(), [])
    assert result.status == CorrelationStatus.unmatched
    assert "no measurement observations" in result.reason
