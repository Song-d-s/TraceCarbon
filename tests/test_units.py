import math

import pytest

from tracecarbon.units import (
    UNIT_DIMENSIONS,
    UnitError,
    carbon_to_grams,
    convert,
    from_base,
    intensity_to_g_per_kwh,
    joules_to_kwh,
    kwh_to_joules,
    to_base,
)


def test_energy_conversions():
    assert convert(1, "kWh", "J") == pytest.approx(3_600_000)
    assert convert(3_600_000, "J", "kWh") == pytest.approx(1)
    assert convert(1, "Wh", "J") == pytest.approx(3600)
    assert convert(1, "kJ", "J") == pytest.approx(1000)
    assert convert(1, "MWh", "kWh") == pytest.approx(1000)
    assert joules_to_kwh(3_600_000) == pytest.approx(1)
    assert kwh_to_joules(0.5) == pytest.approx(1_800_000)


def test_power_conversions():
    assert convert(1000, "mW", "W") == pytest.approx(1)
    assert convert(2.5, "kW", "W") == pytest.approx(2500)
    assert convert(1_000_000, "W", "MW") == pytest.approx(1)


def test_carbon_conversions():
    assert carbon_to_grams(1, "kgCO2e") == pytest.approx(1000)
    assert carbon_to_grams(500, "mgCO2e") == pytest.approx(0.5)
    assert carbon_to_grams(0.001, "tCO2e") == pytest.approx(1000)
    assert convert(2, "kgCO2e", "gCO2e") == pytest.approx(2000)


def test_intensity_conversions():
    assert intensity_to_g_per_kwh(1, "gCO2e/kWh") == pytest.approx(1)
    assert intensity_to_g_per_kwh(1, "kgCO2e/kWh") == pytest.approx(1000)
    assert intensity_to_g_per_kwh(500, "gCO2e/Wh") == pytest.approx(500_000)
    # kg per MWh is numerically equal to g per kWh
    assert intensity_to_g_per_kwh(1, "kgCO2e/MWh") == pytest.approx(1)
    assert convert(1, "mgCO2e/kWh", "gCO2e/kWh") == pytest.approx(0.001)


def test_dimension_mismatch_is_rejected():
    with pytest.raises(UnitError):
        convert(1, "kWh", "W")
    with pytest.raises(UnitError):
        convert(1, "gCO2e", "kWh")
    with pytest.raises(UnitError):
        convert(1, "J", "grams")


def test_unknown_units_are_rejected():
    with pytest.raises(UnitError):
        convert(1, "furlong", "J")
    with pytest.raises(UnitError):
        to_base(1, "nonexistent")


def test_to_and_from_base_roundtrip():
    value, base = to_base(2500, "kJ")
    assert base == "J"
    assert value == pytest.approx(2_500_000)
    assert from_base(value, base, "kJ") == pytest.approx(2500)
    with pytest.raises(UnitError):
        from_base(1, "J", "gCO2e")
    with pytest.raises(UnitError):
        from_base(1, "not-a-base", "kJ")


def test_conversions_are_finite_for_extremes():
    assert math.isfinite(convert(1e-9, "J", "kWh"))


def test_every_unit_has_a_dimension_and_known_base():
    base_units = {"J": "energy", "W": "power", "gCO2e": "carbon", "gCO2e/kWh": "carbon_intensity"}
    for unit, (dimension, base) in UNIT_DIMENSIONS.items():
        assert base_units[base] == dimension, unit
