# Research Notes

All sources below were checked on **2026-12-27**, except the Scaphandre
metric/exporter details (v1.0.3 tag source, `docs_src/references/metrics.md` and
`src/exporters/prometheus.rs`), which were checked on **2026-12-29**, and the Scaphandre
JSON exporter source (`src/exporters/json.rs`) and Scaphandre fetch validation, checked on
**2026-12-31**. Versions and statuses change; re-check links before relying on them. This
file records what was learned, what was decided from it, and what could not be verified.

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
| Kepler (`sustainable-computing-io/kepler`) | v0.14.3 | 2026-12-04 | Apache-2.0 | eBPF-based exporter of container/pod energy estimates derived from hardware meters exposed as Prometheus counters (e.g. `kepler_container_cpu_joules_total`). | Requires Linux with RAPL/powercap or other meter; no RAPL in most VMs; RAPL zones overlap (package contains core/uncore); no separate DRAM metric since 0.10 (DRAM is a zone); counters need deltas. | `kepler-prometheus` adapter; converts cumulative counters to window deltas; **measured** (hardware counter) with limitations stated. Metric reference (`docs/user/metrics.md`, checked 2026-12-29): `kepler_container_cpu_joules_total` is a counter with labels `container_id`, `container_name`, `runtime`, `state`, `zone`, `pod_id` and constant `node_name`; query one `zone` at a time. |
| PowerJoular (`joular/powerjoular`) | 2.0.0 | 2026-12-03 | GPL-3.0 | Samples platform power (RAPL etc.) for system or a process and exports CSV. | Platform/OS dependent; coarse (typically 1 s) relative to spans; GPL-3.0. | `powerjoular-csv` adapter; **format import only, no PowerJoular code**; **measured** where counter-based, with limitations. |
| Scaphandre (`hubblo-org/scaphandre`) | v1.0.3 | 2026-07-17 | Apache-2.0 | Rust agent on Linux reading RAPL/powercap or MSR energy counters and `/proc` CPU time; Prometheus and JSON exporters. Prometheus metrics (metrics.md at v1.0.3, checked 2026-12-29): `scaph_host_energy_microjoules` (counter, µJ, optional `value_source`), `scaph_host_power_microwatts` (gauge, µW, RAPL PSYS if available else PKG+DRAM plus an estimate of other components), `scaph_process_power_consumption_microwatts` (gauge, µW, labels `pid`, `exe`, optional `cmdline`, and with `--containers` container/Kubernetes labels). Process power is host power change × CPU-usage share between scrapes (`src/sensors/mod.rs`). | Linux only; needs powercap/MSR access; per-process split is an estimate, not a sensor reading; host power may include estimated non-CPU components. **The Prometheus exporter (`src/exporters/prometheus.rs`) formats only name/labels/value and writes no sample timestamp**, so raw `/metrics` scrapes lack time information and need Prometheus (or an equivalent) to attach scrape timestamps. | `scaphandre-prometheus` adapter; requires timestamped Prometheus text snapshots (millisecond timestamps), refuses untimestamped scrapes, records host energy/power as **measured** and process power as **estimated** with quality `low`; redacts `cmdline` and credential-like labels. `scaphandre-json` adapter reads the JSON exporter array (`src/exporters/json.rs` at v1.0.3, checked 2026-12-31): `host.consumption` and `consumers[].consumption` are microwatts with epoch-second timestamps; `host` becomes measured power, consumers become estimated process power with optional container metadata, and `cmdline` is always redacted. JSON reports are gauges (left sample held over `[t_i, t_i+1)`, final sample dropped), contain only the top consumers per report, and carry no Kubernetes labels or hostname (host identity comes from `--host`). |
| Green Metrics Tool (`green-coding-solutions/green-metrics-tool`) | v5.0 | 2026-12-09 | AGPL-3.0 | Orchestrates Docker containers on a dedicated host, measures machine and optionally container energy per scenario. | Scenario tool, not live observability; AGPL-3.0; dedicated Linux host. | Listed as **planned** (`green-metrics-tool-export`, exports only); no code reused. |
| Spanergy (research, CCGrid 2026) | arXiv:2607.24902 | 2026-12-27 | see artifact | Pairs power series with traces and allocates equal shares over concurrent, right-open span slices; reports a conservation ratio `r_us` flagged when > 1.01 and uncovered share `1 − r_us`. | Research pipeline; overhead figures; not a maintained integration. | Prior art for `concurrent-equal-share/v1`; listed as **planned** entry `spanergy`. |

**Prometheus HTTP API (checked 2026-12-29).** Prometheus latest release at check time:
**v3.17.0**, published 2026-12-11. Source: `prometheus/prometheus` `docs/querying/api.md`
(main branch). `GET /api/v1/query_range` takes `query`, `start`, `end`, `step` (duration or
float seconds) and optional `timeout`; a successful range query returns
`{"status":"success","data":{"resultType":"matrix","result":[{"metric":{...},"values":[[<unix_seconds>,"<value_string>"], ...]}]}}`;
errors return `status: "error"` with `errorType` and `error`. TraceCarbon's fetcher follows
this shape, uses RFC 3339 UTC for `start`/`end`, sends the operator's `step` unchanged, and
does not send the optional `timeout` parameter (the HTTP client timeout is local).

**Validation note (2026-12-29/30).** The fetcher was exercised against a real Prometheus
**3.17.0** (build `20261211-08:25:24`, revision `09044a3c117f46`) container scraping a
temporary test exporter over `127.0.0.1:19090`; the generated PromQL
`kepler_container_cpu_joules_total{zone="package"}` returned 2 series / 12 samples over a
12 s, 1 s-step range and imported 10 one-second delta observations. Separately, a real
**CodeCarbon 3.3.3** run showed that its CSV `timestamp` is local wall-clock time
(`datetime.now()` in `emissions_tracker.py`, no offset), which motivated the `utc_offset`
import option, and a real **PowerJoular 2.0.0** Windows run showed `-1.0000` sentinel rows in
process CSVs when the monitored process cannot be read.

**Scaphandre fetcher validation (2026-12-31).** The Scaphandre fetch path was exercised
against a real Prometheus **3.17.0** (revision `09044a3c117f4690a75518ae0ef591a9c7181939`)
container scraping a temporary test exporter serving `scaph_host_power_microwatts` at
50,000,000 µW over 1 s scrapes. `tracecarbon fetch scaphandre --metric
scaph_host_power_microwatts --step 1s` issued one `query_range` request, rendered a `gauge`
snapshot with 5 samples, and imported 4 measured 1-second power windows. The endpoint
carried a synthetic test series, not a Scaphandre exporter, and no RAPL/powercap hardware
was involved.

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
* Scaphandre JSON exporter timestamp conventions have been implemented from the v1.0.3
  `src/exporters/json.rs` source and a synthetic fixture, but not compared with output from
  a running Scaphandre exporter. Scaphandre Prometheus snapshots still need timestamps from
  Prometheus or an equivalent, because raw `/metrics` emits none.
* Green Metrics Tool export schema details for v5.0 (documentation page structure was not fully captured).
* Any live grid carbon-intensity API: **not integrated by design**; `I` is an explicit input.
* Real hardware measurements of any kind: no physical measurement was performed for this
  repository. All test data is synthetic.
* No live Kepler or Scaphandre exporter (Linux host with RAPL/powercap; eBPF/BTF for
  Kepler) has been run. Both HTTP snapshot fetchers were verified against a real Prometheus
  3.17.0 server scraping synthetic test series (Kepler 2026-12-29; Scaphandre 2026-12-31),
  and against in-process stubs; their upstream tools' own output formats were not
  end-to-end validated against a running daemon.

## 6. Addendum: cloud interfaces, new prior art, demand and proceed decision

Added 2026-12-27 during the follow-up pass. Nothing above is retracted; this section
records later checks and the decisions taken from them.

### 6.1 Cloud provider carbon interfaces (not usable as per-span evidence)

| Provider | Interface | Granularity / latency | Access path | Implication for TraceCarbon |
|---|---|---|---|---|
| AWS | Customer Carbon Footprint Tool / AWS Sustainability | Monthly account-level estimates; since **2025-12-16** published between the **15th and 21st of the month following usage** (previously up to a three-month lag); by scope, Region and service. | Billing and Cost Management console; the AWS Sustainability user guide notes data appears the month after usage and omits immaterial amounts (<0.5 g CO2e). | Account/Region/service aggregate, no workload or span dimension and no raw observation window. Not an evidence input. |
| Microsoft Azure | Emissions Impact Dashboard (and Microsoft 365 variant) | **Monthly**, by service and data-center region. | Power BI app connected to the organization's data (up to 24 h to appear). Microsoft documents that the Power BI-hosted dashboard is **retired 2027-03-31**. | Too coarse and time-lagged for span correlation; retirement notice makes it a poor integration target. |
| Google Cloud | Carbon Footprint export to BigQuery | **Monthly** partitioned table `carbon_footprint`; exported on the **15th of the following month**; backfill to Jan 2021; per billing account and covered services; BigQuery storage/query costs apply. | BigQuery Data Transfer Service; service agent `els-da-carbon@gcp-carbon-footprint-exports.iam.gserviceaccount.com` needs access to the destination dataset. | Monthly billing-account aggregate; not per-span. A possible future reconciliation import, not a measurement source. |

Sources:

* AWS announcement: <https://aws.amazon.com/about-aws/whats-new/2025/12/aws-reduces-publishing-time-carbon-footprint-data>
* AWS Sustainability user guide: <https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/ccft-overview.html>
* Azure deployment considerations (updated 2025-10-21, includes the retirement notice):
  <https://learn.microsoft.com/en-us/industry/well-architected/sustainability/emissions-impact-dashboard-deploy>
* Google Cloud export documentation: <https://docs.cloud.google.com/carbon-footprint/docs/export>

**Decision:** none of these is integrated as an evidence source. They measure a billing
account, not a trace, and are monthly and lagged. If reconciliation against cloud bills is
added later, it should be a clearly separate "reconciliation import" (not an
`observations` row) because it cannot satisfy the time-window and target-identity rules in
[DATA_MODEL.md](DATA_MODEL.md).

### 6.2 New prior art: Perf Sentinel

Checked 2026-12-27: `Institut-du-Numerique-Responsable/perf-sentinel`, created 2026-03-14,
47 stars, 4 open issues, latest release **v0.58.2** (2026-12-26), licence **AGPL-3.0**,
self-described (pre-1.0 beta) as performance anti-pattern detection (N+1, redundant, slow,
fan-out, chatty, pool saturation, serialized calls) with carbon-aware scoring. Its
documentation describes OTel input through a CI gate or OTLP daemon, bottom-up energy
estimates using RAPL via Alumet/Scaphandre/Kepler or Redfish, and an SCI v1.0 numerator
with per-region `co2.total` and `co2.avoidable` figures.

Difference from TraceCarbon: Perf Sentinel finds inefficient call patterns and produces
**estimates**; it is not a provenance ledger of raw measurement windows and does not
implement an explicit allocation policy over stored observations. Its AGPL-3.0 licence
means no code is reused. It is listed as another consumer of OTel data, not a source
adapter.

### 6.3 Upstream repository activity snapshot

GitHub API on 2026-12-27 (stars/open issues/pushed at; latest release):

| Repository | Licence | Stars | Open issues | Last push | Latest release |
|---|---|---|---|---|---|
| `mlco2/codecarbon` | MIT | 1969 | 139 | 2026-12-25 | v3.3.3 (2026-11-22) |
| `sustainable-computing-io/kepler` | Apache-2.0 | 1631 | 85 | 2026-12-24 | v0.14.3 (2026-12-04) |
| `joular/powerjoular` | GPL-3.0 | 132 | 3 | 2026-12-03 | 2.0.0 (2026-12-03) |
| `hubblo-org/scaphandre` | Apache-2.0 | 2025 | 105 | 2026-07-19 | v1.0.3 (2026-07-17) |
| `green-coding-solutions/green-metrics-tool` | metadata `NOASSERTION` (upstream AGPL-3.0) | 261 | 56 | 2026-12-25 | v5.0 (2026-12-09) |
| `Institut-du-Numerique-Responsable/perf-sentinel` | AGPL-3.0 | 47 | 4 | 2026-12-26 | v0.58.2 (2026-12-26) |

All are active. That cuts both ways: the input tools keep improving (good for TraceCarbon's
adapters), and each could add trace awareness on its own. The formats imported by
TraceCarbon are documented public outputs, so adapter maintenance is bounded.

### 6.4 Demand validation (what evidence exists, and what does not)

No user interviews, waitlist, download counts or design-partner commitments exist for this
alpha. The evidence available is indirect:

* Upstream issue `mlco2/codecarbon#504`, "RFE: Add support for OpenTelemetry metrics and
  tracing" (opened 2024-02-23, still open on 2026-12-27), shows users of an estimator tool
  asking for trace-level integration.
* The Green Software Foundation runs an SCI for OpenTelemetry assembly (Jul–Dec 2026,
  Pre-Draft); standards work at that level implies shared pain, though it is not proof of
  product demand.
* GitHub searches for trace/OTel issues in Kepler, CodeCarbon and Scaphandre return very
  few items (Kepler: 2; CodeCarbon: 4, including #504), so the conversation is early rather
  than crowded.

**Honest read:** problem plausibility is supported; purchasing/adoption demand is
unproven. The realistic path is bottom-up among platform/SRE teams already running OTel
and Kepler or Scaphandre, starting as a local pilot (one service, one host or namespace,
one SCI boundary), then team-wide. The trigger to re-evaluate scope is when GSF
SCI-for-OTel reaches a stable status: if OTel exporters emit trustworthy energy directly,
TraceCarbon should consume those conventions and keep its value in provenance, allocation
and SCI reporting rather than in correlation alone.

### 6.5 Licence choice: Apache-2.0

TraceCarbon is licensed **Apache-2.0** (see `LICENSE`). Reasons:

* Permissive: companies can run, modify and embed it without an obligation to publish
  their own code, which matters for an in-house observability tool.
* Explicit patent grant and patent-litigation termination terms, which MIT lacks — useful
  for something designed to become infrastructure.
* Compatible with the MIT/Apache-2.0 inputs it reads at runtime (OTel, Kepler, CodeCarbon
  data) and with the Apache-2.0 ecosystem of OpenTelemetry.
* It is deliberately **not** GPL/AGPL: no GPL-3.0 (PowerJoular) or AGPL-3.0 (Green Metrics
  Tool, Perf Sentinel) code is copied or linked. Those tools are supported only through
  format imports of files they export, and their licences are recorded in the adapter
  registry.

### 6.6 Proceed decision

**Decision: proceed** with TraceCarbon as an open-source, local-first evidence ledger.

| Question | Confidence | Basis |
|---|---|---|
| Can traces be linked to measurement observations defensibly, with gaps and conflicts shown? | **High** — implemented and tested | Deterministic correlation tiers, allocation with conservation checks, incomplete-SCI refusal, tests in `tests/` |
| Do usable open measurement sources exist? | **High** | Active CodeCarbon, Kepler, PowerJoular, Scaphandre; all licence-checked |
| Do stable SCI/OTel conventions exist yet? | **Low (they do not)** | `sci-otel` is Pre-Draft; TraceCarbon keeps a versioned internal model (ADR-012) |
| Is there demonstrated market demand? | **Low–medium** | Indirect signals only (§6.4); no interviews or usage data |
| Is a paid/cloud variant justified now? | **No** | Not built; out of scope |

Conditions that would change this decision are recorded in §6.4 and in
[PROJECT_STATUS.md](PROJECT_STATUS.md) §8.
