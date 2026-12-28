import json

import pytest

from tracecarbon.adapters import (
    ADAPTER_REGISTRY,
    PARSERS,
    AdapterError,
    ImportOptions,
    adapter_info,
    codecarbon,
    generic_json,
    kepler,
    powerjoular,
    synthetic,
)
from tracecarbon.schemas import EvidenceClass, MeasurementType

CODECARBON_CSV = """timestamp,project_name,run_id,duration,emissions,emissions_rate,energy_consumed,cpu_energy,gpu_energy,ram_energy,country_name,region,cloud_provider,os,codecarbon_version,tracking_mode,cpu_model
2026-03-01T12:00:00+00:00,checkout,run-1,600,12.5,0.02,0.05,0.03,0.01,0.01,India,ap-south-1,,linux,3.3.3,machine,Test CPU
2026-03-01T12:10:00,checkout,run-2,300,6.0,0.02,,0.02,0.005,0.005,India,,,linux,3.3.3,process,Test CPU
"""

OPTS = ImportOptions(
    host_name="demo-host", container_id="ctr-1", service_name="storefront", source_file="emissions.csv"
)


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------


def test_registry_lists_available_and_planned_with_licenses():
    ids = {a["id"] for a in adapter_info()}
    assert {"codecarbon-csv", "powerjoular-csv", "kepler-prometheus", "generic-json"} <= ids
    planned = {a["id"] for a in adapter_info() if a["status"] == "planned"}
    assert "scaphandre-prometheus" in planned
    assert "green-metrics-tool-export" in planned
    assert set(PARSERS) == {"codecarbon-csv", "kepler-prometheus", "powerjoular-csv", "generic-json"}
    for item in adapter_info():
        assert item["license"]
        assert item["limitations"]
        assert item["source_version_checked"]
    # AGPL upstream tool must carry an explicit warning in the registry
    gmt = ADAPTER_REGISTRY["green-metrics-tool-export"]
    assert "AGPL" in gmt.license
    assert any("AGPL" in lim for lim in gmt.limitations)
    pj = ADAPTER_REGISTRY["powerjoular-csv"]
    assert "GPL-3.0" in pj.license
    assert "no PowerJoular code" in pj.license


def test_every_available_adapter_sample_command_imports_with_its_own_id():
    available = [a for a in adapter_info() if a["status"] == "available"]
    assert {a["id"] for a in available} == set(PARSERS)
    for item in available:
        command = item["sample_command"]
        assert command, item["id"]
        assert command.startswith(f"tracecarbon import {item['id']} "), (item["id"], command)


# ---------------------------------------------------------------------------
# CodeCarbon
# ---------------------------------------------------------------------------


def test_codecarbon_parses_rows_as_estimated_energy_windows():
    observations = codecarbon.parse_codecarbon(CODECARBON_CSV, OPTS)
    assert len(observations) == 2
    first = observations[0]
    assert first.source == "codecarbon"
    assert first.source_version == "3.3.3"
    assert first.measurement_type == MeasurementType.energy
    assert first.value == pytest.approx(0.05)
    assert first.unit == "kWh"
    assert first.normalized_value == pytest.approx(180_000.0)
    assert first.evidence_class == EvidenceClass.estimated
    assert first.direct_measurement is False
    assert first.method.value == "modeled_estimate"
    assert first.period_end.isoformat() == "2026-03-01T12:00:00+00:00"
    assert first.duration_seconds() == pytest.approx(600.0)
    assert first.target.container_id == "ctr-1"
    assert first.target.host_name == "demo-host"
    assert first.target.service_name == "storefront"
    assert first.hardware["tracking_mode"] == "machine"
    assert first.hardware["cpu_model"] == "Test CPU"
    assert first.raw_reference.source_file == "emissions.csv"
    assert first.raw_reference.row == 2
    assert first.raw_reference.extra["run_id"] == "run-1"
    assert any("not a direct measurement" in lim for lim in first.quality.limitations)
    # naive timestamps are treated as UTC
    second = observations[1]
    assert second.period_end.isoformat() == "2026-03-01T12:10:00+00:00"
    # energy_consumed absent -> fallback to cpu + gpu + ram
    assert second.value == pytest.approx(0.03)
    assert any("sum of cpu_energy" in note for note in second.quality.limitations)
    assert second.raw_reference.row == 3
    assert first.observation_id != second.observation_id


def test_codecarbon_requires_identity():
    with pytest.raises(AdapterError, match="identity"):
        codecarbon.parse_codecarbon(CODECARBON_CSV, ImportOptions())


def test_codecarbon_missing_columns_and_empty_file():
    with pytest.raises(AdapterError, match="empty"):
        codecarbon.parse_codecarbon("", OPTS)
    with pytest.raises(AdapterError, match="missing required column"):
        codecarbon.parse_codecarbon("project_name,duration\nx,1\n", OPTS)
    with pytest.raises(AdapterError, match="neither 'energy_consumed'"):
        codecarbon.parse_codecarbon("timestamp,duration\n2026-03-01T12:00:00Z,10\n", OPTS)
    with pytest.raises(AdapterError, match="no data rows"):
        codecarbon.parse_codecarbon("timestamp,duration,energy_consumed\n", OPTS)


def test_codecarbon_rejects_bad_values():
    bad_ts = "timestamp,duration,energy_consumed\nnot-a-date,10,0.1\n"
    with pytest.raises(AdapterError, match="row 2"):
        codecarbon.parse_codecarbon(bad_ts, OPTS)
    neg_duration = "timestamp,duration,energy_consumed\n2026-03-01T12:00:00Z,0,0.1\n"
    with pytest.raises(AdapterError, match="duration must be positive"):
        codecarbon.parse_codecarbon(neg_duration, OPTS)
    neg_energy = "timestamp,duration,energy_consumed\n2026-03-01T12:00:00Z,10,-1\n"
    with pytest.raises(AdapterError, match="must not be negative"):
        codecarbon.parse_codecarbon(neg_energy, OPTS)


def test_codecarbon_live_rows_have_distinct_ids_and_note_limitations():
    csv_text = (
        "timestamp,project_name,run_id,duration,energy_consumed,tracking_mode\n"
        "2026-03-01T12:00:10Z,p,run-live,10,0.001,machine\n"
        "2026-03-01T12:00:20Z,p,run-live,20,0.003,machine\n"
    )
    obs = codecarbon.parse_codecarbon(csv_text, ImportOptions(host_name="h1"))
    assert len(obs) == 2
    assert obs[0].observation_id != obs[1].observation_id
    assert any("running totals" in lim for lim in obs[0].quality.limitations)
    assert obs[0].raw_reference.extra["run_id"] == "run-live"


# ---------------------------------------------------------------------------
# PowerJoular
# ---------------------------------------------------------------------------


def test_powerjoular_system_file_creates_power_windows():
    text = (
        "Timestamp,CPU Usage,Total Power,CPU Power,GPU Power\n"
        "1710000000,12.5,45.2,30.1,5.0\n"
        "1710000001,20.0,48.0,33.0,5.0\n"
        "1710000002,18.0,46.0,31.0,5.0\n"
    )
    obs = powerjoular.parse_powerjoular(text, OPTS)
    assert len(obs) == 2  # final sample dropped
    first = obs[0]
    assert first.measurement_type == MeasurementType.power
    assert first.value == pytest.approx(45.2)
    assert first.unit == "W"
    assert first.normalized_value == pytest.approx(45.2)
    assert first.evidence_class == EvidenceClass.measured
    assert first.method.value == "measured_platform_telemetry"
    assert first.duration_seconds() == pytest.approx(1.0)
    assert first.period_start.timestamp() == pytest.approx(1710000000)
    assert first.period_end.timestamp() == pytest.approx(1710000001)
    assert first.hardware["column"] == "Total Power"
    assert first.raw_reference.extra["cpu_usage"] == pytest.approx(12.5)
    assert any("not a per-request measurement" in lim for lim in first.quality.limitations)
    assert obs[1].value == pytest.approx(48.0)
    assert obs[1].raw_reference.row == 3


def test_powerjoular_process_file_uses_cpu_power_and_iso_timestamps():
    text = (
        "Timestamp,CPU Usage,CPU Power\n"
        "2026-03-01T12:00:00Z,10,12.0\n"
        "2026-03-01T12:00:02Z,40,30.0\n"
        "2026-03-01T12:00:04Z,20,15.0\n"
    )
    obs = powerjoular.parse_powerjoular(text, OPTS)
    assert len(obs) == 2
    assert obs[0].value == pytest.approx(12.0)
    assert obs[0].duration_seconds() == pytest.approx(2.0)
    assert obs[0].hardware["source_file_kind"] == "process"
    assert obs[0].duration_seconds() * obs[0].normalized_value == pytest.approx(24.0)
    assert any("Process file" in lim for lim in obs[0].quality.limitations)


def test_powerjoular_flags_sampling_gaps():
    text = "Timestamp,CPU Usage,Total Power,CPU Power,GPU Power\n0,1,10,8,0\n1,1,10,8,0\n100,1,10,8,0\n101,1,10,8,0\n"
    obs = powerjoular.parse_powerjoular(text, OPTS)
    assert len(obs) == 3
    gap = obs[1]
    assert gap.duration_seconds() == pytest.approx(99.0)
    assert any("sampling gap" in w for w in gap.quality.warnings)
    assert not any("sampling gap" in w for w in obs[0].quality.warnings)


def test_powerjoular_errors():
    with pytest.raises(AdapterError, match="identity"):
        powerjoular.parse_powerjoular("Timestamp,Total Power\n0,10\n", ImportOptions())
    with pytest.raises(AdapterError, match="empty"):
        powerjoular.parse_powerjoular("", OPTS)
    with pytest.raises(AdapterError, match="Timestamp"):
        powerjoular.parse_powerjoular("Time,Total Power\n0,10\n", OPTS)
    with pytest.raises(AdapterError, match="Total Power"):
        powerjoular.parse_powerjoular("Timestamp,CPU Usage\n0,10\n", OPTS)
    with pytest.raises(AdapterError, match="at least two samples"):
        powerjoular.parse_powerjoular("Timestamp,Total Power\n0,10\n", OPTS)
    with pytest.raises(AdapterError, match="strictly increasing"):
        powerjoular.parse_powerjoular("Timestamp,Total Power\n0,10\n5,10\n5,11\n", OPTS)
    with pytest.raises(AdapterError, match="negative"):
        powerjoular.parse_powerjoular("Timestamp,Total Power\n0,10\n1,-1\n", OPTS)
    with pytest.raises(AdapterError, match="row 2"):
        powerjoular.parse_powerjoular("Timestamp,Total Power\n0,abc\n1,10\n", OPTS)


# ---------------------------------------------------------------------------
# Kepler
# ---------------------------------------------------------------------------

KEPLER = """# HELP kepler_container_cpu_joules_total Aggregated CPU joules at container level
# TYPE kepler_container_cpu_joules_total counter
kepler_container_cpu_joules_total{container_id="ctr-1",container_name="storefront",node_name="node-a",runtime="containerd",zone="package"} 1000 1767225600000
kepler_container_cpu_joules_total{container_id="ctr-1",container_name="storefront",node_name="node-a",runtime="containerd",zone="core"} 400 1767225600000
kepler_container_cpu_joules_total{container_id="ctr-1",container_name="storefront",node_name="node-a",runtime="containerd",zone="package"} 4600 1767225610000
kepler_container_cpu_joules_total{container_id="ctr-1",container_name="storefront",node_name="node-a",runtime="containerd",zone="core"} 600 1767225610000
kepler_container_cpu_joules_total{container_id="ctr-1",container_name="storefront",node_name="node-a",runtime="containerd",zone="package"} 2200 1767225620000
kepler_container_cpu_joules_total{container_id="ctr-1",container_name="storefront",node_name="node-a",runtime="containerd",zone="package"} 5200 1767225630000
kepler_container_cpu_joules_total{container_id="ctr-2",container_name="billing",node_name="node-a",runtime="containerd",zone="package"} NaN 1767225600000
kepler_node_cpu_joules_total{node_name="node-a",zone="package"} 999999 1767225600000
"""


def test_kepler_converts_cumulative_counter_to_window_deltas():
    obs = kepler.parse_kepler(KEPLER, ImportOptions())
    assert len(obs) == 2  # third delta is a counter reset, NaN skipped, other metrics ignored
    first = obs[0]
    assert first.source == "kepler"
    assert first.measurement_type == MeasurementType.energy
    assert first.value == pytest.approx(3600.0)
    assert first.unit == "J"
    assert first.evidence_class == EvidenceClass.measured
    assert first.method.value == "measured_hardware_counter"
    assert first.duration_seconds() == pytest.approx(10.0)
    assert first.target.container_id == "ctr-1"
    assert first.target.container_name == "storefront"
    assert first.target.host_name == "node-a"
    assert first.hardware["zone"] == "package"
    assert first.hardware["runtime"] == "containerd"
    assert first.raw_reference.extra["counter_start_joules"] == pytest.approx(1000.0)
    assert first.raw_reference.extra["counter_end_joules"] == pytest.approx(4600.0)
    assert obs[1].value == pytest.approx(3000.0)
    assert obs[1].period_start.timestamp() == pytest.approx(1767225620.0)
    assert any("counter reset" in w for w in obs[0].quality.warnings)
    assert all(o.hardware["zone"] == "package" for o in obs)
    assert any("RAPL zones overlap" in lim for lim in first.quality.limitations)


def test_kepler_explicit_options_override_labels_and_zone():
    opts = ImportOptions(
        container_id="ctr-demo-01",
        container_name="storefront-web",
        service_name="storefront",
        host_name="demo-host",
        metric="kepler_container_cpu_joules_total",
        zone="core",
    )
    obs = kepler.parse_kepler(KEPLER, opts)
    assert len(obs) == 1  # only the core-zone series delta 200 J
    first = obs[0]
    assert first.value == pytest.approx(200.0)
    assert first.target.container_id == "ctr-demo-01"
    assert first.target.container_name == "storefront-web"
    assert first.target.service_name == "storefront"
    assert first.target.host_name == "demo-host"
    assert first.hardware["zone"] == "core"


def test_kepler_errors():
    with pytest.raises(AdapterError, match="no samples of metric"):
        kepler.parse_kepler("# nothing\nother_metric 1 1000\n", ImportOptions())
    with pytest.raises(AdapterError, match="no timestamp"):
        kepler.parse_kepler(
            'kepler_container_cpu_joules_total{container_id="c",zone="package"} 10\n'
            'kepler_container_cpu_joules_total{container_id="c",zone="package"} 20\n',
            ImportOptions(),
        )
    with pytest.raises(AdapterError, match="zones present"):
        kepler.parse_kepler(KEPLER, ImportOptions(zone="dram"))
    with pytest.raises(AdapterError, match="no energy deltas"):
        kepler.parse_kepler(
            'kepler_container_cpu_joules_total{container_id="c",zone="package"} 10 1000\n',
            ImportOptions(),
        )


# ---------------------------------------------------------------------------
# generic JSON
# ---------------------------------------------------------------------------


def test_generic_json_keeps_declarations_and_derives_classes():
    payload = [
        {
            "source": "my-exporter",
            "measurement_type": "energy",
            "value": 1.5,
            "unit": "kJ",
            "period_start": "2026-03-01T12:00:00Z",
            "period_end": "2026-03-01T12:01:00Z",
            "target": {"container_id": "ctr-9"},
            "direct_measurement": True,
            "method": "measured_hardware_counter",
        },
        {
            "source": "my-exporter",
            "measurement_type": "power",
            "value": 12.0,
            "unit": "W",
            "period_start": "2026-03-01T12:00:00Z",
            "period_end": "2026-03-01T12:01:00Z",
            "target": {"container_id": "ctr-9"},
            "direct_measurement": False,
            "method": "modeled_estimate",
            "quality": {"grade": "low", "warnings": ["fallback model"], "limitations": ["no RAPL"]},
        },
        {
            "source": "demo",
            "measurement_type": "carbon_emissions",
            "value": 50,
            "unit": "gCO2e",
            "period_start": "2026-03-01T12:00:00Z",
            "period_end": "2026-03-01T12:01:00Z",
            "method": "synthetic_fixture",
        },
    ]
    obs = generic_json.parse_generic_json(json.dumps({"observations": payload}), OPTS)
    assert [o.evidence_class for o in obs] == [
        EvidenceClass.measured,
        EvidenceClass.estimated,
        EvidenceClass.synthetic,
    ]
    assert obs[0].normalized_value == pytest.approx(1500.0)
    assert obs[1].quality.grade.value == "low"
    assert obs[1].quality.warnings == ["fallback model"]
    assert obs[2].measurement_type == MeasurementType.carbon_emissions
    assert obs[0].raw_reference.row == 2
    assert obs[1].raw_reference.row == 3


def test_generic_json_validation_errors():
    base = {
        "measurement_type": "energy",
        "value": 1,
        "unit": "J",
        "period_start": "2026-03-01T12:00:00Z",
        "period_end": "2026-03-01T12:01:00Z",
        "method": "measured_hardware_counter",
        "target": {"host_name": "h1"},
    }
    with pytest.raises(AdapterError, match="invalid JSON"):
        generic_json.parse_generic_json("{nope", OPTS)
    with pytest.raises(AdapterError, match="non-empty JSON array"):
        generic_json.parse_generic_json("[]", OPTS)
    with pytest.raises(AdapterError, match="method must be one of"):
        generic_json.parse_generic_json(json.dumps([{**base, "method": "vibes"}]), OPTS)
    with pytest.raises(AdapterError, match="item 0"):
        generic_json.parse_generic_json(json.dumps([{**base, "unit": "furlong"}]), OPTS)
    with pytest.raises(AdapterError, match="invalid period_end"):
        generic_json.parse_generic_json(json.dumps([{**base, "period_end": "soon"}]), OPTS)


# ---------------------------------------------------------------------------
# synthetic fixture
# ---------------------------------------------------------------------------


def test_synthetic_generator_is_deterministic_and_clearly_labelled(t0):
    first = synthetic.generate_demo_observations(t0, windows=4, window_minutes=5, seed=7)
    second = synthetic.generate_demo_observations(t0, windows=4, window_minutes=5, seed=7)
    other = synthetic.generate_demo_observations(t0, windows=4, window_minutes=5, seed=8)
    assert [o.observation_id for o in first] == [o.observation_id for o in second]
    assert [o.value for o in first] == [o.value for o in second]
    assert [o.value for o in first] != [o.value for o in other]
    assert len(first) == 4
    for o in first:
        assert o.source == "synthetic.fixture"
        assert o.evidence_class == EvidenceClass.synthetic
        assert o.method.value == "synthetic_fixture"
        assert o.duration_seconds() == pytest.approx(300.0)
        assert any("SYNTHETIC FIXTURE" in w for w in o.quality.warnings)
        assert o.hardware["synthetic"] is True
        assert o.target.container_id == "ctr-storefront-01"
        assert 30 * 300 < o.value < 45 * 300
