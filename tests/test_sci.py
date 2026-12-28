import pytest
from pydantic import ValidationError

from tracecarbon.schemas import (
    SCI_DISCLAIMER,
    SCI_ISO_REFERENCE,
    SCI_SPEC_VERSION,
    SCICalculationRequest,
    SCIInputValue,
)
from tracecarbon.sci import calculate_sci, report_to_markdown


def _req(**overrides):
    base = dict(
        boundary="test boundary: service and supporting infrastructure",
        functional_unit="API request",
        r_value=100.0,
        period_start="2026-03-01T00:00:00Z",
        period_end="2026-03-02T00:00:00Z",
        energy=SCIInputValue(value=10.0, unit="kWh", source="fixture", evidence_class="measured"),
        carbon_intensity=SCIInputValue(
            value=200.0, unit="gCO2e/kWh", source="fixture", evidence_class="measured"
        ),
        embodied=SCIInputValue(value=1000.0, unit="gCO2e", source="fixture", evidence_class="measured"),
    )
    base.update(overrides)
    return SCICalculationRequest(**base)


def test_complete_sci_calculation_formula():
    report = calculate_sci(_req())
    # O = 10 kWh * 200 g/kWh = 2000 g ; C = 2000 + 1000 = 3000 g ; SCI = 3000 / 100 = 30
    assert report.status == "complete"
    assert report.operational_emissions_g == pytest.approx(2000.0)
    assert report.embodied_emissions_g == pytest.approx(1000.0)
    assert report.total_emissions_g == pytest.approx(3000.0)
    assert report.result is not None
    assert report.result.sci_value == pytest.approx(30.0)
    assert report.result.unit == "gCO2e per API request"
    assert report.missing_inputs == []
    assert report.specification_version == SCI_SPEC_VERSION
    assert report.iso_reference == SCI_ISO_REFERENCE
    assert report.disclaimer == SCI_DISCLAIMER
    steps = [s.step for s in report.steps]
    assert steps == [
        "normalize_energy",
        "normalize_carbon_intensity",
        "normalize_embodied",
        "operational_emissions",
        "total_emissions",
        "sci",
    ]


def test_units_are_normalised_before_calculation():
    report = calculate_sci(
        _req(
            energy=SCIInputValue(value=36_000_000.0, unit="J", source="fixture", evidence_class="measured"),
            carbon_intensity=SCIInputValue(
                value=0.2, unit="kgCO2e/kWh", source="fixture", evidence_class="measured"
            ),
            embodied=SCIInputValue(value=1.0, unit="kgCO2e", source="fixture", evidence_class="measured"),
            r_value=200.0,
        )
    )
    assert report.normalized["energy_kwh"] == pytest.approx(10.0)
    assert report.normalized["carbon_intensity_g_per_kwh"] == pytest.approx(200.0)
    assert report.normalized["embodied_g"] == pytest.approx(1000.0)
    assert report.result is not None and report.result.sci_value == pytest.approx(15.0)


def test_missing_embodied_yields_incomplete_report_without_a_value():
    report = calculate_sci(_req(embodied=None))
    assert report.status == "incomplete"
    assert report.result is None
    assert report.total_emissions_g is None
    assert report.operational_emissions_g == pytest.approx(2000.0)
    assert any("embodied" in m for m in report.missing_inputs)
    assert report.missing_inputs == ["embodied emissions (M)"]


def test_missing_energy_and_intensity_are_all_listed():
    report = calculate_sci(_req(energy=None, carbon_intensity=None))
    assert report.status == "incomplete"
    assert report.result is None
    assert set(report.missing_inputs) == {"energy (E)", "carbon intensity (I)"}


def test_r_must_be_positive():
    with pytest.raises(ValidationError):
        _req(r_value=0)
    with pytest.raises(ValidationError):
        _req(r_value=-5)


def test_negative_values_are_rejected():
    with pytest.raises(ValidationError):
        SCIInputValue(value=-1, unit="kWh", source="x", evidence_class="measured")


def test_wrong_dimension_for_each_input_is_rejected():
    with pytest.raises(ValidationError):
        _req(energy=SCIInputValue(value=1, unit="W", source="x", evidence_class="measured"))
    with pytest.raises(ValidationError):
        _req(carbon_intensity=SCIInputValue(value=1, unit="kWh", source="x", evidence_class="measured"))
    with pytest.raises(ValidationError):
        _req(embodied=SCIInputValue(value=1, unit="gCO2e/kWh", source="x", evidence_class="measured"))


def test_period_must_be_positive():
    with pytest.raises(ValidationError):
        _req(period_start="2026-03-02T00:00:00Z", period_end="2026-03-01T00:00:00Z")


def test_empty_boundary_or_functional_unit_is_rejected():
    with pytest.raises(ValidationError):
        _req(boundary="")
    with pytest.raises(ValidationError):
        _req(functional_unit="")


def test_warnings_are_emitted_for_non_measured_inputs():
    report = calculate_sci(
        _req(
            energy=SCIInputValue(value=10, unit="kWh", source="fixture", evidence_class="allocated"),
            carbon_intensity=SCIInputValue(
                value=200, unit="gCO2e/kWh", source="fixture", evidence_class="estimated"
            ),
            embodied=SCIInputValue(value=1000, unit="gCO2e", source="fixture", evidence_class="synthetic"),
        )
    )
    assert report.status == "complete"
    joined = " | ".join(report.warnings)
    assert "allocated share" in joined
    assert "modelled or estimated" in joined
    assert "synthetic fixture" in joined
    assert "does not upgrade" in " ".join(report.limitations)


def test_zero_embodied_and_zero_intensity_emit_warnings():
    report = calculate_sci(
        _req(
            energy=SCIInputValue(value=0, unit="kWh", source="fixture", evidence_class="measured"),
            carbon_intensity=SCIInputValue(
                value=0, unit="gCO2e/kWh", source="fixture", evidence_class="measured"
            ),
            embodied=SCIInputValue(value=0, unit="gCO2e", source="fixture", evidence_class="measured"),
        )
    )
    assert report.status == "complete"
    joined = " ".join(report.warnings)
    assert "explicitly set to 0" in joined
    assert "Energy (E) is 0 kWh" in joined
    assert "Carbon intensity (I) is 0" in joined
    assert report.result is not None and report.result.sci_value == 0.0


def test_report_hash_is_deterministic_and_content_sensitive():
    r1 = calculate_sci(_req())
    r2 = calculate_sci(_req())
    assert len(r1.report_sha256) == 64
    assert r1.report_sha256 == r2.report_sha256
    r3 = calculate_sci(_req(r_value=200.0))
    assert r3.report_sha256 != r1.report_sha256
    assert r1.report_id != r2.report_id  # ids are unique per report


def test_embodied_only_values_do_not_produce_partial_sci():
    report = calculate_sci(
        _req(
            energy=None,
            carbon_intensity=None,
            embodied=SCIInputValue(value=5, unit="gCO2e", source="x", evidence_class="estimated"),
        )
    )
    assert report.status == "incomplete"
    assert report.embodied_emissions_g == pytest.approx(5.0)
    assert report.operational_emissions_g is None
    assert report.total_emissions_g is None
    assert report.result is None


def test_markdown_export_contains_evidence_and_disclaimer():
    report = calculate_sci(_req())
    md = report_to_markdown(report)
    assert "Software Carbon Intensity (SCI) Specification v1.1.0" in md
    assert "ISO/IEC 21031:2024" in md
    assert "| energy (E)" not in md  # table uses display labels
    assert "| Energy (E) | 10 kWh | 10 kWh | measured | fixture |" in md
    assert "SCI = (O + M) / R" in md
    assert "gCO2e per API request" in md
    assert SCI_DISCLAIMER in md
    incomplete_md = report_to_markdown(calculate_sci(_req(embodied=None)))
    assert "Incomplete — no SCI value was produced." in incomplete_md
    assert "embodied emissions (M)" in incomplete_md
