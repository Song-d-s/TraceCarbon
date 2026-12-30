from datetime import timedelta

import pytest

from tracecarbon.allocation import (
    CPU_TIME_POLICY_ID,
    CPU_TIME_WEIGHTED_BASIS,
    AllocationPolicyError,
    allocate,
    get_policy,
    policy_registry_info,
    register_policy,
)
from tracecarbon.schemas import (
    ALLOCATION_POLICY_ID,
    AllocationRecord,
    AllocationRun,
    CorrelationBasis,
    MeasurementMethod,
    MeasurementType,
    QualityGrade,
    ResourceIdentity,
)


def _by_span(records):
    out: dict[str, float] = {}
    for r in records:
        out[r.span_id] = out.get(r.span_id, 0.0) + r.allocated_joules
    return out


def test_equal_share_between_overlapping_spans_and_unattributed(make_observation, make_span, t0):
    obs = make_observation(value=120.0, unit="J", start=t0, end=t0 + timedelta(seconds=60))
    a = make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=30))
    b = make_span(span_id="b", start=t0 + timedelta(seconds=15), end=t0 + timedelta(seconds=45))
    records, run = allocate([obs], [a, b])
    shares = _by_span(records)
    # 2 J/s: A alone 0-15 (30 J), shared 15-30 (15 J each), B alone 30-45 (30 J), 45-60 none (30 J)
    assert shares["a"] == pytest.approx(45.0)
    assert shares["b"] == pytest.approx(45.0)
    assert run.unattributed_joules_total == pytest.approx(30.0)
    assert run.conservation_ratio == pytest.approx(0.75)
    assert run.allocated_joules_total == pytest.approx(90.0)
    assert run.matched_observation_joules == pytest.approx(120.0)
    assert run.spans_allocated == 2
    assert len(run.unattributed) == 1
    assert run.unattributed[0].joules == pytest.approx(30.0)
    rec = records[0]
    assert rec.evidence_class.value == "allocated"
    assert rec.policy == ALLOCATION_POLICY_ID
    assert rec.target_basis == CorrelationBasis.container_id
    assert rec.quality.grade.value == "medium"  # capped at medium from obs medium
    assert rec.assumptions and rec.limitations
    assert rec.inputs["max_concurrent_eligible_spans"] == 2
    assert rec.inputs["observation_energy_joules"] == pytest.approx(120.0)


def test_parent_and_child_never_double_count(make_observation, make_span, t0):
    obs = make_observation(value=100.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    root = make_span(
        span_id="root",
        start=t0,
        end=t0 + timedelta(seconds=10),
        parent_span_id=None,
    )
    child = make_span(
        span_id="child",
        start=t0 + timedelta(seconds=2),
        end=t0 + timedelta(seconds=4),
        parent_span_id="root",
    )
    records, run = allocate([obs], [root, child])
    shares = _by_span(records)
    assert shares["root"] == pytest.approx(90.0)
    assert shares["child"] == pytest.approx(10.0)
    assert shares["root"] + shares["child"] == pytest.approx(100.0)
    assert run.unattributed_joules_total == pytest.approx(0.0)
    assert run.conservation_ratio == pytest.approx(1.0)


def test_three_way_concurrency_splits_evenly(make_observation, make_span, t0):
    obs = make_observation(value=90.0, unit="J", start=t0, end=t0 + timedelta(seconds=30))
    spans = [
        make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=30)),
        make_span(span_id="b", start=t0, end=t0 + timedelta(seconds=15)),
        make_span(span_id="c", start=t0 + timedelta(seconds=10), end=t0 + timedelta(seconds=20)),
    ]
    records, run = allocate([obs], spans)
    shares = _by_span(records)
    # 3 J/s over 30 s. [0,10): a,b => 15 each; [10,15): a,b,c => 5 each; [15,20): a,c => 7.5 each;
    # [20,30): a => 30
    assert shares["a"] == pytest.approx(15 + 5 + 7.5 + 30)
    assert shares["b"] == pytest.approx(15 + 5)
    assert shares["c"] == pytest.approx(5 + 7.5)
    assert sum(shares.values()) == pytest.approx(90.0)
    assert run.unattributed_joules_total == pytest.approx(0.0)


def test_power_observation_is_integrated_over_window(make_observation, make_span, t0):
    obs = make_observation(
        value=50.0,
        unit="W",
        mtype=MeasurementType.power,
        start=t0,
        end=t0 + timedelta(seconds=20),
    )
    span = make_span(span_id="a", start=t0 + timedelta(seconds=10), end=t0 + timedelta(seconds=20))
    records, run = allocate([obs], [span])
    assert run.matched_observation_joules == pytest.approx(1000.0)
    assert _by_span(records)["a"] == pytest.approx(500.0)
    assert run.unattributed_joules_total == pytest.approx(500.0)
    rec = records[0]
    assert rec.inputs["observation_power_watts"] == pytest.approx(50.0)


def test_observation_with_no_active_spans_is_fully_unattributed(make_observation, make_span, t0):
    obs = make_observation(value=80.0, unit="J", start=t0, end=t0 + timedelta(seconds=20))
    span = make_span(span_id="late", start=t0 + timedelta(seconds=50), end=t0 + timedelta(seconds=55))
    records, run = allocate([obs], [span])
    assert records == []
    assert run.unattributed_joules_total == pytest.approx(80.0)
    assert run.conservation_ratio == pytest.approx(0.0)
    assert run.observations_allocated == 1
    assert any("unattributed" in w for w in run.warnings)


def test_different_container_is_never_allocated(make_observation, make_span, t0):
    obs = make_observation(value=80.0, unit="J", start=t0, end=t0 + timedelta(seconds=20))
    span = make_span(
        span_id="other",
        start=t0,
        end=t0 + timedelta(seconds=10),
        resource=ResourceIdentity(container_id="c2", host_name="h1", service_name="svc"),
    )
    records, run = allocate([obs], [span])
    assert records == []
    assert run.unattributed_joules_total == pytest.approx(80.0)


def test_container_observation_takes_precedence_over_host_observation(make_observation, make_span, t0):
    container_obs = make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    host_obs = make_observation(
        value=600.0,
        unit="J",
        source="host.source",
        start=t0,
        end=t0 + timedelta(seconds=10),
        target=ResourceIdentity(host_name="h1"),
    )
    container_span = make_span(span_id="in-container", start=t0, end=t0 + timedelta(seconds=10))
    host_span = make_span(
        span_id="host-only",
        start=t0,
        end=t0 + timedelta(seconds=10),
        resource=ResourceIdentity(host_name="h1", service_name="svc"),
    )
    records, run = allocate([host_obs, container_obs], [container_span, host_span])
    shares = _by_span(records)
    assert shares["in-container"] == pytest.approx(60.0)
    assert shares["host-only"] == pytest.approx(600.0)
    assert run.allocated_joules_total == pytest.approx(660.0)
    assert run.unattributed_joules_total == pytest.approx(0.0)
    assert any("already receive energy from a more specific" in w for w in run.warnings)


def test_overlapping_windows_for_same_target_are_not_double_allocated(make_observation, make_span, t0):
    first = make_observation(
        value=60.0, unit="J", source="a.source", start=t0, end=t0 + timedelta(seconds=30)
    )
    second = make_observation(
        value=60.0,
        unit="J",
        source="b.source",
        start=t0 + timedelta(seconds=10),
        end=t0 + timedelta(seconds=40),
    )
    span = make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=30))
    records, run = allocate([first, second], [span])
    assert run.observations_allocated == 1
    assert run.observations_skipped == 1
    assert run.matched_observation_joules == pytest.approx(60.0)
    assert _by_span(records)["a"] == pytest.approx(60.0)
    assert any("overlaps an already allocated window" in w for w in run.warnings)


def test_non_energy_observations_are_skipped_with_warning(make_observation, make_span, t0):
    carbon = make_observation(
        value=500.0,
        unit="gCO2e",
        mtype=MeasurementType.carbon_emissions,
        start=t0,
        end=t0 + timedelta(seconds=10),
    )
    energy = make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    span = make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=10))
    records, run = allocate([carbon, energy], [span])
    assert run.observations_allocated == 1
    assert run.observations_skipped == 1
    assert any("not an energy or power" in w for w in run.warnings)
    assert _by_span(records)["a"] == pytest.approx(60.0)


def test_zero_duration_spans_and_zero_energy_are_ignored(make_observation, make_span, t0):
    obs = make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    zero = make_span(span_id="zero", start=t0, end=t0)
    normal = make_span(span_id="n", start=t0 + timedelta(seconds=1), end=t0 + timedelta(seconds=5))
    records, run = allocate([obs], [zero, normal])
    assert _by_span(records) == {"n": pytest.approx(60.0 * 4 / 10)}
    assert any("zero-duration" in w for w in run.warnings)
    zero_obs = make_observation(value=0.0, unit="J")
    _, run2 = allocate([zero_obs], [normal])
    assert run2.allocated_joules_total == 0.0


def test_synthetic_evidence_keeps_quality_capped_and_is_not_upgraded(make_observation, make_span, t0):
    obs = make_observation(
        value=60.0,
        unit="J",
        method=MeasurementMethod.synthetic_fixture,
        direct=False,
        grade=QualityGrade.high,
    )
    span = make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=10))
    records, _ = allocate([obs], [span])
    rec = records[0]
    assert rec.evidence_class.value == "allocated"
    assert rec.inputs["observation_evidence_class"] == "synthetic"
    assert rec.quality.grade.value == "medium"  # capped even if source claims high


def test_allocation_is_deterministic(make_observation, make_span, t0):
    obs = make_observation(value=123.456, unit="J", start=t0, end=t0 + timedelta(seconds=60))
    spans = [
        make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=40)),
        make_span(span_id="b", start=t0 + timedelta(seconds=10), end=t0 + timedelta(seconds=55)),
    ]
    records1, _ = allocate([obs], spans)
    records2, _ = allocate([obs], spans)
    assert _by_span(records1) == _by_span(records2)


def test_unknown_policy_is_rejected(make_observation, make_span):
    with pytest.raises(AllocationPolicyError, match="cpu-time-weighted/v1"):
        allocate([], [make_span()], policy="magic-ai-v2")


# ---------------------------------------------------------------------------
# policy registry and cpu-time-weighted/v1
# ---------------------------------------------------------------------------


def test_policy_registry_lists_default_and_cpu_time_weighted():
    info = policy_registry_info()
    assert info["default"] == ALLOCATION_POLICY_ID
    assert [p["id"] for p in info["policies"]] == [ALLOCATION_POLICY_ID, CPU_TIME_POLICY_ID]
    equal, weighted = info["policies"]
    assert equal["default"] is True and equal["version"] == "1"
    assert equal["parameters"] == []
    assert weighted["default"] is False and weighted["version"] == "1"
    assert weighted["basis"] == CPU_TIME_WEIGHTED_BASIS
    params = {p["name"]: p for p in weighted["parameters"]}
    assert params["cpu_time_attribute"]["value"] == "tracecarbon.cpu_time_ms"
    assert params["weight_unit"]["value"] == "ms"
    assert params["fallback_weight_basis"]["value"] == "span_duration_ms"
    assert all(p["description"] for p in weighted["parameters"])
    assert any("proxy" in lim for lim in weighted["limitations"])
    with pytest.raises(AllocationPolicyError, match="already registered"):
        register_policy(get_policy(CPU_TIME_POLICY_ID))


def test_default_policy_records_empty_parameters_and_equal_weights(make_observation, make_span, t0):
    obs = make_observation(value=100.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    span = make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=10))
    records, run = allocate([obs], [span])
    assert run.policy == ALLOCATION_POLICY_ID and run.policy_parameters == {}
    rec = records[0]
    assert rec.policy == ALLOCATION_POLICY_ID and rec.policy_parameters == {}
    assert rec.inputs["span_weight"] == 1.0
    assert rec.inputs["span_weight_source"] == "equal"
    assert _by_span(records)["a"] == pytest.approx(100.0)


def test_cpu_time_weighted_uses_duration_proxy_when_attribute_missing(make_observation, make_span, t0):
    obs = make_observation(value=100.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    a = make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=10))
    b = make_span(span_id="b", start=t0 + timedelta(seconds=2), end=t0 + timedelta(seconds=6))
    records, run = allocate([obs], [a, b], policy=CPU_TIME_POLICY_ID)
    shares = _by_span(records)
    # 10 J/s. [0,2): a alone 20 J. [2,6): a,b active with weights 10000 ms vs 4000 ms over
    # 40 J -> a 200/7 J, b 80/7 J. [6,10): a alone 40 J.
    assert shares["a"] == pytest.approx(60.0 + 200.0 / 7.0)
    assert shares["b"] == pytest.approx(80.0 / 7.0)
    assert sum(shares.values()) == pytest.approx(100.0)
    assert run.policy == CPU_TIME_POLICY_ID
    assert run.conservation_ratio == pytest.approx(1.0)
    assert run.policy_parameters["weight_unit"] == "ms"
    by_span = {r.span_id: r for r in records}
    assert by_span["a"].inputs["span_weight"] == pytest.approx(10000.0)
    assert by_span["a"].inputs["span_weight_source"] == "duration_proxy"
    assert by_span["a"].basis == CPU_TIME_WEIGHTED_BASIS
    assert by_span["a"].policy_parameters == run.policy_parameters
    assert any("not a measurement" in lim for lim in by_span["a"].limitations)


def test_cpu_time_weighted_prefers_cpu_time_attribute_and_validates_it(make_observation, make_span, t0):
    obs = make_observation(value=100.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    a = make_span(
        span_id="a",
        start=t0,
        end=t0 + timedelta(seconds=10),
        attributes={"tracecarbon.cpu_time_ms": 200},
    )
    b = make_span(
        span_id="b",
        start=t0,
        end=t0 + timedelta(seconds=10),
        attributes={"tracecarbon.cpu_time_ms": 800},
    )
    records, _ = allocate([obs], [a, b], policy=CPU_TIME_POLICY_ID)
    shares = _by_span(records)
    assert shares["a"] == pytest.approx(20.0)
    assert shares["b"] == pytest.approx(80.0)
    assert {r.span_id: r.inputs["span_weight_source"] for r in records} == {
        "a": "cpu_time_attribute",
        "b": "cpu_time_attribute",
    }
    # A zero, negative, non-numeric, boolean or non-finite attribute falls back to duration.
    for bad in (0, -5, "500", True, float("nan"), float("inf"), None):
        spans = [
            make_span(
                span_id="x",
                start=t0,
                end=t0 + timedelta(seconds=4),
                attributes={"tracecarbon.cpu_time_ms": bad},
            ),
            make_span(span_id="y", start=t0, end=t0 + timedelta(seconds=8)),
        ]
        recs, run = allocate([obs], spans, policy=CPU_TIME_POLICY_ID)
        # [0,4): weights 4000 vs 8000 over 40 J -> x 40/3 J, y 80/3 J. [4,8): y alone 40 J.
        # [8,10): no active span -> 20 J unattributed.
        assert _by_span(recs)["x"] == pytest.approx(40.0 / 3.0)
        assert _by_span(recs)["y"] == pytest.approx(200.0 / 3.0)
        assert run.unattributed_joules_total == pytest.approx(20.0)
        assert {r.inputs["span_weight_source"] for r in recs} == {"duration_proxy"}


def test_cpu_time_weighted_equals_equal_share_for_equal_durations(make_observation, make_span, t0):
    obs = make_observation(value=100.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    spans = [
        make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=10)),
        make_span(span_id="b", start=t0 + timedelta(seconds=2), end=t0 + timedelta(seconds=12)),
    ]
    equal_records, _ = allocate([obs], spans)
    weighted_records, _ = allocate([obs], spans, policy=CPU_TIME_POLICY_ID)
    assert _by_span(weighted_records) == pytest.approx(_by_span(equal_records))
    assert _by_span(weighted_records) == pytest.approx({"a": 60.0, "b": 40.0})


def test_cpu_time_weighted_attribute_takes_precedence_over_duration(make_observation, make_span, t0):
    obs = make_observation(value=100.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    short_but_busy = make_span(
        span_id="short",
        start=t0,
        end=t0 + timedelta(seconds=1),
        attributes={"tracecarbon.cpu_time_ms": 800},
    )
    long_but_idle = make_span(
        span_id="long",
        start=t0,
        end=t0 + timedelta(seconds=10),
        attributes={"tracecarbon.cpu_time_ms": 200},
    )
    records, _ = allocate([obs], [short_but_busy, long_but_idle], policy=CPU_TIME_POLICY_ID)
    shares = _by_span(records)
    # [0,1): both active, 800:200 -> 8 J to short, 2 J to long. [1,10): long alone 90 J.
    assert shares["short"] == pytest.approx(8.0)
    assert shares["long"] == pytest.approx(92.0)
    assert sum(shares.values()) == pytest.approx(100.0)


@pytest.mark.parametrize("policy", [ALLOCATION_POLICY_ID, CPU_TIME_POLICY_ID])
def test_policy_conservation_and_determinism_across_overlapping_spans(
    make_observation, make_span, t0, policy
):
    obs = make_observation(value=333.0, unit="J", start=t0, end=t0 + timedelta(seconds=100))
    spans = [
        make_span(
            span_id=f"s{i}",
            start=t0 + timedelta(seconds=i * 7),
            end=t0 + timedelta(seconds=i * 7 + 25),
            attributes={"tracecarbon.cpu_time_ms": 10.0 * (i + 1)} if i % 2 == 0 else {},
        )
        for i in range(10)
    ]
    records1, run1 = allocate([obs], spans, policy=policy)
    records2, run2 = allocate([obs], spans, policy=policy)
    assert _by_span(records1) == _by_span(records2)
    assert run1.allocated_joules_total == pytest.approx(run2.allocated_joules_total)
    assert run1.unattributed_joules_total == pytest.approx(run2.unattributed_joules_total)
    total = sum(r.allocated_joules for r in records1)
    assert total <= 333.0
    assert total + run1.unattributed_joules_total == pytest.approx(333.0)
    assert run1.allocated_joules_total <= run1.matched_observation_joules
    assert all(r.policy == policy for r in records1)


def test_existing_allocation_payloads_without_policy_parameters_still_validate(
    make_observation, make_span, t0
):
    obs = make_observation(value=100.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    span = make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=10))
    records, run = allocate([obs], [span])
    old_record = records[0].model_dump(mode="json")
    old_record.pop("policy_parameters")
    restored_record = AllocationRecord.model_validate(old_record)
    assert restored_record.policy_parameters == {}
    assert restored_record.policy == ALLOCATION_POLICY_ID
    old_run = run.model_dump(mode="json")
    old_run.pop("policy_parameters")
    restored_run = AllocationRun.model_validate(old_run)
    assert restored_run.policy_parameters == {}
    assert restored_run.policy == ALLOCATION_POLICY_ID


def test_conservation_holds_across_random_windows(make_observation, make_span, t0):
    obs = make_observation(value=333.0, unit="J", start=t0, end=t0 + timedelta(seconds=100))
    spans = [
        make_span(
            span_id=f"s{i}", start=t0 + timedelta(seconds=i * 7), end=t0 + timedelta(seconds=i * 7 + 25)
        )
        for i in range(10)
    ]
    records, run = allocate([obs], spans)
    assert sum(r.allocated_joules for r in records) + run.unattributed_joules_total == pytest.approx(333.0)
    assert run.allocated_joules_total == pytest.approx(sum(r.allocated_joules for r in records))
    assert run.conservation_ratio == pytest.approx(1 - run.unattributed_joules_total / 333.0)


def test_window_filter_limits_observations(make_observation, make_span, t0):
    early = make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    late = make_observation(
        value=120.0, unit="J", start=t0 + timedelta(seconds=100), end=t0 + timedelta(seconds=110)
    )
    early_span = make_span(span_id="e", start=t0, end=t0 + timedelta(seconds=10))
    late_span = make_span(span_id="l", start=t0 + timedelta(seconds=100), end=t0 + timedelta(seconds=110))
    records, run = allocate(
        [early, late],
        [early_span, late_span],
        window_start=t0 + timedelta(seconds=50),
        window_end=t0 + timedelta(seconds=200),
    )
    assert _by_span(records) == {"l": pytest.approx(120.0)}
    assert run.matched_observation_joules == pytest.approx(120.0)


def test_basis_tiers_are_reported_per_span(make_observation, make_span, t0):
    pod_obs = make_observation(
        value=30.0,
        unit="J",
        start=t0,
        end=t0 + timedelta(seconds=10),
        target=ResourceIdentity(k8s_pod_name="p1", host_name="h1"),
    )
    host_obs = make_observation(
        value=70.0,
        unit="J",
        source="host.source",
        start=t0,
        end=t0 + timedelta(seconds=10),
        target=ResourceIdentity(host_name="h1"),
    )
    pod_span = make_span(
        span_id="pod",
        start=t0,
        end=t0 + timedelta(seconds=10),
        resource=ResourceIdentity(k8s_pod_name="p1", host_name="h1", service_name="svc"),
    )
    host_span = make_span(
        span_id="host",
        start=t0,
        end=t0 + timedelta(seconds=10),
        resource=ResourceIdentity(host_name="h1", service_name="svc"),
    )
    records, run = allocate([pod_obs, host_obs], [pod_span, host_span])
    bases = {r.span_id: r.target_basis for r in records}
    assert bases == {"pod": CorrelationBasis.pod_name, "host": CorrelationBasis.host_name}
    assert _by_span(records)["pod"] == pytest.approx(30.0)
    assert _by_span(records)["host"] == pytest.approx(70.0)
    assert run.conservation_ratio == pytest.approx(1.0)
