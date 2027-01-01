# Architecture

TraceCarbon is one Python package, one SQLite file and one static web UI. It has no
background workers and no message broker. Its only outbound network clients are the
explicitly invoked Kepler and Scaphandre snapshot fetchers (`fetch.py`); nothing polls or
phones home on a schedule, and measurement adapters themselves never touch the network.

## System context

```mermaid
flowchart LR
    subgraph Sources
        SDK[OpenTelemetry SDKs / Collectors]
        CC[CodeCarbon emissions.csv]
        PJ[PowerJoular CSV]
        KP[Kepler Prometheus snapshot]
        SP[Scaphandre Prometheus snapshot]
        SJ[Scaphandre JSON export]
        GJ[Generic JSON snapshot]
    end

    subgraph TraceCarbon
        OTLP["POST /v1/traces\n(OTLP protobuf / JSON)"]
        FETCH["fetch kepler|scaphandre /\nPOST /api/v1/fetch/{kepler,scaphandre}"]
        IMP["POST /api/v1/import\n(adapter registry)"]
        CORE[Core: units, schemas, correlation,\nallocation, SCI]
        DB[(SQLite\ntracecarbon.db)]
        API["/api/v1/* HTTP API"]
        WEB[React UI served from /\napps/web/dist]
    end

    SDK --> OTLP --> DB
    CC --> IMP
    PJ --> IMP
    KP --> IMP
    SP --> IMP
    SJ --> IMP
    GJ --> IMP
    PROMPT[Prometheus-compatible\nquery_range endpoint] --> FETCH --> IMP
    IMP --> CORE --> DB
    DB --> API
    WEB --> API
    CLI[tracecarbon CLI] --> CORE
    CLI --> DB
```

The **CLI and API share the same service layer** (`tracecarbon.service`). Neither contains
business rules that the other lacks: parsing, correlation, allocation and SCI arithmetic
live in pure modules.

## Layers

| Layer | Modules | Responsibility |
|---|---|---|
| Units | `units.py` | Dimension table, base units (J, W, gCO2e, gCO2e/kWh), conversion and normalisation |
| Schemas | `schemas.py` | Pydantic v2 models, enums, evidence-class derivation, deterministic ids |
| OTLP | `otlp.py` | Protobuf/JSON decode with `opentelemetry-proto`, ID normalisation, redaction policy |
| Adapters | `adapters/*` | Pure functions `text → list[MeasurementObservation]`; registry metadata; no network or database access |
| Fetcher | `fetch.py` | The only outbound HTTP clients: each explicit fetch queries Prometheus `/api/v1/query_range` for one metric (Kepler counter + zone, or one Scaphandre host/process metric), validates the matrix, renders a timestamped Prometheus text snapshot with the correct `# TYPE` (counter/gauge) and returns deterministic provenance for `raw_reference.extra`; the snapshot then goes through the pure Kepler or Scaphandre parser |
| Correlation | `correlation.py` | Strongest-identity matching, half-open overlap, ambiguity detection |
| Allocation | `allocation.py` | Versioned policy registry (`concurrent-equal-share/v1` default, `cpu-time-weighted/v1`), slice sweep, conservation accounting |
| SCI | `sci.py` | Unit-safe calculation, incomplete-input refusal, SHA-256, Markdown export |
| Storage | `storage.py` | SQLite `Database`, numbered migrations, parameterised queries |
| Demo | `demo.py` | Deterministic synthetic dataset, guarded seeding/reset |
| Service | `service.py` | Orchestration used by both CLI and API; overview, traces, allocations |
| API | `api/app.py`, `api/auth.py` | FastAPI factory, routes, validation, optional bearer-token gate, static UI mount, security headers |
| CLI | `cli.py` | `serve`, `import`, `fetch kepler`, `fetch scaphandre`, `correlate`, `allocate`, `allocations`, `sci calculate`, `adapters`, `demo`, `status` |
| Web UI | `apps/web` | React + TypeScript + Vite SPA |
| Demo service | `apps/demo-service` | OTel-instrumented FastAPI service that exports OTLP/HTTP spans |

## Data flow

1. **Trace ingest.** An OTel SDK or Collector sends `ExportTraceServiceRequest` to
   `POST /v1/traces`. The body may be protobuf or JSON and may use
   `Content-Encoding: gzip` (the Collector's default export encoding); gzip is decoded
   under the `TRACECARBON_MAX_OTLP_BYTES` cap (default 25 MiB, compressed and decoded) and
   unsupported encodings are rejected with 400. The body is parsed by
   `otlp.parse_otlp_request`, redacted according to `RedactionPolicy`, mapped to
   `SpanRecord` and inserted (`INSERT OR IGNORE` on `span_id`, so duplicate delivery is
   idempotent).
2. **Measurement import.** A snapshot is posted to `POST /api/v1/import` (or read by the
   CLI). The selected adapter validates and normalises rows into
   `MeasurementObservation`s. The deterministic `observation_id` makes re-import
   idempotent. Nothing is allocated automatically on import.
   For a live Kepler counter, `tracecarbon fetch kepler` or `POST /api/v1/fetch/kepler`
   first calls `fetch.fetch_kepler_snapshot`, which issues one `GET` to the configured
   Prometheus-compatible `/api/v1/query_range`, validates the matrix response and renders a
   timestamped Prometheus text snapshot. `service.import_kepler_fetch` then runs that text
   through the same pure `kepler-prometheus` parser with the query URL, PromQL, range and
   step in `ImportOptions.raw_extra`, so provenance lands in `raw_reference.extra` and the
   adapter layer remains network-free. For Scaphandre, `tracecarbon fetch scaphandre` or
   `POST /api/v1/fetch/scaphandre` uses `fetch.fetch_scaphandre_snapshot` to issue one
   `query_range` GET for one explicitly chosen supported metric, renders a snapshot whose
   `# TYPE` matches the metric (host energy counter; host/process power gauges), and
   `service.import_scaphandre_fetch` imports it through the unchanged
   `scaphandre-prometheus` adapter with the same provenance keys.
3. **Correlation.** `correlate_span` derives `correlated` / `ambiguous` / `unmatched`
   on demand against stored observations. It is shown in the UI and summaries but is not
   stored as evidence.
4. **Allocation.** `POST /api/v1/allocations/run` or `tracecarbon allocate` runs the
   selected registered policy (default `concurrent-equal-share/v1`; also
   `cpu-time-weighted/v1`) over observations and spans in the requested window. Current
   allocation shares for every touched observation are replaced transactionally regardless
   of the policy that produced them, so switching policy never double counts; runs from
   earlier executions stay in run history, and unattributed energy is recorded in the run
   and mirrored in the current-state `allocation_unattributed` table. `tracecarbon
   allocations` / `GET /api/v1/allocations/by-service` read current shares and
   unattributed slices without running anything, grouped by service, policy and
   observation window.
5. **SCI.** `POST /api/v1/sci/calculate` or `tracecarbon sci calculate` evaluates the SCI
   formula over explicit inputs, stores the report, and optionally exports Markdown or
   JSON. Missing inputs yield an incomplete report with no result.

## HTTP API

All application routes are under `/api/v1` (OpenAPI at `/openapi.json`, Swagger at
`/docs`). The OTLP route uses the protocol-standard path `/v1/traces`.

**Optional authentication.** When `TRACECARBON_API_TOKEN` (or `create_app(api_token=...)`)
is set, the outermost HTTP middleware requires `Authorization: Bearer <token>` on every
request under `/api`/`/api/*` and `/v1`/`/v1/*` before routing, reading the body or opening
the database, and compares the credential with `hmac.compare_digest`. Missing or wrong
credentials get `401` with `WWW-Authenticate: Bearer realm="TraceCarbon"`. `/docs`,
`/redoc`, `/openapi.json` and the static UI files remain public; the OpenAPI document
then includes the `BearerAuth` security scheme and a top-level security requirement. With
the variable unset or empty nothing changes. See [SECURITY.md](SECURITY.md).

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/health` | Version, schema version and storage counts |
| GET | `/api/v1/adapters` | Available and planned measurement adapters with licences |
| GET | `/api/v1/overview` | Totals, evidence-class breakdown, sources, latest allocation, synthetic notice |
| GET | `/api/v1/services` | Services with latency percentiles, errors, correlation counts, allocated energy |
| GET | `/api/v1/traces` | Paginated trace summaries (filters: service, status, search, window) |
| GET | `/api/v1/traces/{trace_id}` | Trace detail: spans, per-span correlation, allocations, conservation note |
| GET | `/api/v1/measurements` | Paginated observations (filters: source, type, class, host, container, service, window) |
| GET | `/api/v1/measurements/{observation_id}` | Observation detail plus the labelled derived scalar used by allocation, series coverage gaps (`coverage`) and correlated traces (`correlation`, derived on demand) |
| GET | `/api/v1/correlation/summary` | Derived correlation counts by service and basis |
| GET | `/api/v1/allocation-policies` | Registered versioned allocation policies (default, parameters, assumptions, limitations) |
| POST | `/api/v1/allocations/run` | Run and store an allocation for a window with an optional `policy` id (default `concurrent-equal-share/v1`; unknown policy `422`) |
| GET | `/api/v1/allocations` | Paginated allocation records (filter by trace, span, service, run, policy) |
| GET | `/api/v1/allocations/runs` | Recent allocation runs |
| GET | `/api/v1/allocations/runs/{run_id}` | One run payload plus paginated archived per-run shares from `allocation_history` (`404` if unknown; empty shares for pre-v3 runs without archived shares) |
| GET | `/api/v1/allocations/summary` | Allocated totals for a trace/service/span scope |
| GET | `/api/v1/allocations/by-service` | Read-only per-service breakdown of current shares by policy and observation window, with unattributed energy, conservation and unallocated observations (filters: `service`, `policy`, `start`, `end`) |
| GET | `/api/v1/allocations/{allocation_id}` | One stored allocation record (404 if unknown) |
| POST | `/api/v1/sci/calculate` | Validate, calculate and store an SCI report (201) |
| GET | `/api/v1/sci/reports` | Paginated stored reports |
| GET | `/api/v1/sci/reports/{report_id}` | One report with steps, warnings, hash and disclaimer |
| GET | `/api/v1/sci/reports/{report_id}/export` | `?format=markdown` or `?format=json` attachment |
| GET | `/api/v1/export/observations` | Deterministic current-state CSV (`text/csv` attachment) of stored observations (filters: `start`, `end`, `source`, `service`, `measurement_type`, `evidence_class`; unknown policy/enum or inverted window `422`) |
| GET | `/api/v1/export/allocations` | Deterministic CSV of current allocation shares joined to their observation, or one archived run with `run_id` (filters: `start`, `end`, `source`, `service`, `policy`, `run_id`; unknown run `404`; never summed) |
| GET | `/api/v1/export/unattributed` | Deterministic CSV of current observation-level unattributed slices, or one run's payload slices with `run_id` (same filters; `service` matches the observation-label text; unknown run `404`) |
| POST | `/api/v1/import` | Multipart measurement snapshot import with identity fields |
| POST | `/api/v1/fetch/kepler` | Query a Prometheus-compatible `/api/v1/query_range` for a Kepler counter and import the rendered snapshot; returns `{"fetch": ..., "import": ...}` (`422` bad request or parser refusal, `502` upstream failure) |
| POST | `/api/v1/fetch/scaphandre` | Query a Prometheus-compatible `/api/v1/query_range` for one selected Scaphandre metric (host power default, host energy, or process power) and import the type-correct rendered snapshot; same response shape and error codes as the Kepler fetch |
| POST | `/v1/traces` | OTLP/HTTP trace receiver (protobuf or JSON; optional gzip `Content-Encoding`, bounded by `TRACECARBON_MAX_OTLP_BYTES`) |

**Conventions**

* Pagination: `limit` (1–200) and `offset` (≥0); list responses include `total`, `limit`,
  `offset`.
* Time filters: ISO-8601 `start` and `end`; naive timestamps are treated as UTC.
* Errors: FastAPI `{"detail": ...}`; `404` for missing resources, `422` for schema or
  semantic validation failures, `413` for oversized imports or OTLP bodies, `400` for
  malformed OTLP, bad gzip or unsupported content encodings, `502` when a Kepler or
  Scaphandre fetcher's upstream endpoint fails or answers invalid JSON/shape.
* Computed responses state their nature in `note`, `policy_note` or `allocated_note`.

## Storage

Single SQLite file (default `data/tracecarbon.db`, override `TRACECARBON_DB` or
`--db`). WAL journal mode, `synchronous=NORMAL`. Migrations are numbered tuples applied
in order in a transaction; v1 creates the core tables, v2 adds `allocation_unattributed`
(backfilled from run history), and v3 adds `allocation_history` (append-only per-run
shares, backfilled from current shares). The API opens a short-lived `Database` per
request. See
[DATA_MODEL.md](DATA_MODEL.md).

## Web UI

`apps/web` is a Vite + React 19 + TypeScript single-page app. `npm run build` writes
`apps/web/dist`; `tracecarbon serve` mounts that directory at `/` when it exists. The UI
is a client-side application with seven routes across six sections (hash routing so static
hosting works without server rewrites):

| Route | View | Core question answered |
|---|---|---|
| `#/overview` | Overview | What evidence do we hold and how strong is it? |
| `#/services` | Service explorer | Which services emit traces, and how do they correlate? |
| `#/traces` | Trace list + detail | For this request, which spans are covered and by what? |
| `#/measurements` | Measurement explorer | What was actually reported, by which source, and how reliable is it? |
| `#/sci` | SCI workspace | What SCI draft follows from explicit, sourced inputs? |
| `#/integrations` | Integrations | How do I send traces and import measurements, and how do I fetch a Kepler or Scaphandre snapshot? |

The Services page also renders the read-only allocation breakdown
(`GET /api/v1/allocations/by-service`) with per-policy totals, mixed-policy warning,
per-service/per-window rows, unattributed slices and unallocated observations. The trace
detail page has an allocation-policy selector fed by `GET /api/v1/allocation-policies` and
posts the chosen `policy` to `/api/v1/allocations/run`. The Integrations page has an
explicit snapshot fetch panel with a Kepler/Scaphandre source switch (only one form is
mounted at a time; Scaphandre fetches one selected metric). A sidebar **API token** control (shown on all routes) holds an
optional bearer token in memory and `sessionStorage` for that tab and makes API calls
refetch when it changes; a `401` shows an authentication prompt instead of data.

### Interface identity

The design system baseline came from the `ui-ux-pro-max` skill (dark App Shell,
JetBrains Mono figures, IBM Plex Sans text, 44 px targets, 4.5:1 contrast, reduced-motion
support). To avoid a generic dashboard look the UI is expressed as an **evidence ledger**:
near-black slate surfaces, one hairline rule system, no gradient hero cards, no rounded
pastel stat tiles; evidence classes use one consistent stamp treatment
(`measured` green, `estimated` amber, `allocated` blue-slate, `synthetic` magenta); all
figures are tabular monospace; every computed value carries a visible note on how it was
obtained. The synthetic-data banner is persistent and cannot be dismissed.

## Deployment view

* **Local:** Python virtualenv + `tracecarbon serve` (UI from `apps/web/dist`).
* **Container:** multi-stage `Dockerfile` builds the UI with Node then installs the Python
  package; `docker-compose.yml` runs TraceCarbon with an OpenTelemetry Collector and the
  instrumented demo service. The compose file is statically checked; see
  [PROJECT_STATUS.md](PROJECT_STATUS.md) for what was executed.
* **Reverse proxy:** required for TLS and per-user authentication if not bound to
  localhost. The built-in optional shared bearer token (`TRACECARBON_API_TOKEN`) covers
  `/api/*` and `/v1/*` and is forwarded by the Compose Collector, feeder and health checks;
  the bundled UI can supply it through the sidebar token control. It is still a shared
  secret, not a substitute for TLS, user accounts or an audit log.

## What is deliberately not in the architecture

No message queue, no auth server, no external grid-intensity API client, no hardware
probe, no code that performs carbon offsets, no telemetry export to third parties.
