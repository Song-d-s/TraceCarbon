# Changelog

All notable changes to TraceCarbon are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project adheres to
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

* Research and standards groundwork: GSF SCI Specification v1.1.0, ISO/IEC 21031:2024
  reference, GSF SCI for OpenTelemetry Pre-Draft status, and capability/licence checks for
  CodeCarbon, Kepler, PowerJoular, Scaphandre and Green Metrics Tool (see `docs/`).
* Deterministic core: units, versioned schemas, evidence-class derivation, OTLP protobuf
  and JSON decoding with redaction policy, identity-based span-to-measurement correlation,
  the `concurrent-equal-share/v1` allocation policy with conservation accounting, and the
  SCI calculation engine with SHA-256 report hashing and Markdown export.
* SQLite storage with numbered migrations (schema v1) and idempotent import of spans and
  observations.
* Measurement adapters: CodeCarbon `emissions.csv`, PowerJoular CSV (format only),
  Kepler Prometheus text snapshots, generic JSON, and a synthetic.fixture generator.
  Planned entries for Scaphandre, Green Metrics Tool and Spanergy are listed honestly
  with status `planned`.
* FastAPI service under `/api/v1/*`, an OTLP/HTTP trace receiver at `POST /v1/traces`,
  OpenAPI documentation at `/docs`, multipart file import, SCI calculation and export.
* CLI: `serve`, `import`, `correlate`, `allocate`, `sci calculate`, `adapters`,
  `demo seed`, `status`.
* Deterministic synthetic demo dataset, clearly labelled synthetic in every surface.
* Web UI (`apps/web`, React + TypeScript + Vite) with seven routes: Overview, Services,
  Traces, Trace detail, Measurements, SCI workspace and Integrations.
* Instrumented demo service (`apps/demo-service`, FastAPI + OpenTelemetry SDK), OpenTelemetry
  Collector example, Dockerfile and Docker Compose stack, example fixtures and GitHub
  Actions CI/release workflows.
* Security hardening tests for the Content-Security-Policy header (API/UI on, `/docs`
  exempt) and the `TRACECARBON_MAX_IMPORT_BYTES` import cap in both API and CLI.
* Test suite covering units, schemas, OTLP, correlation, allocation, SCI, adapters,
  storage, demo, API, CLI and browser UI/accessibility checks.
