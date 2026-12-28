# Development Guide

## Prerequisites

| Tool | Version used while building | Notes |
|---|---|---|
| Python | 3.11.9 | `requires-python >= 3.11`; 3.12 is in CI |
| Node.js / npm | 26.13.0 / 12.2.2 locally; CI uses Node 22 | Needed only to build/test `apps/web` |
| Git | any recent | Repository is not initialised by the build scripts |
| Docker (optional) | CLI present, daemon may not be running | Needed only for container build/Compose |
| Browser (optional) | Edge/Chrome installed | Used by Playwright UI checks |

No live hardware, no grid API and no network access are required for the test suite.

## First-time setup (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[api,demo,dev]"
Copy-Item .env.example .env   # optional; see environment variables below
```

The editable install needs `README.md` to exist (Hatchling reads it).

## Everyday commands

| Task | Command |
|---|---|
| Run all Python tests | `.\.venv\Scripts\python.exe -m pytest -q` |
| Run with coverage | `.\.venv\Scripts\python.exe -m pytest --cov=tracecarbon --cov-report=term-missing` |
| Lint | `.\.venv\Scripts\python.exe -m ruff check packages tests apps/demo-service deploy/demo-measurements` |
| Format check | `.\.venv\Scripts\python.exe -m ruff format --check packages tests apps/demo-service deploy/demo-measurements` |
| Type check | `.\.venv\Scripts\python.exe -m mypy packages/tracecarbon/src` |
| Run API + UI | `.\.venv\Scripts\tracecarbon.exe serve --db data/tracecarbon.db` |
| Seed synthetic demo | `.\.venv\Scripts\tracecarbon.exe demo seed --db data/tracecarbon.db --reset` |
| List adapters | `.\.venv\Scripts\tracecarbon.exe adapters` |
| Storage status | `.\.venv\Scripts\tracecarbon.exe status --db data/tracecarbon.db` |

`ruff format --check` is enforced in CI over the same paths as `ruff check`. Run
`.\.venv\Scripts\python.exe -m ruff format <paths>` before opening a pull request.

## Web UI (`apps/web`)

```powershell
cd apps/web
npm install
npm run dev        # Vite dev server on 5173, proxies /api and /v1 to 127.0.0.1:8420
npm run lint
npm test -- --run  # Vitest + Testing Library
npm run build      # writes apps/web/dist, served by tracecarbon serve
```

During development run the API in one terminal:

```powershell
.\.venv\Scripts\tracecarbon.exe demo seed --db data/tracecarbon.db --reset
.\.venv\Scripts\tracecarbon.exe serve --db data/tracecarbon.db
```

and the Vite dev server in another. The production bundle is served at `/` by FastAPI.

## Browser/UI checks

Playwright is installed as a dev dependency of `apps/web` and uses the local Edge or
Chrome executable (no browser download needed). The scripted check:

```powershell
cd apps/web
npm run test:e2e
```

It expects a server at `TRACECARBON_BASE_URL` (default `http://127.0.0.1:8420`) seeded
with the synthetic demo, visits all seven routes (six sections; traces and trace detail are
separate routes) at desktop and mobile widths, fails on console errors or unlabelled
controls, checks the synthetic banner and saves screenshots to `docs/screenshots/`. See
[PROJECT_STATUS.md](PROJECT_STATUS.md) for what was actually run during this build.

## Environment variables

| Variable | Default | Effect |
|---|---|---|
| `TRACECARBON_DB` | `data/tracecarbon.db` | SQLite path used by `create_app` / `tracecarbon serve` (the `--db` flag on the CLI takes precedence when passed) |
| `TRACECARBON_STORE_ALL_ATTRIBUTES` | unset | `1`/`true`/`yes` stores non-sensitive span and resource attributes beyond the allow-lists. Sensitive key patterns are still dropped. |
| `TRACECARBON_REDACT_PATTERNS` | unset | Comma-separated literal, case-insensitive key substrings to drop from span and resource attributes (escaped, never treated as regex). Applied in addition to built-in patterns. |
| `TRACECARBON_EXTRA_SPAN_ATTRIBUTES` | unset | Comma-separated extra span attribute keys to keep beyond the built-in allow-list (lower-cased). Resource attributes are not extended. |
| `TRACECARBON_MAX_IMPORT_BYTES` | `26214400` (25 MiB) | Maximum measurement snapshot size accepted by the API and the CLI `import` command |

An `.env.example` documents these values; nothing loads `.env` automatically except your
shell or process manager.

## Repository layout

```
packages/tracecarbon/src/tracecarbon/   Python package (core, adapters, API, CLI)
tests/                                  pytest suite (145 tests at the v0.1.0 build)
apps/web/                               React + TypeScript + Vite UI and its tests
apps/demo-service/                      Instrumented FastAPI service exporting OTLP/HTTP
deploy/otel/collector.yaml              Example OpenTelemetry Collector config
examples/                               Synthetic fixture files for imports, OTLP JSON, SCI requests
docs/                                   Research, architecture, methodology, security, status
.github/                                Issue/PR templates, CI, release workflow, Dependabot
Dockerfile, docker-compose.yml          Container build and local stack
screenshots/                            Working screenshots (docs/screenshots holds curated ones)
```

## CI

`.github/workflows/ci.yml` runs on pushes to `main` and pull requests:

* **python** matrix (Ubuntu/Windows × Python 3.11/3.12): install extras, `ruff check`,
  `ruff format --check`, `mypy`, `pytest` with coverage threshold 75 %,
  `pip-audit --skip-editable`.
* **web**: `npm ci`, lint, Vitest, build, `npm audit --audit-level=high`, upload dist.
* **docker**: `docker build -t tracecarbon:ci .`, a Trivy image scan failing on fixable
  HIGH/CRITICAL OS or library vulnerabilities (`aquasecurity/trivy-action@v0.36.0`), and
  `docker compose config --quiet`.
* **dependency-review** on pull requests.

`.github/workflows/release.yml` runs on `v*.*.*` tags: builds sdist/wheel, builds the web
bundle, and creates a draft GitHub release with generated notes and `CHANGELOG.md` body.

## Docker and Compose

Docker was **not running** on the machine where the initial version was built, so the
image and Compose stack were reviewed statically and are validated first in CI. If you
have Docker running:

```powershell
docker compose up --build
```

That starts the OTel Collector, TraceCarbon, the instrumented demo service and a small
synthetic measurement exporter that posts fixture snapshots via the API. Details are in
[EXAMPLES.md](EXAMPLES.md).

## Adding features

See [CONTRIBUTING.md](../CONTRIBUTING.md) for the adopter checklist, the honesty rules
and how to add a measurement adapter. Changes to `concurrent-equal-share/v1` require a new
policy id and conservation tests. Changes to the SCI arithmetic require new tests for
units, missing-input behaviour and hash stability.

## Release checklist

1. Update `CHANGELOG.md`, `packages/tracecarbon/src/tracecarbon/__init__.py` (`__version__`)
   and `apps/web/package.json` version together.
2. Run Python and web checks; run the browser check against a freshly built UI.
3. Re-tag and push `vX.Y.Z`; the release workflow creates a draft release for review.
4. Update `docs/PROJECT_STATUS.md` with anything that changed in what is verified.
