# SCI Methodology in TraceCarbon

## Specification basis

* **GSF Software Carbon Intensity (SCI) Specification v1.1.0** (Green Software Foundation /
  Joint Development Foundation, 2024), <https://sci.greensoftware.foundation/>.
* Reference international standard: **ISO/IEC 21031:2024**.
* Checked 2026-12-27. TraceCarbon implements the arithmetic and reporting discipline
  described below; it **does not certify compliance** with either document.

## Formula and units

```
O   = E × I                 operational emissions            gCO2e
C   = O + M                 total emissions                  gCO2e
SCI = C / R                 intensity                        gCO2e per functional unit
```

| Symbol | Meaning | Accepted units → normalised |
|---|---|---|
| `E` | Energy consumed by the declared software boundary over the period (including a PUE multiplier if the boundary includes supporting infrastructure — fold PUE into the kWh value) | J, kJ, MJ, Wh, kWh, MWh → kWh |
| `I` | Carbon intensity of the energy for the location and time (average or marginal, as declared) | gCO2e/kWh, kgCO2e/kWh, gCO2e/Wh, kgCO2e/MWh, tCO2e/MWh → gCO2e/kWh |
| `M` | Embodied emissions attributable to the boundary for the period (e.g. hardware embodied emissions × time share × resource share) | mgCO2e, gCO2e, kgCO2e, tCO2e → gCO2e |
| `R` | Functional unit count (must be > 0), e.g. API requests, users, machine-hours | count as supplied |

SCI is a **rate** (gCO2e per functional unit), not a total footprint. Offsets and
renewable-energy purchases are not part of the formula and are not supported.

## Four-step discipline

| Step | What the spec asks | What TraceCarbon does |
|---|---|---|
| **Boundary** | State which software and infrastructure are in scope | `boundary` is a required string stored verbatim in the report; displayed in exports and UI. |
| **Impact** | Identify operational and embodied impacts | Separate `energy`, `carbon_intensity` and `embodied` inputs, each with its own source and evidence class. |
| **Quantify** | Quantify E, I, M and R in consistent units | Unit normalisation, arithmetic steps, refusal when an input is missing. |
| **Report** | Disclose method, assumptions and limitations | Steps, warnings, assumptions, limitations, SHA-256 hash and disclaimer in JSON and Markdown. |

## Calculation behaviour

1. **Validate** the request: boundary (3–2000 chars), functional unit (1–160 chars),
   `r_value > 0`, ISO-8601 `period_end > period_start`. Naive timestamps are treated as
   UTC. Numeric inputs must be ≥ 0 and use units of the right dimension.
2. **Normalise** each present input to kWh, gCO2e/kWh and gCO2e.
3. **Detect missing inputs.** If any of E, I or M is absent, the report is written with
   `status: "incomplete"`, `missing_inputs: [...]` and `result: null`. No partial or
   default value is produced. Steps are included only for the quantities that could be
   computed.
4. **Compute** `O = E × I` when both are present; `C = O + M` when M is present; and
   `SCI = C / R` when all are present (`status: "complete"`).
5. **Warn** (never silently adjust):
   * synthetic input → warning that the result only demonstrates the calculation;
   * estimated input → warning that it is modelled, not directly measured;
   * allocated input → warning that it is an allocated share of a larger total;
   * any non-measured input → warning that the result inherits that limitation;
   * explicit `M = 0` → warning that the specification expects an embodied estimate,
     with any justification expected in `assumptions`;
   * explicit `E = 0` or `I = 0` → warning about the constructed result.
6. **Hash**: `report_sha256` is the SHA-256 of the canonical JSON (sorted keys, compact
   separators) of specification, status, inputs, normalised values, missing inputs,
   warnings, steps, operational/embodied/total emissions and result. `created_at`, ids
   and the hash are excluded, so identical inputs yield the same hash.
7. **Store** in `sci_reports` and expose JSON and Markdown exports.

## Evidence class of an SCI result

An SCI report is a **derived calculation**, never an observation. It does not have an
`evidence_class` of its own; it inherits the weakest quality of its inputs through
warnings. A synthetic input yields a synthetic-result warning; an allocated input is
labelled allocated; an estimated input is labelled estimated. The disclaimer states that
TraceCarbon does not verify inputs or certify compliance.

## Linking ledger data to SCI inputs

The workspace does not auto-fill I or M, and it does not hide provenance. When a user
chooses ledger-derived numbers, the UI/README show how to derive them and label the input
`allocated` or `estimated` as appropriate:

* **E (energy)** — sum of observation `normalized_value` (J → kWh) for the boundary and
  period, **or** sum of allocated shares for a trace/service (label `allocated`; those
  shares sum to the portion of measured energy attributed by policy, not to a direct
  measurement).
* **I (carbon intensity)** — must be supplied from a declared source (grid operator,
  regional average, marginal model, contractual instrument), with location and time
  window named in `source` and `note`. TraceCarbon does not fetch grid data.
* **M (embodied emissions)** — must be estimated by the user from hardware life-cycle
  data using time and resource share. TraceCarbon does not ship embodied-emissions
  factors.
* **R** — counted from the declared functional unit. The demo derives R from spans in the
  period and labels the source accordingly.

## Demo reports

`tracecarbon demo seed` stores two synthetic reports to demonstrate both outcomes:

1. **Complete synthetic report** — E from synthetic observations (allocated to the demo
   service), I from a synthetic grid fixture, M from a synthetic embodied fixture, R from
   synthetic request spans. Result in `gCO2e per API request`. The boundary string starts
   with `SYNTHETIC DEMO`.
2. **Incomplete report** — omits embodied emissions M. `status: "incomplete"`,
   `missing_inputs: ["embodied emissions (M)"]`, `result: null`.

Neither is an estimate of any real system.

## Out of scope

* No automatic grid-intensity API, no market-based instruments, no offsets, no PUE
  database, no embodied-emissions factor database.
* No certification, verification statement or assured disclosure.
* No comparison claim between services unless boundary, functional unit, method and
  period are identical.
