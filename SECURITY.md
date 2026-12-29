# Security Policy

## Supported versions

TraceCarbon is pre-1.0; only the latest `main` is supported with security fixes.

## Threat model in one paragraph

TraceCarbon is a **local-first** tool: it stores OpenTelemetry spans, measurement records,
allocations and SCI reports in a SQLite file under the operator's control. By default the
API binds to `127.0.0.1` and has no authentication, so the default deployment assumes a
single trusted operator machine or a trusted private network. The OTLP receiver and the
file-import endpoint accept untrusted input by nature and are written defensively
(validated schemas, bounded sizes, request-scoped database handles).

## What TraceCarbon does to reduce risk

* **No secrets in telemetry.** Span attributes are allow-listed by default; resource
  attributes are restricted to identity keys plus SDK provenance. Values whose key looks
  sensitive (`password`, `secret`, `token`, `authorization`, `cookie`, `api_key`,
  `session_id`, `email`, …) are dropped even when `store_all_attributes` is enabled.
  String values are truncated to 512 characters. This is defence in depth, not a guarantee
  that no personal data ever reaches you — configure your SDKs/Collector accordingly.
* **No remote code or unsolicited network egress.** Import adapters parse text only. SCI
  calculations use explicit inputs; no grid API is called and no measured or estimated
  value is fetched automatically. The only outbound client is the explicitly invoked Kepler
  fetcher (`tracecarbon fetch kepler` / `POST /api/v1/fetch/kepler`): one HTTP GET to the
  operator-supplied Prometheus-compatible URL, with no redirects, no URL credentials, a
  bounded timeout and a response size cap. Nothing runs on a timer or at startup.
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
* **Dependencies.** `pip-audit` and `npm audit` run in CI.

## Known limitations

* **No authentication or authorisation.** Anyone who can reach the API can read all data,
  post spans and import files. If you expose TraceCarbon beyond localhost, put it behind an
  authenticating reverse proxy or private network.
* **No TLS.** Terminate TLS in front of the API if traffic leaves the host.
* **OTLP receiver accepts any well-formed span.** It does not verify the sender.
* **Fetch route has no caller authentication or private-address blocking.** Anyone who can
  reach `POST /api/v1/fetch/kepler` can make TraceCarbon request an arbitrary `http`/`https`
  URL (SSRF risk). Keep the default `127.0.0.1` bind and restrict the route at a proxy or
  network layer before exposing the API; see [docs/SECURITY.md](docs/SECURITY.md).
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
