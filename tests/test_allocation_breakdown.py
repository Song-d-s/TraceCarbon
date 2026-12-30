from datetime import timedelta

import pytest

from tracecarbon.allocation import (
    CPU_TIME_POLICY_ID,
    AllocationPolicyError,
    allocation_policies,
)
from tracecarbon.schemas import ALLOCATION_POLICY_ID, MeasurementType, ResourceIdentity
from tracecarbon.service import allocation_by_service, run_allocation

SERVICE_API = ResourceIdentity(container_id="c1", container_name="app", host_name="h1", service_name="api")
SERVICE_WORKER = ResourceIdentity(
    container_id="c1", container_name="app", host_name="h1", service_name="worker"
)


def _seed_two_windows(db, make_observation, make_span, t0):
    """Two consecutive observations for container c1 shared by two services.

    Window 1 (100 J): api + worker both active the whole window -> 50 J each.
    Window 2 (60 J): api active for 5 of 10 s -> 30 J api, 30 J unattributed.
    """
    obs1 = make_observation(value=100.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    obs2 = make_observation(
        value=60.0,
        unit="J",
        start=t0 + timedelta(seconds=20),
        end=t0 + timedelta(seconds=30),
        target=ResourceIdentity(container_id="c1", container_name="app", host_name="h1", service_name="api"),
    )
    spans = [
        make_span(
            span_id="a1",
            trace_id="t1",
            service="api",
            resource=SERVICE_API,
            start=t0,
            end=t0 + timedelta(seconds=10),
        ),
        make_span(
            span_id="w1",
            trace_id="t2",
            service="worker",
            resource=SERVICE_WORKER,
            start=t0,
            end=t0 + timedelta(seconds=10),
        ),
        make_span(
            span_id="a2",
            trace_id="t3",
            service="api",
            resource=SERVICE_API,
            start=t0 + timedelta(seconds=20),
            end=t0 + timedelta(seconds=25),
        ),
    ]
    db.insert_spans(spans)
    db.insert_observations([obs1, obs2])
    return obs1, obs2


def test_service_breakdown_sums_current_shares_per_service_and_window(db, make_observation, make_span, t0):
    obs1, obs2 = _seed_two_windows(db, make_observation, make_span, t0)
    run, _records = run_allocation(db)

    out = allocation_by_service(db)

    assert out["evidence_class"] == "allocated"
    assert out["mixed_policies"] is False
    assert out["scope"] == {"start": None, "end": None, "service_name": None, "policy": None}
    assert [p["policy"] for p in out["policies"]] == [ALLOCATION_POLICY_ID]
    assert out["policies"][0]["registered"] is True
    assert out["policies"][0]["policy_parameters"] == {}
    assert out["unallocated_observations"] == []

    totals = out["totals_by_policy"]
    assert len(totals) == 1
    total = totals[0]
    assert total["policy"] == ALLOCATION_POLICY_ID
    assert total["allocated_joules"] == pytest.approx(130.0)
    assert total["unattributed_joules"] == pytest.approx(30.0)
    assert total["matched_observation_joules"] == pytest.approx(160.0)
    assert total["conservation_ratio"] == pytest.approx(130.0 / 160.0)
    assert total["services"] == 2
    assert total["spans"] == 3
    assert total["windows"] == 2
    assert total["incomplete_windows"] == 1
    assert "allocated_joules_total" not in out  # no policy-blind grand total

    by_service = {s["service_name"]: s for s in out["services"]}
    assert set(by_service) == {"api", "worker"}
    api = by_service["api"]
    assert api["allocated_joules"] == pytest.approx(80.0)
    assert api["spans"] == 2 and api["traces"] == 2 and api["allocations"] == 2
    assert api["incomplete_windows"] == 1
    assert api["policy"] == ALLOCATION_POLICY_ID
    assert api["evidence_class"] == "allocated"
    assert api["assumptions"] and api["limitations"]
    assert [w["observation_id"] for w in api["windows"]] == [
        obs1.observation_id,
        obs2.observation_id,
    ]
    w1, w2 = api["windows"]
    assert w1["allocated_joules"] == pytest.approx(50.0)
    assert w1["observation_energy_joules"] == pytest.approx(100.0)
    assert w1["observation_allocated_joules_total"] == pytest.approx(100.0)
    assert w1["unattributed_joules"] == 0.0
    assert w1["conservation_ratio"] == pytest.approx(1.0)
    assert w1["fully_attributed"] is True
    assert w1["share_fraction_of_observation"] == pytest.approx(0.5)
    assert w1["run_ids"] == [run.run_id]
    assert w1["observation_evidence_class"] == "measured"  # raw observation class stays distinct
    assert w1["quality_grades"] == ["medium"]
    assert w1["target_bases"] == ["container_id"]
    assert w2["allocated_joules"] == pytest.approx(30.0)
    assert w2["observation_energy_joules"] == pytest.approx(60.0)
    assert w2["observation_allocated_joules_total"] == pytest.approx(30.0)
    assert w2["unattributed_joules"] == pytest.approx(30.0)
    assert w2["conservation_ratio"] == pytest.approx(0.5)
    assert w2["fully_attributed"] is False
    assert w2["share_fraction_of_observation"] == pytest.approx(0.5)

    worker = by_service["worker"]
    assert worker["allocated_joules"] == pytest.approx(50.0)
    assert worker["incomplete_windows"] == 0
    assert [w["observation_id"] for w in worker["windows"]] == [obs1.observation_id]

    # Unattributed energy stays at the observation level, not inside a service total.
    assert len(out["unattributed"]) == 1
    unattr = out["unattributed"][0]
    assert unattr["observation_id"] == obs2.observation_id
    assert unattr["service_name"] == "api"  # the observation target's service label
    assert unattr["unattributed_joules"] == pytest.approx(30.0)
    assert unattr["observation_energy_joules"] == pytest.approx(60.0)
    assert unattr["observation_allocated_joules_total"] == pytest.approx(30.0)
    assert unattr["policy"] == ALLOCATION_POLICY_ID
    assert unattr["run_id"] == run.run_id
    assert unattr["policy_version"] == "1"


def test_mixed_policies_after_partial_rerun_are_never_summed_together(db, make_observation, make_span, t0):
    obs1, obs2 = _seed_two_windows(db, make_observation, make_span, t0)
    equal_run, _ = run_allocation(db)
    # Rerun only window 2 (t0+20..t0+30) with the weighted policy.
    weighted_run, _ = run_allocation(
        db,
        window_start=t0 + timedelta(seconds=20),
        window_end=t0 + timedelta(seconds=30),
        policy=CPU_TIME_POLICY_ID,
    )

    out = allocation_by_service(db)

    assert out["mixed_policies"] is True
    assert [p["policy"] for p in out["policies"]] == [ALLOCATION_POLICY_ID, CPU_TIME_POLICY_ID]
    weighted_prov = out["policies"][1]
    assert weighted_prov["policy_parameters"]["weight_unit"] == "ms"
    assert weighted_prov["policy_parameters"]["cpu_time_attribute"] == "tracecarbon.cpu_time_ms"

    # One row per (service, policy): api appears twice, each with only its own window.
    api_rows = [s for s in out["services"] if s["service_name"] == "api"]
    assert sorted(s["policy"] for s in api_rows) == sorted([ALLOCATION_POLICY_ID, CPU_TIME_POLICY_ID])
    by_policy = {s["policy"]: s for s in api_rows}
    assert by_policy[ALLOCATION_POLICY_ID]["allocated_joules"] == pytest.approx(50.0)
    assert [w["observation_id"] for w in by_policy[ALLOCATION_POLICY_ID]["windows"]] == [obs1.observation_id]
    assert by_policy[ALLOCATION_POLICY_ID]["windows"][0]["run_ids"] == [equal_run.run_id]
    assert by_policy[CPU_TIME_POLICY_ID]["allocated_joules"] == pytest.approx(30.0)
    assert [w["observation_id"] for w in by_policy[CPU_TIME_POLICY_ID]["windows"]] == [obs2.observation_id]
    assert by_policy[CPU_TIME_POLICY_ID]["windows"][0]["run_ids"] == [weighted_run.run_id]
    worker_rows = [s for s in out["services"] if s["service_name"] == "worker"]
    assert len(worker_rows) == 1 and worker_rows[0]["policy"] == ALLOCATION_POLICY_ID

    # Totals are separate per policy; the policies' joules are not added to each other.
    totals = {t["policy"]: t for t in out["totals_by_policy"]}
    assert set(totals) == {ALLOCATION_POLICY_ID, CPU_TIME_POLICY_ID}
    assert totals[ALLOCATION_POLICY_ID]["allocated_joules"] == pytest.approx(100.0)
    assert totals[ALLOCATION_POLICY_ID]["unattributed_joules"] == 0.0
    assert totals[CPU_TIME_POLICY_ID]["allocated_joules"] == pytest.approx(30.0)
    assert totals[CPU_TIME_POLICY_ID]["unattributed_joules"] == pytest.approx(30.0)
    assert sum(t["allocated_joules"] for t in totals.values()) == pytest.approx(130.0)
    assert sum(t["unattributed_joules"] for t in totals.values()) == pytest.approx(30.0)

    unattr = out["unattributed"]
    assert len(unattr) == 1
    assert unattr[0]["policy"] == CPU_TIME_POLICY_ID
    assert unattr[0]["run_id"] == weighted_run.run_id
    assert unattr[0]["unattributed_joules"] == pytest.approx(30.0)

    # Filtering to one policy never mixes in the other policy's shares or unattributed rows.
    only_weighted = allocation_by_service(db, policy=CPU_TIME_POLICY_ID)
    assert only_weighted["mixed_policies"] is False
    assert [s["policy"] for s in only_weighted["services"]] == [CPU_TIME_POLICY_ID]
    assert [w["observation_id"] for s in only_weighted["services"] for w in s["windows"]] == [
        obs2.observation_id
    ]
    assert [t["policy"] for t in only_weighted["totals_by_policy"]] == [CPU_TIME_POLICY_ID]
    assert only_weighted["totals_by_policy"][0]["allocated_joules"] == pytest.approx(30.0)
    assert len(only_weighted["unattributed"]) == 1

    # A full rerun with the weighted policy replaces every current share and unattributed slice.
    full_run, _ = run_allocation(db, policy=CPU_TIME_POLICY_ID)
    final = allocation_by_service(db)
    assert final["mixed_policies"] is False
    assert [p["policy"] for p in final["policies"]] == [CPU_TIME_POLICY_ID]
    assert {s["policy"] for s in final["services"]} == {CPU_TIME_POLICY_ID}
    assert [t["policy"] for t in final["totals_by_policy"]] == [CPU_TIME_POLICY_ID]
    total = final["totals_by_policy"][0]
    assert total["allocated_joules"] == pytest.approx(130.0)
    assert total["unattributed_joules"] == pytest.approx(30.0)
    assert {u["policy"] for u in final["unattributed"]} == {CPU_TIME_POLICY_ID}
    assert all(w["run_ids"] == [full_run.run_id] for s in final["services"] for w in s["windows"])
    assert allocation_by_service(db, policy=ALLOCATION_POLICY_ID)["services"] == []


def test_overlapping_windows_and_unallocated_observations_stay_explicit(db, make_observation, make_span, t0):
    accepted = make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    overlapping = make_observation(
        value=40.0, unit="J", start=t0 + timedelta(seconds=5), end=t0 + timedelta(seconds=15)
    )
    later = make_observation(
        value=70.0, unit="J", start=t0 + timedelta(seconds=100), end=t0 + timedelta(seconds=110)
    )
    zero = make_observation(
        value=0.0, unit="J", start=t0 + timedelta(seconds=200), end=t0 + timedelta(seconds=210)
    )
    carbon = make_observation(
        value=500.0,
        unit="gCO2e",
        mtype=MeasurementType.carbon_emissions,
        start=t0 + timedelta(seconds=300),
        end=t0 + timedelta(seconds=310),
    )
    span = make_span(
        span_id="s",
        trace_id="t",
        service="api",
        resource=SERVICE_API,
        start=t0,
        end=t0 + timedelta(seconds=15),
    )
    db.insert_spans([span])
    db.insert_observations([accepted, overlapping, later, zero, carbon])

    run, _ = run_allocation(
        db,
        window_start=t0,
        window_end=t0 + timedelta(seconds=20),
    )
    assert run.observations_allocated == 1
    assert any("overlaps an already allocated window" in w for w in run.warnings)

    out = allocation_by_service(db)
    # Only the accepted observation's energy is allocated; the skipped overlapping one is
    # not double counted, and nothing from the never-allocated window is folded in.
    total = out["totals_by_policy"][0]
    assert total["allocated_joules"] == pytest.approx(60.0)
    assert total["matched_observation_joules"] == pytest.approx(60.0)
    assert total["windows"] == 1
    assert out["services"][0]["windows"][0]["observation_id"] == accepted.observation_id
    assert out["unattributed"] == []

    unallocated = out["unallocated_observations"]
    assert [u["observation_id"] for u in unallocated] == [
        overlapping.observation_id,
        later.observation_id,
    ]
    assert unallocated[0]["observation_energy_joules"] == pytest.approx(40.0)
    assert unallocated[0]["window_start"] == (t0 + timedelta(seconds=5)).isoformat()
    assert "skipped" in unallocated[0]["reason"]
    assert unallocated[1]["observation_energy_joules"] == pytest.approx(70.0)
    # Zero-energy and carbon-emission observations are not allocatable and not listed.
    assert zero.observation_id not in {u["observation_id"] for u in unallocated}
    assert carbon.observation_id not in {u["observation_id"] for u in unallocated}


def test_window_service_and_policy_filters(db, make_observation, make_span, t0):
    obs1, obs2 = _seed_two_windows(db, make_observation, make_span, t0)
    run_allocation(db)

    # Window filter selects overlapping observation windows and keeps their full bounds.
    windowed = allocation_by_service(db, start=t0 + timedelta(seconds=15), end=t0 + timedelta(seconds=40))
    assert [s["service_name"] for s in windowed["services"]] == ["api"]
    assert windowed["services"][0]["windows"][0]["observation_id"] == obs2.observation_id
    assert windowed["services"][0]["windows"][0]["window_start"] == (t0 + timedelta(seconds=20)).isoformat()
    assert windowed["services"][0]["windows"][0]["window_end"] == (t0 + timedelta(seconds=30)).isoformat()
    assert windowed["services"][0]["allocated_joules"] == pytest.approx(30.0)
    total = windowed["totals_by_policy"][0]
    assert total["allocated_joules"] == pytest.approx(30.0)
    assert total["unattributed_joules"] == pytest.approx(30.0)
    assert total["conservation_ratio"] == pytest.approx(0.5)

    # Service filter keeps only that service's shares, but window totals still show the
    # whole observation (50 J api + 50 J worker in window 1).
    only_worker = allocation_by_service(db, service="worker")
    assert [s["service_name"] for s in only_worker["services"]] == ["worker"]
    assert only_worker["services"][0]["allocated_joules"] == pytest.approx(50.0)
    w = only_worker["services"][0]["windows"][0]
    assert w["observation_id"] == obs1.observation_id
    assert w["observation_allocated_joules_total"] == pytest.approx(100.0)
    assert w["share_fraction_of_observation"] == pytest.approx(0.5)
    # The unattributed slice's target service label is "api", not "worker".
    assert only_worker["unattributed"] == []
    only_api = allocation_by_service(db, service="api")
    assert [s["service_name"] for s in only_api["services"]] == ["api"]
    assert [u["observation_id"] for u in only_api["unattributed"]] == [obs2.observation_id]

    # Combined filters.
    both = allocation_by_service(
        db,
        start=t0 + timedelta(seconds=15),
        end=t0 + timedelta(seconds=40),
        service="api",
        policy=ALLOCATION_POLICY_ID,
    )
    assert both["mixed_policies"] is False
    assert both["totals_by_policy"][0]["allocated_joules"] == pytest.approx(30.0)
    assert both["scope"] == {
        "start": (t0 + timedelta(seconds=15)).isoformat(),
        "end": (t0 + timedelta(seconds=40)).isoformat(),
        "service_name": "api",
        "policy": ALLOCATION_POLICY_ID,
    }

    # Empty window.
    empty = allocation_by_service(db, start=t0 + timedelta(hours=2), end=t0 + timedelta(hours=3))
    assert empty["services"] == []
    assert empty["unattributed"] == []
    assert empty["unallocated_observations"] == []
    assert empty["totals_by_policy"] == []
    assert empty["policies"] == []
    assert empty["mixed_policies"] is False

    with pytest.raises(ValueError, match="end must be later than start"):
        allocation_by_service(db, start=t0 + timedelta(seconds=10), end=t0 + timedelta(seconds=10))
    with pytest.raises(AllocationPolicyError, match="unknown allocation policy"):
        allocation_by_service(db, policy="magic-ai-v2")


def test_breakdown_before_any_allocation_lists_allocatable_observations(db, make_observation, make_span, t0):
    obs = make_observation(value=60.0, unit="J", start=t0, end=t0 + timedelta(seconds=10))
    span = make_span(span_id="a", start=t0, end=t0 + timedelta(seconds=10))
    db.insert_spans([span])
    db.insert_observations([obs])

    out = allocation_by_service(db)
    assert out["services"] == []
    assert out["unattributed"] == []
    assert out["totals_by_policy"] == []
    assert out["mixed_policies"] is False
    assert [u["observation_id"] for u in out["unallocated_observations"]] == [obs.observation_id]
    assert out["unallocated_observations"][0]["observation_energy_joules"] == pytest.approx(60.0)

    # Unallocated observations carry no policy and remain visible under a policy filter.
    filtered = allocation_by_service(db, policy=CPU_TIME_POLICY_ID)
    assert filtered["services"] == []
    assert [u["observation_id"] for u in filtered["unallocated_observations"]] == [obs.observation_id]
    # They can still be narrowed by service.
    assert allocation_by_service(db, service="api")["unallocated_observations"] == []
    # Unallocated observations use the observation target label as their service grouping key.
    assert len(allocation_by_service(db, service="container/app")["unallocated_observations"]) == 1


def test_breakdown_lists_only_registered_policy_ids_for_filtering():
    assert {p.id for p in allocation_policies()} >= {ALLOCATION_POLICY_ID, CPU_TIME_POLICY_ID}
