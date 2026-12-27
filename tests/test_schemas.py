from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from tracecarbon.schemas import (
    EvidenceClass,
    MeasurementMethod,
    MeasurementType,
    ResourceIdentity,
    make_observation_id,
    normalize_container_id,
)
from tracecarbon.storage import Database


def test_container_id_prefixes_are_normalised():
    assert normalize_container_id("docker://abc123") == "abc123"
    assert normalize_container_id("containerd://abc123") == "abc123"
    assert normalize_container_id("cri-o://abc123") == "abc123"
    assert normalize_container_id("  abc123  ") == "abc123"
    assert normalize_container_id("docker://") is None
    assert normalize_container_id("") is None
    assert normalize_container_id(None) is None
    ident = ResourceIdentity(container_id="docker://abc123")
    assert ident.container_id == "abc123"


def test_evidence_class_is_derived_from_method_and_directness(make_observation):
    measured = make_observation(method=MeasurementMethod.measured_hardware_counter, direct=True)
    assert measured.evidence_class == EvidenceClass.measured
    platform = make_observation(method=MeasurementMethod.measured_platform_telemetry, direct=True)
    assert platform.evidence_class == EvidenceClass.measured
    modelled = make_observation(method=MeasurementMethod.modeled_estimate, direct=False)
    assert modelled.evidence_class == EvidenceClass.estimated
    indirect_counter = make_observation(method=MeasurementMethod.measured_hardware_counter, direct=False)
    assert indirect_counter.evidence_class == EvidenceClass.estimated
    synthetic = make_observation(method=MeasurementMethod.synthetic_fixture, direct=True)
    assert synthetic.evidence_class == EvidenceClass.synthetic


def test_contradictory_evidence_class_is_rejected(make_observation):
    with pytest.raises(ValidationError):
        make_observation(
            method=MeasurementMethod.modeled_estimate,
            direct=False,
            evidence_class=EvidenceClass.measured,
        )
    with pytest.raises(ValidationError):
        make_observation(
            method=MeasurementMethod.synthetic_fixture,
            direct=False,
            evidence_class=EvidenceClass.measured,
        )


def test_observation_normalises_units(make_observation):
    obs = make_observation(value=0.5, unit="kWh", mtype=MeasurementType.energy)
    assert obs.normalized_unit == "J"
    assert obs.normalized_value == pytest.approx(1_800_000)
    obs = make_observation(value=1, unit="kgCO2e", mtype=MeasurementType.carbon_emissions)
    assert obs.normalized_unit == "gCO2e"
    assert obs.normalized_value == pytest.approx(1000)
    obs = make_observation(value=2, unit="kW", mtype=MeasurementType.power)
    assert obs.normalized_unit == "W"
    assert obs.normalized_value == pytest.approx(2000)


def test_observation_type_unit_mismatch_is_rejected(make_observation):
    with pytest.raises(ValidationError):
        make_observation(value=1, unit="W", mtype=MeasurementType.energy)
    with pytest.raises(ValidationError):
        make_observation(value=1, unit="J", mtype=MeasurementType.carbon_intensity)
    with pytest.raises(ValidationError):
        make_observation(value=1, unit="bogus", mtype=MeasurementType.energy)


def test_observation_period_must_be_positive(make_observation, t0):
    with pytest.raises(ValidationError):
        make_observation(start=t0, end=t0)
    with pytest.raises(ValidationError):
        make_observation(start=t0, end=t0 - timedelta(seconds=1))


def test_observation_id_is_deterministic_and_content_sensitive(make_observation, t0):
    a = make_observation()
    b = make_observation()
    assert a.observation_id.startswith("obs_")
    assert a.observation_id == b.observation_id
    assert make_observation_id(a) == a.observation_id
    c = make_observation(value=121)
    assert c.observation_id != a.observation_id
    d = make_observation(start=t0 + timedelta(seconds=1))
    assert d.observation_id != a.observation_id


def test_span_rejects_end_before_start(make_span, t0):
    with pytest.raises(ValidationError):
        make_span(start=t0, end=t0 - timedelta(milliseconds=1))


def test_span_times_are_normalised_to_utc(make_span):
    naive = datetime(2026, 3, 1, 12, 0, 0)
    span = make_span(start=naive, end=naive + timedelta(seconds=1))
    assert span.start_time.tzinfo == UTC


def test_naive_observation_times_are_treated_as_utc(make_observation):
    naive = datetime(2026, 3, 1, 12, 0, 0)
    obs = make_observation(start=naive, end=naive + timedelta(seconds=30))
    assert obs.period_start.tzinfo == UTC
    assert obs.duration_seconds() == 30


def test_storage_roundtrip_preserves_evidence_class(db: Database, make_observation):
    obs = make_observation(method=MeasurementMethod.modeled_estimate, direct=False)
    inserted, duplicates = db.insert_observations([obs])
    assert (inserted, duplicates) == (1, 0)
    loaded = db.get_observation(obs.observation_id)
    assert loaded is not None
    assert loaded.evidence_class == EvidenceClass.estimated
    assert loaded.normalized_value == pytest.approx(obs.normalized_value)
    # idempotent re-import
    again, dup = db.insert_observations([obs])
    assert (again, dup) == (0, 1)
