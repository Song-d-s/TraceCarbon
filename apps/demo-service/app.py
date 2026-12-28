"""Instrumented synthetic demo service for TraceCarbon.

This is a small FastAPI application instrumented with the OpenTelemetry Python SDK.
It exports spans over OTLP/HTTP to ``OTEL_EXPORTER_OTLP_ENDPOINT`` (the OTLP base URL;
``/v1/traces`` is appended).

The workload is **synthetic and deterministic**: no payment is taken, no inventory is
reserved and no customer data is touched. Spans carry ``demo.data="synthetic"`` and
``tracecarbon.workload="synthetic"`` so they can never be mistaken for production
telemetry. Spans are telemetry, not energy measurements - import a separately sourced
measurement snapshot to cover them.

Run locally::

    python apps/demo-service/app.py            # serves on 127.0.0.1:8099

Environment:
    OTEL_EXPORTER_OTLP_ENDPOINT  OTLP/HTTP base URL (default http://127.0.0.1:8420)
    DEMO_CONTAINER_ID            container.id resource attribute (default ctr-checkout-demo)
    DEMO_HOST_NAME               host.name resource attribute (default socket hostname)
    PORT                         listen port (default 8099)
"""

from __future__ import annotations

import asyncio
import os
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode

SERVICE_NAME = "checkout-demo"
CONTAINER_ID = os.environ.get("DEMO_CONTAINER_ID", "ctr-checkout-demo")
HOST_NAME = os.environ.get("DEMO_HOST_NAME") or socket.gethostname()
OTLP_BASE = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:8420").rstrip("/")
TRACES_ENDPOINT = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or f"{OTLP_BASE}/v1/traces"


def build_provider() -> TracerProvider:
    """Create the tracer provider.

    The endpoint is passed explicitly so ``OTEL_EXPORTER_OTLP_ENDPOINT`` is always treated
    as the OTLP base URL (the exporter appends ``/v1/traces``).
    """
    resource = Resource.create(
        {
            "service.name": SERVICE_NAME,
            "service.version": "0.1.0",
            "host.name": HOST_NAME,
            "container.id": CONTAINER_ID,
            "demo.data": "synthetic",
            "tracecarbon.workload": "synthetic",
        }
    )
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(endpoint=TRACES_ENDPOINT, timeout=5)
    delay = int(os.environ.get("OTEL_BSP_SCHEDULE_DELAY", "1000"))
    provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=delay))
    return provider


provider = build_provider()
trace.set_tracer_provider(provider)
tracer = trace.get_tracer("tracecarbon.demo_service", "0.1.0")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    # Flush and stop the batch exporter so in-flight spans are not lost on shutdown.
    provider.shutdown()


# FastAPI >= 0.168 ships native OpenTelemetry instrumentation. It is switched off here so
# this demo emits a small, explicit five-span trace (one server span + four child spans)
# under our own provider instead of native ASGI/fastapi.* spans as well.
app = FastAPI(
    title="TraceCarbon checkout demo",
    version="0.1.0",
    description="Synthetic, OpenTelemetry-instrumented demo workload. No real transactions.",
    lifespan=lifespan,
    telemetry={"tracing": False},
)


async def _step(name: str, seconds: float, **attributes: Any) -> None:
    """Run one synthetic internal step as a child span."""
    with tracer.start_as_current_span(name, kind=SpanKind.INTERNAL) as span:
        span.set_attribute("tracecarbon.workload", "synthetic")
        for key, value in attributes.items():
            span.set_attribute(key, value)
        await asyncio.sleep(seconds)


@app.get("/")
def index() -> dict[str, Any]:
    return {
        "service": SERVICE_NAME,
        "synthetic": True,
        "message": "Synthetic checkout workload. No real payments, inventory or customer data.",
        "endpoints": ["GET /checkout", "POST /checkout", "GET /checkout?fail=1", "GET /healthz"],
        "container_id": CONTAINER_ID,
        "host_name": HOST_NAME,
        "tracecarbon.workload": "synthetic",
    }


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    return {"status": "ok", "service": SERVICE_NAME, "synthetic": True}


@app.api_route("/checkout", methods=["GET", "POST"])
async def checkout(request: Request) -> JSONResponse:
    """One synthetic checkout: a server span with four internal child spans.

    ``?fail=1`` makes the payment step decline, producing an error span and HTTP 402.
    """
    fail = request.query_params.get("fail") == "1"
    attributes = {
        "http.request.method": request.method,
        "http.route": "/checkout",
        "tracecarbon.workload": "synthetic",
        "demo.data": "synthetic",
        "demo.fail": fail,
    }
    with tracer.start_as_current_span(
        f"{request.method} /checkout", kind=SpanKind.SERVER, attributes=attributes
    ) as span:
        cart_items = 3
        await _step("validate_cart", 0.015, **{"demo.cart_items": cart_items})
        await _step("reserve_inventory", 0.025, **{"demo.sku_count": cart_items})
        payment_status = "authorised"
        with tracer.start_as_current_span("charge_payment", kind=SpanKind.INTERNAL) as payment:
            payment.set_attribute("tracecarbon.workload", "synthetic")
            payment.set_attribute("demo.payment.provider", "synthetic-gateway")
            await asyncio.sleep(0.03)
            if fail:
                payment_status = "declined"
                payment.set_attribute("error.type", "SyntheticPaymentDeclined")
                payment.set_status(Status(StatusCode.ERROR, "synthetic payment declined"))
            else:
                payment.set_attribute("demo.payment.status", payment_status)
        await _step("fraud_score", 0.02, **{"demo.fraud.model": "synthetic-rules"})

        context = span.get_span_context()
        trace_id = format(context.trace_id, "032x")
        span_id = format(context.span_id, "016x")
        span.set_attribute("http.response.status_code", 402 if fail else 200)
        span.set_attribute("demo.payment.status", payment_status)
        if fail:
            span.set_status(Status(StatusCode.ERROR, "synthetic payment declined"))

        payload = {
            "service": SERVICE_NAME,
            "synthetic": True,
            "status": "payment_declined" if fail else "confirmed",
            "order_id": f"synthetic-{trace_id[:12]}",
            "trace_id": trace_id,
            "traceparent": f"00-{trace_id}-{span_id}-01",
            "container_id": CONTAINER_ID,
            "host_name": HOST_NAME,
            "note": "Synthetic demo transaction. Nothing was bought, reserved or charged.",
        }
        return JSONResponse(payload, status_code=402 if fail else 200)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8099"))
    print(f"{SERVICE_NAME} (synthetic) -> http://127.0.0.1:{port}  exporting OTLP/HTTP to {TRACES_ENDPOINT}")
    uvicorn.run(app, host="0.0.0.0", port=port, log_level=os.environ.get("LOG_LEVEL", "info"))
