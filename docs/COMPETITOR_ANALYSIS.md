# Competitor and Prior-Art Analysis

Checked 2026-12-27. "Competitor" here means any tool an engineer might reach for instead
of TraceCarbon. Several are potential **inputs** to TraceCarbon rather than true rivals.

## Landscape

| Tool / approach | Primary job | Granularity | Granularity of output | SCI / reporting | Licence / openness | Where it falls short for TraceCarbon's job |
|---|---|---|---|---|---|---|
| **CodeCarbon** (v3.3.3) | Estimate emissions of a run from Python | Whole machine/process for a run | Per-run CSV, kgCO2e and kWh | No SCI report; estimated values | MIT | Not per span, no trace awareness, estimates rather than measurements; identity must be supplied. |
| **Kepler** (v0.14.3) | Kubernetes container energy/power via eBPF + hardware meters | Container/pod, sampled | Prometheus counters | Raw metrics only | Apache-2.0 | No trace correlation, no allocation policy, no SCI; counters need state and zone discipline. |
| **PowerJoular** (2.0.0) | Power sampling for system or process | System/process, 1 s typical | CSV | None | GPL-3.0 | Coarse; GPL; no trace awareness. |
| **Scaphandre** (v1.0.3) | Host/process power exporter | Host/process | Prometheus/JSON | None | Apache-2.0 | Linux-only; process split is estimated; no trace model. |
| **Green Metrics Tool** (v5.0) | Measure a containerized scenario | Scenario/container on dedicated host | Web reports, JSON | Energy/carbon metrics per run | AGPL-3.0 | Not live observability; no spans; AGPL. |
| **Spanergy** (research, arXiv:2607.24902) | Allocate energy to spans | Span slices | Research output | No report product | Research artifact | Research code; not a maintained product; TraceCarbon implements the same policy idea independently. |
| **Perf Sentinel** (v0.58.2, beta) | Detect performance anti-patterns from OTel data; score them with estimated energy and carbon | Request pattern / finding | Estimates per finding, per-region `co2.total` and `co2.avoidable` | SCI v1.0-style numerator on estimates; no report ledger | AGPL-3.0 | Estimates, not raw measurement windows; no provenance ledger, evidence classes or allocation policy; AGPL-3.0 (no code reuse). See [RESEARCH.md](RESEARCH.md) §6.2. |
| **Cloud carbon dashboards / FinOps tools** | Cost and aggregate carbon estimates | Account/region/service | Dashboards | Varies; mostly total footprint | Commercial | Usually estimate-based aggregation, not trace-level attribution with evidence classes; often opaque methods. |
| **Manual spreadsheet** | Any calculation | Whatever you type | Static | Formula only | n/a | No provenance, no reproducibility, easy to relabel estimates as measurements. |

## What nobody does well (the gap)

1. **Trace-level evidence, not just estimates.** Existing measurement tools stop at a
   host, container or run. Existing APM tools stop at latency and cost. Nobody ships an
   open, local-first layer that connects the two while keeping evidence quality explicit.
2. **Separation of evidence classes.** Tools commonly display "emissions" without making it
   obvious whether the number is measured, modelled, allocated or synthetic. TraceCarbon
   classifies every observation (`measured`, `estimated`, `synthetic`) and every allocation
   (`allocated`) and carries the class into SCI warnings.
3. **Conservative, inspectable allocation.** Equal-share concurrent allocation is not new
   (Spanergy is prior art), but it is rarely shipped with a versioned policy id,
   conservation accounting (`allocated + unattributed = observation energy`), precedence
   rules between identity tiers, refusal to match on conflicting identity, and visible
   assumptions/limitations per record.
4. **Refusing to produce a number when inputs are missing.** Most calculators will accept
   missing `M` or `I` and quietly use zero. TraceCarbon returns an `incomplete` report with
   the exact missing inputs.
5. **Provenance as a first-class object.** Each observation keeps raw reference (file, row,
   key columns), source version, method, quality grade, warnings and limitations that are
   exposed in the API, the UI and the Markdown export.
6. **A serious, local-first developer experience.** SQLite file, one CLI, one FastAPI
   process with OTLP ingestion, a built-in web UI, Docker Compose — with no cloud account
   and no telemetry leaving the machine.

## Positioning decisions

* TraceCarbon is **complementary** to CodeCarbon, Kepler, PowerJoular, Scaphandre, Green
  Metrics Tool and Perf Sentinel. It imports their exports and never copies GPL/AGPL code.
  Perf Sentinel is a different job (finding wasteful call patterns and scoring them with
  estimates), so it is neither a data source nor a replacement; its AGPL-3.0 code is not
  reused. Where a tool is an
  estimator (CodeCarbon), TraceCarbon says so; where a tool reads hardware counters
  (Kepler, PowerJoular), TraceCarbon keeps the limitations (RAPL zones, sampling gaps,
  shared-host effects).
* It is **not** an APM product. Existing OpenTelemetry backends remain the place for
  latency debugging; TraceCarbon is a focused evidence and reporting layer.
* It is **not** a certification body. It implements the SCI calculation and the four-step
  reporting discipline, and says plainly that it does not certify ISO/IEC 21031:2024
  compliance.

See [PRODUCT_DIFFERENTIATION.md](PRODUCT_DIFFERENTIATION.md) for the resulting product
thesis and [TECHNICAL_DECISIONS.md](TECHNICAL_DECISIONS.md) for the architecture choices
that follow from it.
