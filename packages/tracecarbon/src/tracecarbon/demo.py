"""Deterministic synthetic demo dataset.

Everything created here is a **fixture** for demonstrating the product. It is labelled as
synthetic everywhere:

* energy observations come from :mod:`tracecarbon.adapters.synthetic` (``synthetic.fixture``)
* generated spans carry resource attribute ``demo.data = "synthetic"``
* seeded SCI reports only use inputs declared as ``synthetic`` or ``allocated``

Running ``tracecarbon demo seed`` against a database that already holds spans requires
``--reset`` so real data is never silently deleted.
"""

from __future__ import annotations

import hashlib
import random
from datetime import datetime, timedelta
from typing import Any

from .adapters.synthetic import generate_demo_observations
from .schemas import (
    EvidenceClass,
    SCICalculationRequest,
    SCIInputValue,
    SpanRecord,
    ensure_utc,
    utcnow,
)
from .service import create_sci_report, run_allocation
from .storage import Database

__all__ = ["clear_demo_data", "seed_demo"]

_DEMO_SEED = 20261227
_CHECKOUT_SHARE = 0.85
_ARRIVAL_RATE_PER_SECOND = 0.5
_SCENARIO = "TraceCarbon synthetic storefront fixture"


def _hid(*parts: object) -> str:
    return hashlib.sha256(":".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def _ms(dt: datetime, ms: float) -> datetime:
    return dt + timedelta(milliseconds=ms)


def _target_attrs(container: bool = True, host: str = "demo-host") -> dict[str, Any]:
    attrs: dict[str, Any] = {
        "service.namespace": "demo",
        "service.name": "storefront",
        "deployment.environment.name": "demo",
        "host.name": host,
        "service.instance.id": "demo-instance-1" if container else "demo-instance-host",
        "telemetry.sdk.name": "tracecarbon-demo-generator",
        "telemetry.sdk.language": "python",
        "demo.data": "synthetic",
    }
    if container:
        attrs.update(
            {
                "container.id": "ctr-storefront-01",
                "container.name": "storefront",
                "k8s.pod.name": "storefront-demo-0",
                "k8s.namespace.name": "demo",
                "k8s.container.name": "storefront",
            }
        )
    return attrs


def _span(
    *,
    trace_id: str,
    role: str,
    parent_span_id: str | None,
    name: str,
    kind: str,
    service_name: str,
    start: datetime,
    end: datetime,
    attributes: dict[str, Any] | None = None,
    status_code: str = "STATUS_CODE_UNSET",
    resource_attrs: dict[str, Any] | None = None,
    scope: str = "tracecarbon.demo.http",
) -> SpanRecord:
    from .schemas import ResourceIdentity, SpanKind

    res_attrs = dict(resource_attrs or _target_attrs())
    res_attrs["service.name"] = service_name
    res_attrs.setdefault("service.namespace", "demo")
    res_attrs.setdefault("deployment.environment.name", "demo")
    res_attrs.setdefault("host.name", "demo-host")
    res_attrs.setdefault("telemetry.sdk.name", "tracecarbon-demo-generator")
    res_attrs.setdefault("demo.data", "synthetic")
    identity: dict[str, Any] = {
        "service_name": service_name,
        "service_namespace": res_attrs.get("service.namespace"),
        "service_instance_id": res_attrs.get("service.instance.id"),
        "deployment_environment": res_attrs.get("deployment.environment.name"),
        "host_name": res_attrs.get("host.name"),
        "container_id": res_attrs.get("container.id"),
        "container_name": res_attrs.get("container.name"),
        "k8s_pod_name": res_attrs.get("k8s.pod.name"),
        "k8s_namespace": res_attrs.get("k8s.namespace.name"),
        "k8s_container_name": res_attrs.get("k8s.container.name"),
    }
    return SpanRecord(
        trace_id=trace_id,
        span_id=_hid(trace_id, role)[:16],
        parent_span_id=parent_span_id,
        name=name,
        kind=kind.value if isinstance(kind, SpanKind) else kind,
        service_name=service_name,
        start_time=start,
        end_time=end,
        duration_ms=(end - start).total_seconds() * 1000.0,
        status_code=status_code,
        attributes=attributes or {},
        resource_attributes=res_attrs,
        resource=ResourceIdentity(**{k: v for k, v in identity.items() if v is not None}),
        scope_name=scope,
        scope_version="1.0.0",
    )


def _storefront_trace(
    rng: random.Random, trace_id: str, t0: datetime, *, container: bool = True
) -> list[SpanRecord]:
    res_attrs = _target_attrs(container=container)
    is_checkout = rng.random() < _CHECKOUT_SHARE
    if is_checkout:
        total_ms = rng.uniform(700.0, 2600.0)
        failed = rng.random() < 0.05
        code = 500 if failed else (201 if rng.random() < 0.7 else 200)
        root_id = _hid(trace_id, "root")[:16]
        spans = [
            _span(
                trace_id=trace_id,
                role="root",
                parent_span_id=None,
                name="POST /api/checkout",
                kind="SPAN_KIND_SERVER",
                service_name="storefront",
                start=t0,
                end=_ms(t0, total_ms),
                attributes={
                    "http.request.method": "POST",
                    "http.route": "/api/checkout",
                    "url.path": "/api/checkout",
                    "http.response.status_code": code,
                    "tracecarbon.workload": "demo-synthetic",
                },
                status_code="STATUS_CODE_ERROR" if failed else "STATUS_CODE_UNSET",
                resource_attrs=res_attrs,
            )
        ]
        cursor = t0
        validate_ms = total_ms * rng.uniform(0.04, 0.12)
        spans.append(
            _span(
                trace_id=trace_id,
                role="validate_cart",
                parent_span_id=root_id,
                name="validate_cart",
                kind="SPAN_KIND_INTERNAL",
                service_name="storefront",
                start=cursor,
                end=_ms(cursor, validate_ms),
                attributes={"code.function": "validate_cart", "code.namespace": "storefront.cart"},
                resource_attrs=res_attrs,
            )
        )
        cursor = _ms(cursor, validate_ms)
        inventory_ms = total_ms * rng.uniform(0.12, 0.28)
        spans.append(
            _span(
                trace_id=trace_id,
                role="reserve_inventory",
                parent_span_id=root_id,
                name="reserve_inventory",
                kind="SPAN_KIND_CLIENT",
                service_name="storefront",
                start=cursor,
                end=_ms(cursor, inventory_ms),
                attributes={
                    "rpc.system": "http",
                    "server.address": "inventory.internal",
                    "peer.service": "inventory",
                    "http.response.status_code": 200,
                },
                resource_attrs=res_attrs,
            )
        )
        cursor = _ms(cursor, inventory_ms)
        charge_ms = total_ms * rng.uniform(0.3, 0.6)
        charge_start = cursor
        charge_end = _ms(charge_start, charge_ms)
        charge_id = _hid(trace_id, "charge_payment")[:16]
        spans.append(
            _span(
                trace_id=trace_id,
                role="charge_payment",
                parent_span_id=root_id,
                name="charge_payment",
                kind="SPAN_KIND_CLIENT",
                service_name="storefront",
                start=charge_start,
                end=charge_end,
                attributes={
                    "rpc.system": "http",
                    "server.address": "payments.internal",
                    "peer.service": "payments",
                    "http.response.status_code": 502 if failed else 200,
                },
                status_code="STATUS_CODE_ERROR" if failed else "STATUS_CODE_UNSET",
                resource_attrs=res_attrs,
            )
        )
        if rng.random() < 0.5:
            fraud_ms = charge_ms * rng.uniform(0.2, 0.45)
            fraud_start = _ms(charge_start, charge_ms * rng.uniform(0.05, 0.2))
            spans.append(
                _span(
                    trace_id=trace_id,
                    role="fraud_score",
                    parent_span_id=charge_id,
                    name="fraud_score",
                    kind="SPAN_KIND_INTERNAL",
                    service_name="storefront",
                    start=fraud_start,
                    end=_ms(fraud_start, fraud_ms),
                    attributes={"code.function": "fraud_score", "code.namespace": "storefront.payments"},
                    resource_attrs=res_attrs,
                )
            )
        if failed:
            for s in spans:
                if s.name == "charge_payment":
                    s.attributes["error.type"] = "payment_gateway_unavailable"
        return spans

    total_ms = rng.uniform(120.0, 620.0)
    root_id = _hid(trace_id, "root")[:16]
    spans = [
        _span(
            trace_id=trace_id,
            role="root",
            parent_span_id=None,
            name="GET /api/catalog",
            kind="SPAN_KIND_SERVER",
            service_name="storefront",
            start=t0,
            end=_ms(t0, total_ms),
            attributes={
                "http.request.method": "GET",
                "http.route": "/api/catalog",
                "url.path": "/api/catalog",
                "http.response.status_code": 200,
                "tracecarbon.workload": "demo-synthetic",
            },
            resource_attrs=res_attrs,
        )
    ]
    load_ms = total_ms * rng.uniform(0.35, 0.7)
    spans.append(
        _span(
            trace_id=trace_id,
            role="load_products",
            parent_span_id=root_id,
            name="load_products",
            kind="SPAN_KIND_CLIENT",
            service_name="storefront",
            start=t0,
            end=_ms(t0, load_ms),
            attributes={
                "rpc.system": "http",
                "server.address": "catalog.internal",
                "peer.service": "catalog",
                "http.response.status_code": 200,
            },
            resource_attrs=res_attrs,
        )
    )
    render_start = _ms(t0, load_ms)
    spans.append(
        _span(
            trace_id=trace_id,
            role="render_listing",
            parent_span_id=root_id,
            name="render_listing",
            kind="SPAN_KIND_INTERNAL",
            service_name="storefront",
            start=render_start,
            end=_ms(render_start, total_ms - load_ms),
            attributes={"code.function": "render_listing", "code.namespace": "storefront.catalog"},
            resource_attrs=res_attrs,
        )
    )
    return spans


def _billing_trace(rng: random.Random, trace_id: str, t0: datetime) -> list[SpanRecord]:
    res_attrs = {
        "service.name": "billing",
        "service.namespace": "demo",
        "deployment.environment.name": "demo",
        "host.name": "billing-host",
        "container.id": "ctr-billing-01",
        "container.name": "billing",
        "service.instance.id": "billing-instance-1",
        "telemetry.sdk.name": "tracecarbon-demo-generator",
        "demo.data": "synthetic",
    }
    total_ms = rng.uniform(40.0, 220.0)
    root_id = _hid(trace_id, "root")[:16]
    ledger_start = _ms(t0, total_ms * 0.25)
    return [
        _span(
            trace_id=trace_id,
            role="root",
            parent_span_id=None,
            name="POST /api/invoice",
            kind="SPAN_KIND_SERVER",
            service_name="billing",
            start=t0,
            end=_ms(t0, total_ms),
            attributes={
                "http.request.method": "POST",
                "http.route": "/api/invoice",
                "url.path": "/api/invoice",
                "http.response.status_code": 202,
                "tracecarbon.workload": "demo-synthetic",
            },
            resource_attrs=res_attrs,
        ),
        _span(
            trace_id=trace_id,
            role="write_ledger",
            parent_span_id=root_id,
            name="write_ledger",
            kind="SPAN_KIND_INTERNAL",
            service_name="billing",
            start=ledger_start,
            end=_ms(ledger_start, total_ms * 0.5),
            attributes={"code.function": "write_ledger", "code.namespace": "billing.ledger"},
            resource_attrs=res_attrs,
        ),
    ]


def _generate_spans(start: datetime, windows: int, window_minutes: int, seed: int) -> list[SpanRecord]:
    rng = random.Random(seed + 1)
    spans: list[SpanRecord] = []
    window_seconds = window_minutes * 60
    # Leave room for the longest trace to finish inside its window.
    usable_seconds = window_seconds - 5.0

    for w in range(windows):
        window_start = start + timedelta(seconds=window_seconds * w)
        t = rng.uniform(0.5, 2.0)
        index = 0
        while t < usable_seconds:
            trace_id = _hid(seed, "storefront", w, index)
            spans.extend(
                _storefront_trace(rng, trace_id, window_start + timedelta(seconds=t), container=True)
            )
            t += rng.expovariate(_ARRIVAL_RATE_PER_SECOND)
            index += 1

        # Traces from a host-only deployment of the same service (no container identity).
        for h in range(3):
            trace_id = _hid(seed, "host-only", w, h)
            t0 = window_start + timedelta(seconds=rng.uniform(5.0, usable_seconds - 4.0))
            spans.extend(_storefront_trace(rng, trace_id, t0, container=False))

        # Traces from a different container that has no measurement source: unmatched.
        for b in range(7):
            trace_id = _hid(seed, "billing", w, b)
            t0 = window_start + timedelta(seconds=rng.uniform(2.0, usable_seconds - 2.0))
            spans.extend(_billing_trace(rng, trace_id, t0))

    return spans


def clear_demo_data(db: Database) -> None:
    """Delete all telemetry and derived data (schema is kept)."""
    with db.conn:
        for table in (
            "allocations",
            "allocation_unattributed",
            "allocation_runs",
            "sci_reports",
            "observations",
            "spans",
        ):
            db.conn.execute(f"DELETE FROM {table}")


def seed_demo(
    db: Database,
    *,
    now: datetime | None = None,
    windows: int = 8,
    window_minutes: int = 5,
    seed: int = _DEMO_SEED,
    reset: bool = False,
) -> dict[str, Any]:
    """Seed synthetic traces, synthetic measurements, an allocation run and two SCI drafts."""
    if windows < 1 or window_minutes < 1:
        raise ValueError("windows and window_minutes must be >= 1")
    existing = db.count_spans() + int(
        db.conn.execute("SELECT COUNT(*) AS c FROM observations").fetchone()["c"]
    )
    if existing and not reset:
        return {
            "seeded": False,
            "reason": "database already contains data; pass --reset to replace it",
            "spans_existing": db.count_spans(),
        }
    if reset:
        clear_demo_data(db)

    anchor = ensure_utc(now or utcnow()).replace(second=0, microsecond=0)
    start = anchor - timedelta(minutes=windows * window_minutes)
    end = start + timedelta(minutes=windows * window_minutes)

    observations = generate_demo_observations(
        start, windows=windows, window_minutes=window_minutes, seed=seed, label=_SCENARIO
    )
    spans = _generate_spans(start, windows, window_minutes, seed)

    db.insert_spans(spans)
    inserted_obs, duplicate_obs = db.insert_observations(observations)

    run, _records = run_allocation(db, window_start=start, window_end=end)

    total_spans = db.count_spans()
    storefront_traces = len({s.trace_id for s in spans if s.service_name == "storefront"})
    total_obs_joules = sum(o.normalized_value for o in observations)
    allocated_joules = db.conn.execute(
        "SELECT COALESCE(SUM(allocated_joules), 0) AS j FROM allocations"
    ).fetchone()["j"]

    synthetic_note = "Generated by `tracecarbon demo seed`; synthetic fixture, not a real measurement."

    complete_req = SCICalculationRequest(
        boundary=(
            "SYNTHETIC DEMO: storefront container (ctr-storefront-01 on demo-host), including all trace spans "
            "and the supporting idle/background energy recorded in the eight synthetic measurement windows."
        ),
        functional_unit="API request",
        r_value=float(storefront_traces),
        period_start=start,
        period_end=end,
        energy=SCIInputValue(
            value=total_obs_joules / 3_600_000.0,
            unit="kWh",
            source=f"synthetic.fixture ({len(observations)} windows, 5 min each) - {synthetic_note}",
            evidence_class=EvidenceClass.synthetic,
            note="Sum of the synthetic fixture windows for the storefront container.",
        ),
        carbon_intensity=SCIInputValue(
            value=340.0,
            unit="gCO2e/kWh",
            source="SYNTHETIC DEMO value chosen for illustration; not read from any grid API",
            evidence_class=EvidenceClass.synthetic,
            note="Illustrative annual-average intensity.",
        ),
        embodied=SCIInputValue(
            value=4200.0,
            unit="gCO2e",
            source="SYNTHETIC DEMO value chosen for illustration; not a hardware LCA",
            evidence_class=EvidenceClass.synthetic,
            note="Embodied share apportioned to the demo period.",
        ),
        assumptions=[
            "All inputs are synthetic fixtures generated for demonstration.",
            "R is the number of storefront API requests (traces) generated in the period.",
            "Energy includes the container plus its apportioned supporting infrastructure as generated.",
        ],
        notes="Seeded demonstration report. Do not cite as a real SCI result.",
    )
    complete_report = create_sci_report(db, complete_req)

    incomplete_req = SCICalculationRequest(
        boundary=(
            "SYNTHETIC DEMO: energy allocated to storefront spans with the concurrent-equal-share policy, "
            "same container and period as the complete draft."
        ),
        functional_unit="API request",
        r_value=float(storefront_traces),
        period_start=start,
        period_end=end,
        energy=SCIInputValue(
            value=float(allocated_joules) / 3_600_000.0,
            unit="kWh",
            source=(
                f"tracecarbon allocation policy concurrent-equal-share/v1, run {run.run_id} "
                f"(allocated share of synthetic fixture) - {synthetic_note}"
            ),
            evidence_class=EvidenceClass.allocated,
            note="Only the share of window energy that overlapped active spans.",
        ),
        carbon_intensity=SCIInputValue(
            value=340.0,
            unit="gCO2e/kWh",
            source="SYNTHETIC DEMO value chosen for illustration; not read from any grid API",
            evidence_class=EvidenceClass.synthetic,
        ),
        embodied=None,
        assumptions=[
            "Embodied emissions (M) have not been provided, so the report is intentionally incomplete.",
        ],
        notes="Demonstrates that TraceCarbon refuses to produce an SCI value when M is missing.",
    )
    incomplete_report = create_sci_report(db, incomplete_req)

    return {
        "seeded": True,
        "synthetic": True,
        "notice": "All data created by this command is synthetic and for demonstration only.",
        "spans": total_spans,
        "traces": int(db.conn.execute("SELECT COUNT(DISTINCT trace_id) AS c FROM spans").fetchone()["c"]),
        "storefront_traces": storefront_traces,
        "observations": inserted_obs,
        "observations_duplicate": duplicate_obs,
        "observation_energy_joules": total_obs_joules,
        "allocated_joules": float(allocated_joules),
        "allocation_run": {
            "run_id": run.run_id,
            "spans_allocated": run.spans_allocated,
            "spans_considered": run.spans_considered,
            "conservation_ratio": run.conservation_ratio,
            "unattributed_joules_total": run.unattributed_joules_total,
        },
        "sci_reports": [complete_report.report_id, incomplete_report.report_id],
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
    }
