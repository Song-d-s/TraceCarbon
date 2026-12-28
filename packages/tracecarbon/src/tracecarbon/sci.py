"""Software Carbon Intensity (SCI) calculation engine.

Implements the arithmetic of the SCI specification v1.1.0 (Green Software Foundation;
ISO/IEC 21031:2024):

    O = E x I
    C = O + M
    SCI = C / R

The engine is independent from storage, API and UI. It validates the declared boundary,
functional unit and inputs; it never invents a missing value. An incomplete input set
yields ``status="incomplete"`` with the missing inputs listed and no result.

The engine does not certify compliance and does not verify the provenance of the
inputs beyond the evidence class and source string supplied with each one.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from . import ENGINE_VERSION
from .schemas import (
    SCI_DISCLAIMER,
    SCI_ISO_REFERENCE,
    SCI_SPEC_CITATION,
    SCI_SPEC_VERSION,
    SCICalculationRequest,
    SCIReport,
    SCIResult,
    SCIStep,
    new_id,
    utcnow,
)
from .units import convert

__all__ = [
    "SCI_LIMITATIONS",
    "calculate_sci",
    "report_to_markdown",
]

SCI_LIMITATIONS: list[str] = [
    "TraceCarbon performs the SCI arithmetic only; it does not verify that E, I, M or R were "
    "quantified according to ISO/IEC 21031:2024.",
    "The result is a rate per declared functional unit, not a total footprint, and is not a "
    "compliance certificate or ISO verification.",
    "Scores are only comparable when boundary, functional unit, methodology and period are identical.",
    "Each input keeps its own evidence class (measured, estimated, allocated or synthetic); an SCI "
    "result is a derived calculation and does not upgrade the quality of its inputs.",
]

_INPUT_LABELS = {
    "energy": "energy (E)",
    "carbon_intensity": "carbon intensity (I)",
    "embodied": "embodied emissions (M)",
}


def _normalized_inputs(request: SCICalculationRequest) -> tuple[dict[str, float | None], list[str]]:
    missing: list[str] = []
    energy_kwh: float | None = None
    intensity: float | None = None
    embodied_g: float | None = None

    if request.energy is None:
        missing.append(_INPUT_LABELS["energy"])
    else:
        energy_kwh = convert(request.energy.value, request.energy.unit, "kWh")
    if request.carbon_intensity is None:
        missing.append(_INPUT_LABELS["carbon_intensity"])
    else:
        intensity = convert(request.carbon_intensity.value, request.carbon_intensity.unit, "gCO2e/kWh")
    if request.embodied is None:
        missing.append(_INPUT_LABELS["embodied"])
    else:
        embodied_g = convert(request.embodied.value, request.embodied.unit, "gCO2e")

    normalized: dict[str, float | None] = {
        "energy_kwh": energy_kwh,
        "carbon_intensity_g_per_kwh": intensity,
        "embodied_g": embodied_g,
    }
    return normalized, missing


def _canonical_hash(payload: dict[str, Any]) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def calculate_sci(request: SCICalculationRequest) -> SCIReport:
    """Calculate an SCI report from validated, explicit inputs."""
    normalized, missing = _normalized_inputs(request)
    energy_kwh = normalized["energy_kwh"]
    intensity = normalized["carbon_intensity_g_per_kwh"]
    embodied_g = normalized["embodied_g"]

    warnings: list[str] = []
    for field_name, label in _INPUT_LABELS.items():
        value = getattr(request, field_name)
        if value is None:
            continue
        if value.evidence_class.value == "synthetic":
            warnings.append(
                f"{label} comes from synthetic fixture data; this result demonstrates the calculation only."
            )
        elif value.evidence_class.value == "estimated":
            warnings.append(f"{label} is a modelled or estimated input, not a direct measurement.")
        elif value.evidence_class.value == "allocated":
            warnings.append(f"{label} is an allocated share of a larger measured total.")
        if value.evidence_class.value != "measured":
            warnings.append(
                f"{label} evidence class is {value.evidence_class.value!r}; the SCI result inherits that limitation."
            )

    if embodied_g is not None and embodied_g == 0:
        warnings.append(
            "Embodied emissions (M) were explicitly set to 0 gCO2e. The SCI specification expects an "
            "estimate of embodied emissions for hardware in the boundary; record a justification in assumptions."
        )
    if energy_kwh is not None and energy_kwh == 0:
        warnings.append("Energy (E) is 0 kWh; any result will reflect embodied emissions only.")
    if intensity is not None and intensity == 0:
        warnings.append(
            "Carbon intensity (I) is 0 gCO2e/kWh; operational emissions will be zero by construction."
        )

    # De-duplicate identical warnings while preserving order.
    warnings = list(dict.fromkeys(warnings))

    steps: list[SCIStep] = []
    if energy_kwh is not None:
        steps.append(
            SCIStep(
                step="normalize_energy",
                description="Convert the reported energy to kWh.",
                formula="E [kWh]",
                value=energy_kwh,
                unit="kWh",
            )
        )
    if intensity is not None:
        steps.append(
            SCIStep(
                step="normalize_carbon_intensity",
                description="Convert the reported grid carbon intensity to gCO2e/kWh.",
                formula="I [gCO2e/kWh]",
                value=intensity,
                unit="gCO2e/kWh",
            )
        )
    if embodied_g is not None:
        steps.append(
            SCIStep(
                step="normalize_embodied",
                description="Convert embodied emissions to gCO2e.",
                formula="M [gCO2e]",
                value=embodied_g,
                unit="gCO2e",
            )
        )

    operational_g: float | None = None
    if energy_kwh is not None and intensity is not None:
        operational_g = energy_kwh * intensity
        steps.append(
            SCIStep(
                step="operational_emissions",
                description="Operational emissions from energy consumed and grid carbon intensity.",
                formula="O = E × I",
                value=operational_g,
                unit="gCO2e",
            )
        )

    total_g: float | None = None
    if operational_g is not None and embodied_g is not None:
        total_g = operational_g + embodied_g
        steps.append(
            SCIStep(
                step="total_emissions",
                description="Total emissions attributable to the software boundary for the period.",
                formula="C = O + M",
                value=total_g,
                unit="gCO2e",
            )
        )

    result: SCIResult | None = None
    status: str = "incomplete"
    if not missing and total_g is not None:
        sci_value = total_g / request.r_value
        result = SCIResult(sci_value=sci_value, unit=f"gCO2e per {request.functional_unit}")
        status = "complete"
        steps.append(
            SCIStep(
                step="sci",
                description="Software Carbon Intensity: total emissions divided by the functional unit count.",
                formula="SCI = (O + M) / R",
                value=sci_value,
                unit=result.unit,
            )
        )

    assumptions = list(dict.fromkeys(request.assumptions))
    created_at = utcnow()
    payload = {
        "specification": SCI_SPEC_CITATION,
        "specification_version": SCI_SPEC_VERSION,
        "iso_reference": SCI_ISO_REFERENCE,
        "status": status,
        "inputs": request.model_dump(mode="json"),
        "normalized": normalized,
        "missing_inputs": missing,
        "warnings": warnings,
        "steps": [s.model_dump(mode="json") for s in steps],
        "operational_emissions_g": operational_g,
        "embodied_emissions_g": embodied_g,
        "total_emissions_g": total_g,
        "result": result.model_dump(mode="json") if result else None,
    }
    report = SCIReport(
        report_id=new_id("sci"),
        status=status,  # type: ignore[arg-type]
        inputs=request,
        normalized=normalized,
        missing_inputs=missing,
        warnings=warnings,
        steps=steps,
        operational_emissions_g=operational_g,
        embodied_emissions_g=embodied_g,
        total_emissions_g=total_g,
        result=result,
        assumptions=assumptions,
        limitations=list(SCI_LIMITATIONS),
        disclaimer=SCI_DISCLAIMER,
        created_at=created_at,
        engine_version=ENGINE_VERSION,
        report_sha256=_canonical_hash(payload),
    )
    return report


def _fmt(value: float | None, digits: int = 6) -> str:
    if value is None:
        return "not available"
    return f"{value:,.{digits}g}"


def report_to_markdown(report: SCIReport) -> str:
    """Render a transparent, exportable SCI report."""
    r = report.inputs
    lines: list[str] = []
    lines.append(f"# SCI report `{report.report_id}`")
    lines.append("")
    lines.append(f"- **Status:** {report.status}")
    lines.append(f"- **Specification:** {report.specification}")
    lines.append(f"- **Reference:** {report.iso_reference}")
    lines.append(f"- **Created (UTC):** {report.created_at.isoformat()}")
    lines.append(f"- **Engine:** {report.engine_version}")
    lines.append(f"- **Report SHA-256:** `{report.report_sha256}`")
    lines.append("")
    lines.append("## Declaration")
    lines.append("")
    lines.append(f"- **System boundary:** {r.boundary}")
    lines.append(f"- **Functional unit (R):** {r.functional_unit}")
    lines.append(f"- **Functional unit count (R value):** {r.r_value:g}")
    lines.append(f"- **Period:** {r.period_start.isoformat()} to {r.period_end.isoformat()}")
    lines.append("")
    lines.append("## Inputs")
    lines.append("")
    lines.append("| Input | Value | Normalized | Evidence class | Source |")
    lines.append("|---|---|---|---|---|")
    for key, label in (
        ("energy", "Energy (E)"),
        ("carbon_intensity", "Carbon intensity (I)"),
        ("embodied", "Embodied (M)"),
    ):
        value = getattr(r, key)
        if value is None:
            lines.append(f"| {label} | missing | — | — | — |")
        else:
            norm_key = {
                "energy": ("energy_kwh", "kWh"),
                "carbon_intensity": ("carbon_intensity_g_per_kwh", "gCO2e/kWh"),
                "embodied": ("embodied_g", "gCO2e"),
            }[key]
            lines.append(
                f"| {label} | {value.value:g} {value.unit} | {_fmt(report.normalized.get(norm_key[0]))} "
                f"{norm_key[1]} | {value.evidence_class.value} | {value.source} |"
            )
    lines.append("")
    if r.notes:
        lines.append(f"**Notes:** {r.notes}")
        lines.append("")
    lines.append("## Calculation steps")
    lines.append("")
    lines.append("| Step | Formula | Value | Unit |")
    lines.append("|---|---|---|---|")
    for step in report.steps:
        lines.append(f"| {step.step} | `{step.formula}` | {_fmt(step.value)} | {step.unit or '—'} |")
    lines.append("")
    lines.append("## Result")
    lines.append("")
    if report.result is not None:
        lines.append(f"**SCI = {_fmt(report.result.sci_value)} {report.result.unit}**")
    else:
        lines.append("**Incomplete — no SCI value was produced.**")
        lines.append("")
        lines.append("Missing inputs:")
        for item in report.missing_inputs:
            lines.append(f"- {item}")
    lines.append("")
    if report.warnings:
        lines.append("## Warnings")
        lines.append("")
        lines.extend(f"- {w}" for w in report.warnings)
        lines.append("")
    if report.assumptions:
        lines.append("## Assumptions recorded by the author")
        lines.append("")
        lines.extend(f"- {a}" for a in report.assumptions)
        lines.append("")
    lines.append("## Limitations")
    lines.append("")
    lines.extend(f"- {lim}" for lim in report.limitations)
    lines.append("")
    lines.append(f"> {report.disclaimer}")
    lines.append("")
    return "\n".join(lines)
