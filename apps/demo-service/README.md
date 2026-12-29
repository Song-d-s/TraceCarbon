# checkout-demo (synthetic instrumented service)

A small FastAPI app instrumented with the OpenTelemetry Python SDK. It emits one server
span (`GET|POST /checkout`) with four internal child spans, using resource attributes
`service.name=checkout-demo`, `host.name`, `container.id` and `demo.data=synthetic`.

**The workload is synthetic.** No payment is taken and no inventory is reserved. Spans are
telemetry, not energy measurements.

```powershell
# From the repository root, with the local virtualenv active:
.\.venv\Scripts\tracecarbon.exe serve --db data/demo-live.db
.\.venv\Scripts\python.exe apps/demo-service/app.py     # serves 127.0.0.1:8099, exports to 127.0.0.1:8420
curl.exe -s http://127.0.0.1:8099/checkout
curl.exe -s "http://127.0.0.1:8099/checkout?fail=1"   # error span, HTTP 402
```

Environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://127.0.0.1:8420` | OTLP/HTTP base URL; `/v1/traces` is appended |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | unset | Full traces URL; overrides the base URL |
| `DEMO_CONTAINER_ID` | `ctr-checkout-demo` | `container.id` resource attribute (correlation identity) |
| `DEMO_HOST_NAME` | socket hostname | `host.name` resource attribute |
| `PORT` | `8099` | Listen port |
| `OTEL_BSP_SCHEDULE_DELAY` | `1000` | Batch span processor delay in ms |

Spans carry `tracecarbon.workload="synthetic"` and `demo.data="synthetic"`. To cover them
with energy evidence, import a container-scoped snapshot whose `container_id` matches
`DEMO_CONTAINER_ID`. In `docker-compose.yml`, `DEMO_CONTAINER_ID=ctr-checkout-demo` for
both the service and the feeder's live observation target, deliberately separate from the
bundled static snapshots on `ctr-storefront-01` so the two never declare conflicting
targets under one container ID.
