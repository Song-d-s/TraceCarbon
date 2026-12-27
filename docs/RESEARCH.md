# Research Notes

All sources below were checked on **2026-12-27**. Versions and statuses change; re-check
links before relying on them. This file records what was learned, what was decided from it,
and what could not be verified.

## 1. GSF Software Carbon Intensity (SCI) specification

* **Primary source:** <https://sci.greensoftware.foundation/> — Software Carbon Intensity
  (SCI) Specification, version **1.1.0** (Green Software Foundation / Joint Development
  Foundation, 2024). ISO/IEC 21031:2024 is the corresponding international standard; the
  specification page references it.
* **Formula:** `SCI = ((E × I) + M) / R`
  * `E` — energy consumed by the software boundary in kWh. It may include a PUE multiplier
    when the boundary includes supporting infrastructure.
  * `I` — marginal or average carbon intensity of the energy in gCO2e/kWh, location- and
    time-specific.
  * `M` — embodied emissions of the hardware apportioned to the software boundary, in
    gCO2e (time share × resource share).
  * `R` — the functional unit (for example, one API request, one user, one machine-hour).
  * Result unit: gCO2e per functional unit.
* **Method:** the specification uses the four-step approach **Boundary → Impact →
  Quantify → Report**. The boundary is defined, then each impact category is quantified
  across operational and embodied emissions, then reported.
* **Key properties:** SCI is a *rate* (per functional unit), not an offset or a total
  footprint. Offsets and renewable-energy purchases are not subtracted. The boundary must
  be explicitly stated; comparisons require the same boundary and functional unit.
* **Implication for TraceCarbon:** the calculator implements only the arithmetic and
  evidence bookkeeping. It refuses to produce a value when `E`, `I` or `M` is missing
  (`status: incomplete`), rather than silently defaulting `M` or `I` to zero. It reports
  each input's provenance, normalizes units, hashes the report and adds a disclaimer.
  TraceCarbon does not certify compliance with the GSF specification or ISO/IEC 21031:2024.

## 2. GSF SCI for OpenTelemetry

* **Sources:**
  * <https://greensoftware.foundation/tools/sci-for-opentelemetry>
  * <https://greensoftware.foundation/assemblies/sci-for-open-telemetry>
  * repository `Green-Software-Foundation/sci-otel` (Apache-2.0), status **Pre-Draft**
  * CNCF blog post dated **2026-10-15** on the SCI for OpenTelemetry work.
* **Status checked 2026-12-27:**
  * The project is in the **Pre-Draft** stage.
  * A working assembly runs **23 July – 31 December 2026**.
  * Only **Topic 1** has a consensus candidate; there are **no stable, ratified
    conventions** yet for attributes, metrics or a semantic mapping from SCI to OTel.
* **Decision:** TraceCarbon does **not** emit or depend on draft `sci.*` attribute names.
  It keeps its own clearly versioned internal model, uses standard OpenTelemetry semantic
  conventions (`service.*`, `container.*`, `k8s.*`, `host.*`) for identity, and documents
  this as a compatibility surface that will follow the eventual stable conventions.
  See [STANDARDS_AND_COMPATIBILITY.md](STANDARDS_AND_COMPATIBILITY.md).

## 3. Measurement and energy tooling (licence and capability snapshot)

| Tool | Version checked | Date | Licence | What it actually measures | Main limitations | TraceCarbon treatment |
|---|---|---|---|---|---|---|
| CodeCarbon (`mlco2/codecarbon`) | v3.3.3 | 2026-11-22 | MIT | Tracks a machine/process and emits CSV; combines hardware counters (CPU/GPU where available) with models (notably RAM power). | Estimator, not a direct measurement; one row per tracked run, not per span; CSV has no hostname; live output rows are running totals. | `codecarbon-csv` adapter; evidence class **estimated**. |
| Kepler (`sustainable-computing-io/kepler`) | v0.14.3 | 2026-12-04 | Apache-2.0 | eBPF-based exporter of container/pod energy estimates derived from hardware meters exposed as Prometheus counters (e.g. `kepler_container_cpu_joules_total`). | Requires Linux with RAPL/powercap or other meter; no RAPL in most VMs; RAPL zones overlap (package contains core/uncore); no separate DRAM metric since 0.10 (DRAM is a zone); counters need deltas. | `kepler-prometheus` adapter; converts cumulative counters to window deltas; **measured** (hardware counter) with limitations stated. |
| PowerJoular (`joular/powerjoular`) | 2.0.0 | 2026-12-03 | GPL-3.0 | Samples platform power (RAPL etc.) for system or a process and exports CSV. | Platform/OS dependent; coarse (typically 1 s) relative to spans; GPL-3.0. | `powerjoular-csv` adapter; **format import only, no PowerJoular code**; **measured** where counter-based, with limitations. |
| Scaphandre (`hubblo-org/scaphandre`) | v1.0.3 | 2026-07-17 | Apache-2.0 | Rust agent reading RAPL/powercap and `/proc` CPU-time; Prometheus/JSON exporters; process attribution derived from CPU-time between scrapes. | Linux only; needs powercap access; per-process split is an estimate. | Listed as **planned** (`scaphandre-prometheus`); not implemented. |
| Green Metrics Tool (`green-coding-solutions/green-metrics-tool`) | v5.0 | 2026-12-09 | AGPL-3.0 | Orchestrates Docker containers on a dedicated host, measures machine and optionally container energy per scenario. | Scenario tool, not live observability; AGPL-3.0; dedicated Linux host. | Listed as **planned** (`green-metrics-tool-export`, exports only); no code reused. |
| Spanergy (research, CCGrid 2026) | arXiv:2607.24902 | 2026-12-27 | see artifact | Pairs power series with traces and allocates equal shares over concurrent, right-open span slices; reports a conservation ratio `r_us` flagged when > 1.01 and uncovered share `1 − r_us`. | Research pipeline; overhead figures; not a maintained integration. | Prior art for `concurrent-equal-share/v1`; listed as **planned** entry `spanergy`. |

Other arXiv paper `2611.32731` was surfaced during the search but **not inspected** and is
not relied upon. Upstream documentation URLs that returned 404 during research were
replaced by raw GitHub documentation files or release pages.

## 4. OpenTelemetry building blocks

| Component | Version checked | Licence | Use in TraceCarbon |
|---|---|---|---|
| `opentelemetry-proto` | v1.12.0 | Apache-2.0 | Python package `opentelemetry-proto` decodes real `ExportTraceServiceRequest` protobuf and JSON bodies instead of a hand-written parser. |
| Semantic conventions | v1.46.0 | Apache-2.0 | Resource attribute names for identity mapping (`service.*`, `container.*`, `k8s.*`, `host.*`, `process.*`, `cloud.*`) and span attribute allow-list. |
| OpenTelemetry Collector | v0.167.0 | Apache-2.0 | Example `deploy/otel/collector.yaml` forwards OTLP/HTTP traces to `POST /v1/traces`. |
| `opentelemetry-python` SDK + OTLP/HTTP exporter | installed in demo env | Apache-2.0 | `apps/demo-service` produces genuine OTLP spans; TraceCarbon is the receiver. |

## 5. Open questions / not verified

* Exact stable SCI-to-OTel semantic conventions (work in progress upstream).
* Scaphandre JSON/Prometheus split by process scope for container mapping.
* Green Metrics Tool export schema details for v5.0 (documentation page structure was not fully captured).
* Any live grid carbon-intensity API: **not integrated by design**; `I` is an explicit input.
* Real hardware measurements of any kind: no physical measurement was performed for this
  repository. All test data is synthetic.
