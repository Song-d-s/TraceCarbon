# Skills and Tooling

This file records which skills and tools were actually available and used for this
repository, so future contributors can reproduce the working method (and so nothing is
claimed that was not done).

Checked 2026-12-27.

## Skills inspected and used

| Skill | Location | Read? | Used for |
|---|---|---|---|
| `ui-ux-pro-max` | `~/.claude/skills/ui-ux-pro-max/SKILL.md` | Yes | Generated the initial TraceCarbon design-system recommendation (`--design-system --variance 3 --motion 2 --density 8`): App Shell dark energy dashboard, palette, typography pairing (JetBrains Mono numeric + IBM Plex Sans), baseline UX checklist (SVG icons, 44 px targets, 4.5:1 contrast, focus states, reduced motion, breakpoints 375/768/1024/1440). |
| `no-ai-design-slop` | `~/.claude/skills/no-ai-design-slop/SKILL.md` | Yes | Review checklist for generic AI-design patterns; used to push the result away from a generic blue/purple gradient dashboard toward an "evidence ledger" identity. |

## Skills that were *not* installed locally (substitutes used)

Many catalogue skills referenced by the prompt were **not present** under `~/.claude/skills`.
They were not simulated or claimed as used; equivalent discipline was applied directly.

| Skill name from catalogue | Available locally? | Substitute / practice applied |
|---|---|---|
| `frontend-ui-engineering` | No | Hand-built React + TypeScript + CSS with semantic landmarks, keyboard access, focus-visible styles, reduced-motion media query and automated accessibility checks. |
| `api-and-interface-design` | No | Versioned routes (`/api/v1`), Pydantic request/response models, OpenAPI via FastAPI, explicit error semantics, listed in [ARCHITECTURE.md](ARCHITECTURE.md). |
| `test-driven-development` | No | Deterministic pytest suite written against fixtures for units, schemas, OTLP, correlation, allocation, SCI, adapters, storage, demo, API, CLI; browser tests for UI. |
| `security-and-hardening` | No | Redaction policy, allow-lists, body size caps, security headers, parameterised SQL, threat notes in [SECURITY.md](SECURITY.md). |
| `documentation-and-adrs` | No | ADR-style entries in [TECHNICAL_DECISIONS.md](TECHNICAL_DECISIONS.md) plus the `docs/` set you are reading. |
| `ci-cd-and-automation` | No | `.github/workflows/ci.yml` and `release.yml`, Dependabot config, `pip-audit` and `npm audit` steps. |
| `design` / `banner-design` / `slides` | No | Not used; no logo or banner assets were generated. |
| `graphify` | Not used | The project was small enough to navigate directly. |

## Tooling actually executed

| Tool | Version / detail | Purpose |
|---|---|---|
| Python | 3.11.9 in `.venv` | Runtime. |
| Node.js / npm | v26.13.0 / 12.2.2 | Web UI build and tests. |
| pytest | dev extra | Core, API, CLI and demo tests (`145` at last check; see [PROJECT_STATUS.md](PROJECT_STATUS.md)). |
| ruff | dev extra | Lint (`E,F,I,B,UP,SIM`, with `B008`, `E501`, `UP042` ignored and documented in `pyproject.toml`) and formatting; `ruff format --check` is a CI gate. |
| mypy | dev extra | Strict-ish typing of `packages/tracecarbon/src` (clean at last check). |
| Hatchling | build backend | Packaging; `README.md` must exist for editable install/build. |
| FastAPI `TestClient` | api extra + httpx | In-process API tests. |
| Vite + React + TypeScript | web | `apps/web`. |
| Vitest + Testing Library | web | Component tests. |
| Playwright | UI check harness | Headless Edge/Chrome against the running app, screenshots and axe-core accessibility scan. |
| Docker CLI / Compose | present; daemon was not running during the initial build, but was started via Docker Desktop on 2026-12-29 | `docker build`, Trivy image scan and `docker compose up` were then executed for real and passed; see [PROJECT_STATUS.md](PROJECT_STATUS.md). |
| Git | not initialised at start | Repository was not a git repo when work began; initialisation is performed separately. |

## Web research method

* Official specification page for SCI (`sci.greensoftware.foundation`).
* GSF tool/assembly pages for SCI for OpenTelemetry plus the CNCF blog post (2026-10-15).
* GitHub repository pages/API snapshots for pinned release versions and licences of
  CodeCarbon, Kepler, Scaphandre, Green Metrics Tool and PowerJoular.
* Raw GitHub documentation files for CSV/Prometheus output formats when rendered docs URLs
  returned 404.
* arXiv record for Spanergy (CCGrid 2026), plus one unrelated paper that was not inspected.

Nothing in this repository was benchmarked against a live cluster, a real RAPL counter, a
real grid intensity feed, or an SCI-for-OTel draft implementation.
