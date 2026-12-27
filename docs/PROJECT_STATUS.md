# Project Status

Snapshot date: **2026-12-27**. Version: **0.1.0 (alpha)**. No git commit existed while the
work was done; the repository is initialised and committed at the end of the build.

This document records what was **actually executed** in the build environment, what was
only written or statically reviewed, and what remains open. Counts and command outputs
below are copied from real runs, not projections.

## 1. Build environment

| Component | Observed |
|---|---|
| OS / shell | Windows, PowerShell |
| Python | 3.11.9 in `E:\TraceCarbon\.venv` |
| Node / npm | v26.13.0 / 12.2.2 |
| Browser for UI checks | Microsoft Edge (installed at the default Windows path) |
| Docker CLI / Compose | 29.9.3 / v5.7.0 — **daemon not running** (`docker info` exits 1) |
| Network | Available (PiPy/npm installs and research fetches worked) |

## 2. Phase status

| Phase | Status | What was done | Evidence / caveat |
|---|---|---|---|
| 0 — Environment and skills | Done | Inspected the runtime, skill catalogue and existing files; recorded findings in [SKILLS_AND_TOOLING.md](SKILLS_AND_TOOLING.md) | Only `ui-ux-pro-max` and `no-ai-design-slop` skill files were present to read; other catalogue skills were not on disk and are recorded honestly |
| 1 — Research and product validation | Done | Primary-source research on GSF SCI v1.1.0, ISO/IEC 21031:2024, GSF `sci-otel` Pre-Draft, OTel semantic conventions, and CodeCarbon / Kepler / Scaphandre / PowerJoular / Green Metrics Tool / Spanergy; competitor and differentiation docs; proceed decision | [RESEARCH.md](RESEARCH.md), [COMPETITOR_ANALYSIS.md](COMPETITOR_ANALYSIS.md), [STANDARDS_AND_COMPATIBILITY.md](STANDARDS_AND_COMPATIBILITY.md), [PRODUCT_DIFFERENTIATION.md](PRODUCT_DIFFERENTIATION.md). Some upstream doc URLs returned 404; raw GitHub files were used and noted there |
| 2 — Architecture and schemas | Done | Boundaries, five separate data categories, evidence-class rules, correlation tiers, allocation policy, incomplete-SCI refusal, 13 ADRs | [ARCHITECTURE.md](ARCHITECTURE.md), [DATA_MODEL.md](DATA_MODEL.md), [TECHNICAL_DECISIONS.md](TECHNICAL_DECISIONS.md) |
| 3 — Deterministic core | Done | Units, schemas, redaction-aware OTLP decoding, correlation, `concurrent-equal-share/v1` allocation with conservation, SCI engine with hashing and Markdown export | Unit + integration tests in `tests/`; deterministic fixtures only |
| 4 — End-to-end integration | Done (local process path) | SQLite storage with migration v1, four working adapters + synthetic generator + three honestly listed planned adapters, import API/CLI, OTLP receiver, instrumented demo service, Collector config, Compose stack, one-shot feeder, served web UI | The complete pipeline was run as **local processes**. Container build/Compose were **not** run (see §5) |
| 5 — UI | Done | React 19 + TypeScript + Vite app in `apps/web`: Overview, Service explorer, Traces, Trace detail, Measurements, SCI workspace, Integrations. "Evidence ledger" design system, local fonts, responsive, reduced-motion, keyboard skip link, axe checks | Lint, typecheck, Vitest, build, `npm audit` and Playwright+axe e2e passed; 22 screenshots in `docs/screenshots/` |
| 6 — Hardening | Done | Threat model, CSP middleware, import size cap, attribute allow-lists and sensitive-key dropping, request-scoped DB access, CSP and import-cap tests, input validation, error paths, UI accessibility test | [SECURITY.md](SECURITY.md), [docs/SECURITY.md](SECURITY.md). CSP applies to everything except `/docs`, `/redoc`, `/openapi.json` |
| 7 — OSS release preparation | Mostly done | README, LICENSE, CONTRIBUTING, CODE_OF_CONDUCT, SECURITY, CHANGELOG, 14 docs, issue/PR templates, Dependabot, CI and release workflows, `.env.example`, clean-wheel install check | **Not verified:** GitHub Actions have not run on GitHub (repository not pushed), and the Docker job (`docker build`) was not run locally. See §6 |

## 3. Commands actually run (final pass)

### Python

| Command | Result |
|---|---|
| `python -m pytest -q --cov=tracecarbon --cov-report=term-missing --cov-fail-under=75` | **139 passed**, 1 warning, **94.81 %** coverage (threshold 75 %) |
| `python -m ruff check packages tests apps/demo-service deploy/demo-measurements` | Clean (`All checks passed!`). CI runs the narrower `ruff check packages tests` |
| `python -m mypy packages/tracecarbon/src` | `Success: no issues found in 21 source files` |
| `python -m pip_audit --skip-editable` | `No known vulnerabilities found`. Note: the first run flagged the venv's bundled `setuptools 65.5.0` (a pre-existing toolchain package, not a project dependency); after upgrading `setuptools` in the local venv the audit was clean |
| `python -m pip wheel . --no-deps` | Built `tracecarbon-0.1.0-py3-none-any.whl` (76 KB); wheel contains every package module (core, adapters, API, CLI, demo) |
| Clean-install check | Installed the wheel with `[api,demo]` extras into a **fresh venv** under the temp directory. `tracecarbon --version` (0.1.0), `demo seed`, `import kepler-prometheus`, `serve` and `GET /api/v1/health` (`status: ok`, 889 spans, 5 observations) all worked |

The single pytest warning is the upstream Starlette/httpx deprecation notice for
`TestClient`; it is not from TraceCarbon code.

### Web UI

Commands run in `apps/web` after the last source edit:

| Command | Result |
|---|---|
| `npm run lint` | exit 0 |
| `npm run typecheck` | exit 0 |
| `npm test -- --run` | **14 passed** (Vitest, jsdom) |
| `npm run build` | `tsc --noEmit && vite build` succeeded |
| `npm audit --audit-level=high` | `found 0 vulnerabilities` |
| `npm run test:e2e` | Passed against a seeded server on `127.0.0.1:8420` using Microsoft Edge (Playwright + axe): *"routes rendered, interactions worked, no console errors, no serious/critical axe violations."* |

The e2e run regenerated all 22 screenshots in `docs/screenshots/` (11 desktop + 11
mobile, including the selected span, measurement detail, SCI incomplete/result states and
Integrations). It was run after reseeding `data/ui-check.db` with the default synthetic
demo, so the SCI history contains only the reports created during that run.

What the e2e script exercises: loading all seven routes at desktop and mobile widths;
filtering/searching traces; selecting a span to reveal its correlation and allocation;
running the allocation policy; opening a measurement detail; submitting an incomplete SCI
request (expects no result and listed missing inputs) and a complete one (expects a
stored report); checking the synthetic banner; failing on console/page errors, unlabelled
controls, or serious/critical axe violations.

### End-to-end local run of the demo service and feeder

Docker was unavailable, so the Compose topology was exercised as **local processes**
(without the Collector, whose binary is not installed on this machine):

1. `tracecarbon serve --db data/ui-check.db --port 8420` (seeded synthetic demo).
2. `python apps/demo-service/app.py` with `OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:8420`,
   `DEMO_CONTAINER_ID=ctr-storefront-01`, `DEMO_HOST_NAME=demo-host`,
   `OTEL_BSP_SCHEDULE_DELAY=1000`.
3. `python deploy/demo-measurements/send_examples.py` with the matching env vars.

Observed on the second (clean) feeder run:

* The demo service emitted real OTLP/HTTP spans with the OpenTelemetry Python SDK 1.46.2.
  `GET /checkout` returned HTTP 200 and `GET /checkout?fail=1` returned HTTP 402; the
  resulting traces showed **5 spans each** (one server span + `validate_cart`,
  `reserve_inventory`, `charge_payment`, `fraud_score`), with 2 error spans on the
  declined payment. FastAPI's own native tracing (0.168+) had to be disabled explicitly
  because it otherwise added `fastapi.*` spans; the first live run exposed this and the
  demo was fixed.
* The feeder reported: example snapshots `inserted=0 duplicates_skipped=...` (already
  present from the first run — idempotency in action), 9 `checkout-demo` traces visible
  in TraceCarbon, 2 current-window synthetic observations inserted, and allocation run
  `alr_e7c02a3791f84243`: 16 of 28 observations allocated, **5,437 spans allocated**,
  47,703.241 J allocated, 53,456.164 J unattributed, conservation ratio 0.4716.
  Most "unattributed" energy comes from the bundled static examples whose fixed
  2026-03-01 windows contain no spans in the live database, plus the deliberately
  uncovered second window — exactly the behaviour the policy documents.
* The feeder's first run had failed with HTTP 422 because the `adapter` form field was not
  sent; that bug was fixed and the rerun passed.

This run wrote to `data/ui-check.db` *before* the database was reseeded for the final UI
e2e run, so the shipped demo database does not contain the feeder's live rows.

## 4. Test coverage summary

| Area | Where | What it covers |
|---|---|---|
| Units, schemas, evidence classes | `tests/` | Unit conversion factors, evidence-class derivation matrix, schema validation, request/response models |
| OTLP decoding and redaction | `tests/` | Protobuf and JSON OTLP traces, hex ID normalisation, allow-list and sensitive-key dropping, truncation, malformed input |
| Correlation | `tests/` | Tier precedence, strict container scoping, host-conflict refusal, ambiguous and unmatched cases |
| Allocation | `tests/` | Half-open windows, uniform power, equal share, overlapping-window skip, stronger-tier precedence, conservation identity, quality cap, determinism, recomputation |
| SCI | `tests/` | Formula, unit normalisation, incomplete inputs with no result, evidence warnings, report hash, Markdown export, API validation |
| Storage and service layer | `tests/` | Migrations, idempotent import, pagination/filter edges, empty database |
| Adapters | `tests/` | CodeCarbon CSV, PowerJoular system/process CSV, Kepler Prometheus deltas and zone selection, generic JSON, synthetic fixture, planned adapters rejected |
| API | `tests/test_api.py` | All `/api/v1/*` routes, 404/413/422 paths, CSP header on API/UI and its absence on `/docs`, import size limit, OTLP endpoint |
| CLI | `tests/test_cli.py` | Seed, import (file and stdin), `TRACECARBON_MAX_IMPORT_BYTES` enforcement (exit 2), correlate, allocate, SCI, status, serve |
| Web unit tests | `apps/web` (Vitest) | Formatting helpers, API client, component behaviour |
| UI e2e | `apps/web/e2e/ui-check.mjs` | Routes, interactions, synthetic labels, console errors, axe accessibility at desktop and mobile widths |

All fixtures are deterministic and synthetic; no test touches live hardware, a grid API
or the network.

## 5. What was not executed

* **`docker build` and `docker compose up`.** The Docker daemon was not running. The
  Dockerfile, `.dockerignore`, Compose file, Collector config, demo-service image and
  feeder were written and statically reviewed; `docker compose config --quiet` succeeds
  (it validates the Compose model without a daemon). CI's `docker` job is configured to
  run `docker build -t tracecarbon:ci .` and `docker compose config --quiet` on
  Ubuntu. Until that job runs once, treat the images as **unverified**.
* **OpenTelemetry Collector forwarding.** The Collector config in
  `deploy/otel/collector.yaml` matches the documented `otlphttp` exporter shape
  (endpoint without `/v1/traces`, appended by the exporter) but no Collector binary was
  available to run it. The demo service sent OTLP/HTTP directly to TraceCarbon's
  `/v1/traces` receiver instead — the same endpoint the Collector forwards to.
* **GitHub Actions.** The repository was local only and not pushed, so `ci.yml` and
  `release.yml` have not run on GitHub. Every command in the CI Python/web jobs was run
  locally (see §3); the Docker job was not.
* **Clean `git clone` path.** There is no remote to clone from. Instead the built wheel
  was installed into a fresh virtualenv (§3), which proves the package is self-contained;
  the web UI requires `npm ci && npm run build` as documented.
* **Non-Edge browsers.** Browser checks ran on Microsoft Edge only.
* **Real hardware or real measurement tools.** No CodeCarbon run, Kepler exporter,
  PowerJoular process, Scaphandre or GMT instance was executed. Adapters were verified
  against format-faithful synthetic files only.

## 6. Definition-of-done checklist (from the build brief)

| Criterion | Status | Notes |
|---|---|---|
| Research documented with primary sources and checked dates | Met | [RESEARCH.md](RESEARCH.md), checked 2026-12-27 |
| Competitor overlap and differentiation documented honestly | Met | [COMPETITOR_ANALYSIS.md](COMPETITOR_ANALYSIS.md), [PRODUCT_DIFFERENTIATION.md](PRODUCT_DIFFERENTIATION.md) |
| Current SCI and OTel specifications verified | Met | SCI v1.1.0 / ISO/IEC 21031:2024 reference / `sci-otel` Pre-Draft status recorded in [STANDARDS_AND_COMPATIBILITY.md](STANDARDS_AND_COMPATIBILITY.md) |
| Local demo startable from a clean checkout with documented commands | Met (with caveat) | Wheel installed in fresh venv and served; full clean `git clone` not possible locally |
| Sample service emits real OpenTelemetry traces | Met | `apps/demo-service` with OTel SDK 1.46.2; real OTLP/HTTP traces observed (5 spans per checkout) |
| Verified measurement source or documented import adapter supplies observations | Met (fixtures only) | Four working adapters, exercised on synthetic snapshots; no live measurement tool was run |
| Trace-to-measurement correlation works on the demo | Met | Seeded demo and live feeder run both correlated spans to container/host-scoped observations |
| At least one allocation policy implemented, explained, tested | Met | `concurrent-equal-share/v1`, with conservation and limitations in [MEASUREMENT_AND_ATTRIBUTION.md](MEASUREMENT_AND_ATTRIBUTION.md) |
| Raw measurements, estimates, allocations, SCI results visibly distinguished | Met | Evidence classes, badges, labels, UI pages, CSV/Markdown exports |
| Provenance, units, source, time window, limitations exposed | Met | On observations, allocations and SCI reports (UI, API, CLI) |
| SCI calculations validate inputs and do not fabricate missing values | Met | Incomplete requests return `result: null` and `missing_inputs` |
| API and UI work end to end | Met | Browser e2e against the served build |
| Unit, integration, UI tests pass | Met | 139 Python, 14 Vitest, e2e passed |
| Security and privacy docs present | Met | [SECURITY.md](../SECURITY.md), [docs/SECURITY.md](SECURITY.md) |
| README and contribution docs usable by a first-time contributor | Met | README rewritten against the real commands; [CONTRIBUTING.md](../CONTRIBUTING.md) |
| CI passes on a clean checkout | **Not verified** | Workflows written; commands run locally; GitHub not run, Docker job not run |

## 7. Known limitations and open risks

1. **Container files unverified at runtime** (see §5). The Dockerfile copies
   `pyproject.toml`, `README.md`, `LICENSE`, `packages/`, and the Node-built `apps/web/dist`;
   the server is started with `--web-dir apps/web/dist`. A first `docker build` could still
   reveal a base-image or dependency-resolution issue (for example FastAPI version drift
   in `apps/demo-service/requirements.txt`, where `fastapi>=0.168` is required for the
   `telemetry={"tracing": False}` switch).
2. **Demo-service version pin.** The `telemetry` argument is a FastAPI 0.168+ feature. The
   requirements file pins the lower bound; the local run used FastAPI 0.168.5.
3. **No authentication/TLS.** Local-first by design; exposing the API requires an
   authenticating reverse proxy. `/docs`, `/redoc` and `/openapi.json` are exempt from CSP.
4. **CSP allows inline styles.** Required by the current React inline `style` usage.
5. **Correlation and allocation are energy/time models over trace timing and resource
   identity.** They do not measure per-span hardware energy; GPU, memory, embodied hardware
   and network energy are not modelled. Embodied carbon enters only through explicit SCI
   inputs (`M`).
6. **`generic-json` and SCI inputs trust declarations.** TraceCarbon validates shape and
   labels; it cannot verify that a declared method or evidence class is truthful.
7. **Example timestamps are fixed at 2026-03-01.** Static example snapshots only correlate
   with traces from that window; the live Compose feeder adds a current-window synthetic
   observation to demonstrate coverage. This is intended and documented.
8. **Kepler adapter uses Prometheus text snapshots**, not a live Prometheus/Kepler query;
   Scaphandre, Green Metrics Tool and Spanergy adapters are listed as `planned` with no
   parser.
9. **GSF SCI-for-OpenTelemetry semantic conventions are Pre-Draft** and were deliberately
   not adopted as a wire contract (ADR-012); adopting them later may change attribute names.
10. **SQLite single-writer.** Suitable for local and small-team ledgers; concurrent writers
    are serialised by SQLite and WAL settings.
11. **Windows console encoding.** Some UTF-8 symbols can render oddly in legacy PowerShell
    consoles; files themselves are UTF-8.

## 8. Roadmap (based on validated gaps)

* **Next (v0.1.x):** run the Docker build and Compose stack in CI or locally; add a
  Scaphandre Prometheus adapter (scrape endpoint + text snapshot); add a Kepler HTTP
  snapshot fetcher; expand e2e coverage to Firefox/Chromium via Playwright's own browsers.
* **Then (v0.2):** pluggable allocation policies (e.g. CPU-time weighted share) behind the
  same conservation checks; multi-window allocation summaries per service; optional
  token/auth for the API; CSV export of observations and allocations.
* **Later:** adopt GSF SCI-for-OTel conventions if and when they reach a stable status;
  support Collector-side sampling/provenance notes; retention/compaction tooling for
  large SQLite ledgers.

## 9. Next concrete task

Run the CI workflow on a pushed repository (or `docker build -t tracecarbon:ci .` and
`docker compose up --build` on a machine with a running daemon) and record the outcome
here. If the image build exposes issues, fix them and update the Docker section of
[DEVELOPMENT.md](DEVELOPMENT.md) and [README.md](../README.md).
