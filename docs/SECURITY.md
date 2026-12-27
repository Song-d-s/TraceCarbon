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
| Data exfiltration | Tool phones home | No outbound network code in the package; UI loads no external fonts, scripts or analytics |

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
removed: password/passwd, secret, token, api key, authorization, cookie, session id,
credit card, email, `set-cookie`, private key. Keys are lower-cased and checked for these
substrings. This is defence in depth, not a guarantee: configure SDK processors/Collector
redaction as well.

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
* Request body for OTLP is read in memory; put a request-size limit on any proxy in front
  of TraceCarbon for public exposure.
* List endpoints cap `limit` at 200; search strings cap at 120 characters and escape LIKE
  metacharacters.

## Known gaps (deliberate for alpha)

* No authentication, authorisation, multi-tenancy or audit log of who read what.
* No TLS.
* SQLite file is not encrypted at rest.
* No rate limiting (the API is intended for local/trusted-network use).
* OTLP receiver does not authenticate senders.
* Redaction is heuristic on key names; values inside allow-listed keys are not inspected.
* CSP `style-src` allows `'unsafe-inline'` because the React UI uses inline style
  attributes. Swagger/ReDoc under `/docs` and `/redoc` are exempt from CSP and should be
  disabled or protected by a proxy if the API is exposed beyond localhost.

## Dependency and release hygiene

* Python dependencies limited to pydantic, opentelemetry-proto, protobuf (plus FastAPI,
  uvicorn, python-multipart in the `api` extra).
* Node dependencies for the UI are build-time only; the production bundle is static.
* CI runs `pip-audit --skip-editable`, `npm audit --audit-level=high`, dependency review
  on PRs and Dependabot updates.
* Release workflow builds Python sdist/wheel and the web bundle on version tags and
  creates a draft GitHub release; it does not publish to PyPI or npm automatically.
