# Security and Privacy Notes

See [SECURITY.md](../SECURITY.md) for the policy, supported versions, known limitations
and how to report a vulnerability privately. This document records the implementation
details behind those statements and the reasoning for the alpha threat model.

## Threat model

| Asset | Risk | Mitigation in v0.1.0 |
|---|---|---|
| Span attributes may contain secrets or personal data | Stored in SQLite and rendered in UI | Allow-list by key for span and resource attributes; sensitive-key patterns always dropped; strings truncated to 512 chars; UI renders as text only |
| API reachable from other machines | No authentication | Default bind `127.0.0.1`; documented need for authenticating reverse proxy if exposed |
| Malicious import file / OTLP body | Parser crash, memory exhaustion | Pure parsers with explicit validation; 25 MB import cap; FastAPI/Pydantic request validation; malformed OTLP → HTTP 400 |
| SQL injection | Dynamic queries | All values bound as parameters; dynamic SQL fragments are fixed strings; column allow-lists only |
| Cross-site scripting | Telemetry rendered in browser | React escapes text; no `dangerouslySetInnerHTML`; strict CSP on API and bundled-UI responses; `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` |
| Supply chain | Vulnerable Python/npm packages | Pinned ranges, lockfile for web, `pip-audit` and `npm audit` in CI, Dependabot, dependency review action |
| Data exfiltration | Tool phones home | The package's only outbound client is the opt-in Kepler fetcher (`fetch.py`, CLI `fetch kepler`, `POST /api/v1/fetch/kepler`), which sends one GET to the operator-supplied Prometheus URL when invoked. Nothing runs on a timer, on startup or during other routes. The UI loads no external fonts, scripts or analytics |
| Server-side request forgery (SSRF) | Calling the fetch route with an attacker-chosen URL | Fetch is an explicit route, not triggered by imported data or by spans; the API has no auth, so restrict `POST /api/v1/fetch/kepler` at the proxy/network layer for shared deployments and keep the default `127.0.0.1` bind. Only `http`/`https` URLs without credentials, query strings or fragments are accepted; redirects are refused; timeout (default 10 s, max 60 s) and response size (`TRACECARBON_MAX_IMPORT_BYTES`, default 25 MiB) are bounded. Private/loopback addresses are deliberately **not** blocked because a local Prometheus is the normal target; do not expose the fetch route to untrusted callers |

## Attribute redaction

Implemented in `tracecarbon.otlp.RedactionPolicy`.

**Span attributes.** Only keys in `DEFAULT_SPAN_ATTRIBUTE_ALLOWLIST` are stored by
default. The list covers HTTP method/route/status/URL scheme/path/host, RPC system/
service/method, DB system/operation/collection, messaging system/destination/operation,
code function/namespace, error and exception types, `peer.service`, plus TraceCarbon
demo hints (`tracecarbon.cpu_time_ms`, `tracecarbon.workload`). Set
`TRACECARBON_STORE_ALL_ATTRIBUTES=true` (or pass `store_all_attributes=True`) to keep
other non-sensitive keys.

**Resource attributes.** Only keys in `DEFAULT_RESOURCE_ATTRIBUTE_ALLOWLIST` are stored by
default: the mapped identity attributes (`service.*`, `host.*`, `container.*`, `k8s.*`,
`process.*`, `cloud.*`, `deployment.environment.name`), `telemetry.sdk.*`,
`telemetry.auto.version` and `demo.data` (demo marker).

**Always dropped.** Regardless of allow-list mode, keys matching sensitive patterns are
removed: password/passwd, secret, token, api_key, authorization, cookie, session id,
credit card, ssn, email, `set-cookie`, private key. Keys are lower-cased and checked for these
substrings. This is defence in depth, not a guarantee: configure SDK processors/Collector
redaction as well.

**Operator configuration** (`create_app` arguments or environment variables, read at startup):

| Setting | Effect |
|---|---|
| `TRACECARBON_STORE_ALL_ATTRIBUTES=true` | Store non-sensitive attributes beyond the allow-lists. Alias: `store_all_attributes=True`. Built-in and extra sensitive patterns still drop keys. Note: this stores all *resource* attributes too, not only span attributes. |
| `TRACECARBON_REDACT_PATTERNS=a,b` | Extra literal, case-insensitive key substrings to drop (escaped before matching; never interpreted as regex). Alias: `extra_sensitive_patterns=[...]`. |
| `TRACECARBON_EXTRA_SPAN_ATTRIBUTES=key1,key2` | Extra **span** attribute keys to keep beyond the default allow-list (lower-cased). Alias: `extra_span_attributes=[...]`. |

Changes require a restart of the API process. Existing rows are not retroactively
redacted by these settings; see "Data retention and deletion".

**Value hygiene.** Strings longer than 512 characters are cut and suffixed
`…[truncated]`. Nested maps/lists are cleaned recursively (depth-limited). Non-finite
numbers are not expected from protobuf and are rejected by JSON parsing.

**Trace/span ids.** OTLP/HTTP JSON commonly sends hex ids; protobuf JSON normally uses
base64. `normalise_json_ids` accepts 32-hex trace ids and 16-hex span/parent ids and
converts them to raw bytes before protobuf JSON parsing, so both encodings work.

## API hardening

* `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
  `X-Frame-Options: DENY` on all responses.
* `Cache-Control: no-store` on `/api/*` and `/v1/*` responses.
* Strict CSP on every response except Swagger/ReDoc (`/docs`, `/redoc`, `/openapi.json`,
  which load assets from a CDN):
  `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`.
  Fonts are bundled as local asset files (no data: font inlining), inline styles are allowed
  for React `style` attributes, and inline scripts are not allowed.
* No CORS middleware is added: browser calls from another origin are blocked by default.
* Import size cap: `TRACECARBON_MAX_IMPORT_BYTES` (default 25 MiB) enforced by the API
  multipart handler and by the CLI before reading a file.
* OTLP body cap: `TRACECARBON_MAX_OTLP_BYTES` (default 25 MiB) bounds both the raw request
  and its gzip-decoded payload at `POST /v1/traces`; gzip is decompressed incrementally up
  to the cap (oversized or corrupt gzip returns 400), unsupported encodings return 400 and
  oversized bodies 413. The body is still read in memory after that bound; put a
  request-size limit on any proxy in front of TraceCarbon for public exposure.
* List endpoints cap `limit` at 200; search strings cap at 120 characters and escape LIKE
  metacharacters.
* Outbound fetch (`POST /api/v1/fetch/kepler`, `tracecarbon fetch kepler`): one `GET` to a
  validated `http`/`https` URL (no credentials in the URL, no query string or fragment on
  the base, no redirects followed), HTTP timeout bounded to 60 s, response body capped at
  `TRACECARBON_MAX_IMPORT_BYTES` (checked via `Content-Length` and while reading), JSON
  parsed in memory and validated as a Prometheus matrix before anything is stored. Error
  messages from upstream include at most a 300-character body snippet. The request URL,
  PromQL, range and step are stored as provenance on each imported observation (the URL is
  stored without credentials, which are refused).

## Known gaps (deliberate for alpha)

* No authentication, authorisation, multi-tenancy or audit log of who read what.
* No TLS.
* SQLite file is not encrypted at rest.
* No rate limiting (the API is intended for local/trusted-network use).
* OTLP receiver does not authenticate senders.
* The fetch route does not authenticate callers and does not block private/loopback/link-local
  target addresses (SSRF boundary); it is intended for local/trusted-network use only.
* Redaction is heuristic on key names; values inside allow-listed keys are not inspected.
* CSP `style-src` allows `'unsafe-inline'` because the React UI uses inline style
  attributes. Swagger/ReDoc under `/docs` and `/redoc` are exempt from CSP and should be
  disabled or protected by a proxy if the API is exposed beyond localhost.

## Data retention and deletion

TraceCarbon v0.1.0 has **no automatic retention limit, pruning job or delete endpoint**.
Every accepted span, imported observation, allocation run and SCI report stays in the
SQLite database until the operator removes it. There is no "delete one trace" API.

What the operator can do, in order of preference:

1. **Start clean.** Use a dedicated database file per environment (`--db` /
   `TRACECARBON_DB`), and treat it as the unit of retention. To discard all data, stop the
   server and delete the database file plus its WAL/SHM sidecars (`tracecarbon.db`,
   `tracecarbon.db-wal`, `tracecarbon.db-shm`). Re-running `tracecarbon serve` recreates an
   empty schema; `tracecarbon demo seed` repopulates synthetic demo data.
2. **Delete selectively with SQLite tools** while the server is stopped (schema in
   [DATA_MODEL.md](DATA_MODEL.md)). Example: remove spans older than a date —
   `sqlite3 data/tracecarbon.db "DELETE FROM spans WHERE start_time < '2026-01-01T00:00:00';"`,
   then `VACUUM;` if the freed space must be returned to disk. Deleted rows are not
   recovered; derived values (correlation, allocations, SCI reports) are recomputed or
   remain as previously recorded snapshots.
3. **Back up** by copying the stopped database file (or use `sqlite3 ... ".backup"`).

Notes:

* SQLite `DELETE` does not overwrite freed pages; use `PRAGMA secure_delete = ON` or
  `VACUUM` on a copy if physical removal matters for sensitive data.
* Backups, copies and Docker volumes inherit the same data and the same obligations
  under GDPR/CCPA or internal policy.
* Retroactive redaction of already-stored rows is a manual `UPDATE`/re-import on your
  side; the startup redaction settings only apply to newly ingested data.
* Container users: the Compose stack mounts a named volume; delete the volume (for example
  `docker compose down -v`) to remove all stored data.

## Measurement agents: permissions and least privilege

TraceCarbon itself needs only a writable SQLite path. The agents that **produce** the
measurements it imports often need more. TraceCarbon never starts these agents and does
not recommend running any of them privileged without the following controls.

| Source | What it needs | Why | Least-privilege guidance |
|---|---|---|---|
| Kepler | A privileged DaemonSet on each node (Linux, eBPF, typically mounted `/sys/fs/cgroup`, `/proc`, and host paths) plus readable power meters. | eBPF programs observe container CPU scheduling; energy is derived from hardware meters. | Run only on nodes that have usable meters; scope the DaemonSet with a `nodeSelector`; keep RBAC read-only and namespace-scoped; do not grant `hostPID`/`hostNetwork` unless the deployment requires it. It will not work on most VMs or non-Linux hosts. |
| Scaphandre | Linux; read access to powercap/RAPL (`/sys/class/powercap`) or MSR devices, and `/proc` for process attribution. | Reads hardware energy counters. | Prefer a read-only bind mount of `/sys/class/powercap`; avoid full `--privileged` containers; run as a dedicated user or sidecar per host. The Prometheus exporter emits full `cmdline` labels and container labels; TraceCarbon stores `cmdline` and credential-like label values as `[redacted]` and keeps `exe`/`pid`, so prefer limiting scrape access and avoid passing secrets in process arguments. Import only timestamped snapshots (raw `/metrics` is refused). |
| PowerJoular | Linux with readable RAPL/powercap or supported OS interfaces; root is commonly needed for `/proc` and powercap access. | Samples platform/process power. | Run as root only where required, write CSV to a restricted directory, and import on the operator's schedule; do not expose the agent port remotely. |
| CodeCarbon | No elevation normally; reads CPU/GPU counters or falls back to models. | Best-effort estimation inside the process. | Run inside the application process or environment; it is an estimator and should be labelled `estimated`. |
| File imports in general | Read access to the exported file; write access to the database is via the TraceCarbon process only. | Adapters parse text; no code from the file is executed. | Keep exports on a path only the collector and TraceCarbon can read; check file provenance; imports are size-capped by `TRACECARBON_MAX_IMPORT_BYTES`. |

For the Kepler fetcher, use a Prometheus/Thanos/VictoriaMetrics endpoint that is reachable
from the TraceCarbon host but not exposed publicly, and preferably a read-only or scoped
datasource account if your Prometheus front end supports one; the fetcher itself needs no
credentials and refuses URLs that embed them. Prometheus scrapes of Kepler may contain
`pod_id` and `container_id` labels, which are stored in `raw_reference.extra.labels`; keep
the Prometheus datasource access restricted accordingly.

General rules: the TraceCarbon API has no authentication, so agents should post OTLP to a
local Collector (see `deploy/otel/collector.yaml` and [DEVELOPMENT.md](DEVELOPMENT.md)) rather
than exposing TraceCarbon directly; never mount Docker's socket or host root filesystem
into TraceCarbon; rotate measurement credentials outside TraceCarbon. The Compose
Collector forwards to TraceCarbon over the private Compose network, not through a public
port.

## Dependency and release hygiene

* Python dependencies limited to pydantic, opentelemetry-proto, protobuf (plus FastAPI,
  uvicorn, python-multipart in the `api` extra).
* Node dependencies for the UI are build-time only; the production bundle is static.
* CI runs `pip-audit --skip-editable`, `npm audit --audit-level=high`, dependency review
  on PRs and Dependabot updates.
* Release workflow builds Python sdist/wheel and the web bundle on version tags and
  creates a draft GitHub release; it does not publish to PyPI or npm automatically.
