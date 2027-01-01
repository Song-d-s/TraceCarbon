# Security Policy

## Supported versions

TraceCarbon is pre-1.0; security fixes target the latest published release and `main`.

## Threat model in one paragraph

TraceCarbon is a **local-first** tool: it stores OpenTelemetry spans, measurement records,
allocations and SCI reports in a SQLite file under the operator's control. By default the
API binds to `127.0.0.1` and has no authentication, so the default deployment assumes a
single trusted operator machine or a trusted private network. An optional shared bearer
token (`TRACECARBON_API_TOKEN`) can protect `/api/*` and `/v1/*`; it is a gate, not a user
system. The OTLP receiver and the file-import endpoint accept untrusted input by nature
and are written defensively (validated schemas, bounded sizes, request-scoped database
handles).

## What TraceCarbon does to reduce risk

* **No secrets in telemetry.** Span attributes are allow-listed by default; resource
  attributes are restricted to identity keys plus SDK provenance. Values whose key looks
  sensitive (`password`, `secret`, `token`, `authorization`, `cookie`, `api_key`,
  `session_id`, `email`, …) are dropped even when `store_all_attributes` is enabled.
  String values are truncated to 512 characters. This is defence in depth, not a guarantee
  that no personal data ever reaches you — configure your SDKs/Collector accordingly.
* **No remote code or unsolicited network egress.** Import adapters parse text only. SCI
  calculations use explicit inputs; no grid API is called and no measured or estimated
  value is fetched automatically. The only outbound clients are the explicitly invoked
  Kepler and Scaphandre fetchers (`tracecarbon fetch kepler` / `POST /api/v1/fetch/kepler`
  and `tracecarbon fetch scaphandre` / `POST /api/v1/fetch/scaphandre`): each sends one
  HTTP GET for one metric to the operator-supplied Prometheus-compatible URL, with no
  redirects, no URL credentials, a bounded timeout and a response size cap. Nothing runs on
  a timer or at startup.
* **Bounded inputs.** Imported files are capped by `TRACECARBON_MAX_IMPORT_BYTES` (default
  25 MB) in both the API and the CLI. OTLP request bodies at `POST /v1/traces` are capped
  by `TRACECARBON_MAX_OTLP_BYTES` (default 25 MiB, applied to both the raw body and the
  gzip-decoded payload). API list endpoints cap `limit` (1–200).
* **Parameterised SQL.** All database access uses bound parameters; dynamic column names
  come from fixed allow-lists in code.
* **Browser hardening.** Responses set `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, a restrictive
  `Content-Security-Policy` and `Cache-Control: no-store`. The API is CORS-closed by
  default.
* **No HTML injection of telemetry.** The web UI renders span names, attributes and notes as
  text, never as HTML.
* **Optional API token.** Set `TRACECARBON_API_TOKEN` (or pass `api_token=` to
  `create_app`) to require `Authorization: Bearer <token>` on every `/api/*` and `/v1/*`
  request, including the health check, OTLP receiver and Kepler and Scaphandre fetch
  routes. Tokens must
  be printable ASCII without whitespace and at least 16 characters; malformed values fail
  startup. Comparison uses `hmac.compare_digest`, failures return `401` without reading
  the body, and `/docs`, `/redoc`, `/openapi.json` and the static UI files stay public.
  The Compose feeder, Collector and health checks forward the variable.
* **Dependencies.** `pip-audit` and `npm audit` run in CI.

## Known limitations

* **No per-user authentication, authorisation or audit trail.** Authentication is off by
  default; when enabled it is one shared bearer token with no roles, expiry, revocation
  list or read/write separation. Anyone with the token can read all data, post spans,
  import files and call the fetch route. Keep the token secret, rotate it by restarting
  with a new value, and use an authenticating reverse proxy plus TLS if you expose
  TraceCarbon beyond localhost.
* **Bundled UI token is a shared browser credential.** Static UI files and `/docs` stay
  public. The UI asks for the token in its sidebar and keeps it in memory mirrored to
  `sessionStorage` for that tab only, sending it as `Authorization: Bearer`; a `401` shows
  an authentication prompt. Any script running in that page (or a malicious browser
  extension) could read the token, and closing the tab or pressing **Forget** is the only
  browser-side cleanup. Use a proxy or keep the default unauthenticated local mode when
  that is not acceptable.
* **No TLS.** Terminate TLS in front of the API if traffic leaves the host.
* **OTLP receiver accepts any well-formed span.** When the token is enabled it requires
  the bearer header, but it still does not verify which SDK or sender produced a span.
* **Fetch route has no private-address blocking.** Callers need the API token when auth is
  enabled, but anyone who can reach `POST /api/v1/fetch/kepler` or
  `POST /api/v1/fetch/scaphandre` (or who has the token) can make TraceCarbon request an
  arbitrary `http`/`https` URL (SSRF risk). Keep the default `127.0.0.1` bind and restrict
  the fetch routes at a proxy or network layer before exposing the API; see
  [docs/SECURITY.md](docs/SECURITY.md).
* **SQLite file is unencrypted** at rest; protect it with filesystem permissions.
* **Redaction is heuristic.** A key name that does not match the patterns and is on the
  allow-list could still contain sensitive data; review your telemetry. Extra key
  substrings can be redacted with `TRACECARBON_REDACT_PATTERNS` and extra span keys kept
  with `TRACECARBON_EXTRA_SPAN_ATTRIBUTES`.
* **No automatic data retention or delete API.** The SQLite file grows until the operator
  removes it; see *Data retention and deletion* in [docs/SECURITY.md](docs/SECURITY.md).
* **Measurement agents need more privilege than TraceCarbon.** Kepler (eBPF DaemonSet),
  Scaphandre and PowerJoular (powercap/RAPL, `/proc`) are separate programs with their own
  permissions; see *Measurement agents: permissions and least privilege* in
  [docs/SECURITY.md](docs/SECURITY.md).

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private **Report a vulnerability**
(Security → Advisories) for this repository, including:

* affected version/commit,
* reproduction steps or a proof of concept,
* impact assessment,
* any suggested fix.

You can expect an acknowledgement within a few days and a coordinated fix and disclosure.
