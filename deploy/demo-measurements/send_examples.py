#!/usr/bin/env python3
"""One-shot feeder for the TraceCarbon Docker Compose demo.

Everything this script posts is **synthetic**. It is not a meter and reads no hardware.

1. Waits for TraceCarbon and the instrumented demo service.
2. Calls the demo service (three successful checkouts + one declined payment).
3. Waits until those traces are visible in TraceCarbon.
4. Imports the synthetic example snapshots from ``examples/`` through ``POST /api/v1/import``
   to populate every available adapter.
5. Imports a current-window synthetic observation (and a later uncovered window) for the
   demo service's container, so the live spans have overlapping energy evidence.
6. Runs the allocation policy through ``POST /api/v1/allocations/run``.
7. Stores an SCI report through ``POST /api/v1/sci/calculate`` from clearly labelled
   synthetic inputs (so the SCI screen is populated on a bare Compose database too).

Only the Python standard library is used. Environment:
    TRACECARBON_URL    default http://127.0.0.1:8420
    DEMO_SERVICE_URL   default http://127.0.0.1:8099
    DEMO_CONTAINER_ID  default ctr-storefront-01 (must match the demo-service container;
                       Compose sets ctr-checkout-demo so the generic-json fixtures on
                       ctr-storefront-01 keep a separate, non-conflicting scope)
    DEMO_HOST_NAME     default demo-host
    EXAMPLES_DIR       default <repo>/examples (or /examples in the container)
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib import error, request

TRACECARBON_URL = os.environ.get("TRACECARBON_URL", "http://127.0.0.1:8420").rstrip("/")
DEMO_SERVICE_URL = os.environ.get("DEMO_SERVICE_URL", "http://127.0.0.1:8099").rstrip("/")
# Optional bearer token for a TraceCarbon API started with TRACECARBON_API_TOKEN set.
TRACECARBON_API_TOKEN = os.environ.get("TRACECARBON_API_TOKEN", "")
AUTH_HEADERS = {"Authorization": f"Bearer {TRACECARBON_API_TOKEN}"} if TRACECARBON_API_TOKEN else {}
DEMO_CONTAINER_ID = os.environ.get("DEMO_CONTAINER_ID", "ctr-storefront-01")
DEMO_HOST_NAME = os.environ.get("DEMO_HOST_NAME", "demo-host")
EXAMPLE_SERVICE = "checkout-demo"


def _examples_dir() -> Path:
    configured = os.environ.get("EXAMPLES_DIR")
    if configured:
        return Path(configured)
    candidate = Path(__file__).resolve().parent.parent.parent / "examples"
    return candidate if candidate.is_dir() else Path("/examples")


EXAMPLES_DIR = _examples_dir()


def _log(message: str) -> None:
    print(f"[demo-measurements] {message}", flush=True)


def _http_json(
    method: str,
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
) -> tuple[int, Any]:
    req = request.Request(url, data=data, headers={**AUTH_HEADERS, **(headers or {})}, method=method)
    try:
        with request.urlopen(req, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            return response.status, (json.loads(body) if body else None)
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"{method} {url} -> HTTP {exc.code}: {detail}") from exc


def _wait_for(name: str, url: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    last_error = "no response yet"
    while time.monotonic() < deadline:
        try:
            status, _ = _http_json("GET", url, timeout=3)
            if status == 200:
                _log(f"{name} is ready at {url}")
                return
        except Exception as exc:  # noqa: BLE001 - retry loop reports the last error
            last_error = str(exc)
        time.sleep(1.5)
    raise SystemExit(f"error: {name} was not ready at {url} within {timeout:.0f}s ({last_error})")


def _post_snapshot(adapter: str, filename: str, content: bytes, **fields: str | None) -> Any:
    boundary = f"----tracecarbon-demo-{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, value in {"adapter": adapter, **fields}.items():
        if value is None:
            continue
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
        )
    chunks.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode()
    )
    chunks.append(content)
    chunks.append(f"\r\n--{boundary}--\r\n".encode())
    _, payload = _http_json(
        "POST",
        f"{TRACECARBON_URL}/api/v1/import",
        data=b"".join(chunks),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        timeout=30,
    )
    return payload


def _post_example(adapter: str, relative_path: str, **fields: str | None) -> None:
    path = EXAMPLES_DIR / relative_path
    payload = _post_snapshot(adapter, path.name, path.read_bytes(), **fields)
    _log(
        f"imported {adapter}: inserted={payload.get('inserted')} "
        f"duplicates_skipped={payload.get('duplicates_skipped')}"
    )


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _drive_demo_service() -> tuple[datetime, datetime, int]:
    first_start: datetime | None = None
    last_end: datetime | None = None
    successes = 0
    for fail in (False, False, False, True):
        path = "/checkout?fail=1" if fail else "/checkout"
        started = datetime.now(UTC)
        try:
            _http_json("GET", f"{DEMO_SERVICE_URL}{path}")
            if not fail:
                successes += 1
        except RuntimeError as exc:
            # The declined payment is expected to answer HTTP 402; anything else is a failure.
            if not (fail and "HTTP 402" in str(exc)):
                raise
        finished = datetime.now(UTC)
        first_start = first_start or started
        last_end = finished
    assert first_start is not None and last_end is not None
    _log(f"called /checkout 4 times ({successes} confirmed, 1 synthetic decline)")
    return first_start, last_end, successes + 1


# One /checkout call emits a server span plus four internal child spans.
SPANS_PER_CHECKOUT = 5


def _wait_for_traces(expected: int, timeout: float = 30.0) -> None:
    """Wait until every driven checkout trace has arrived with all of its spans.

    The demo service exports spans in a batch, so a trace can become visible with only its
    root span before its children arrive. Allocating before all spans are stored would
    leave the children without a share and make the feeder's result timing-dependent.
    """
    deadline = time.monotonic() + timeout
    total = 0
    spans = 0
    while time.monotonic() < deadline:
        _, payload = _http_json(
            "GET", f"{TRACECARBON_URL}/api/v1/traces?service={EXAMPLE_SERVICE}&limit={expected}"
        )
        total = int(payload.get("total", 0))
        traces = payload.get("traces", [])
        spans = sum(int(trace.get("span_count", 0)) for trace in traces[:expected])
        if total >= expected and spans >= expected * SPANS_PER_CHECKOUT:
            _log(f"{total} {EXAMPLE_SERVICE} traces ({spans} spans) are visible in TraceCarbon")
            return
        time.sleep(0.5)
    raise SystemExit(
        f"error: only {total} demo traces / {spans} spans arrived within {timeout:.0f}s "
        f"(expected {expected} traces / {expected * SPANS_PER_CHECKOUT} spans)"
    )


def _live_observation_payload(first_start: datetime, last_end: datetime) -> dict[str, Any]:
    """Two synthetic windows: one covering the live spans, one deliberately uncovered."""
    live_start = first_start - timedelta(milliseconds=250)
    live_end = last_end + timedelta(milliseconds=250)
    gap_start = live_end + timedelta(seconds=1)
    gap_end = gap_start + timedelta(seconds=60)
    # Exactly the target the static example snapshots above are imported with. If these
    # differ, the correlation rules (correctly) treat the container as having conflicting
    # targets and refuse to attribute the live spans.
    target = {
        "container_id": DEMO_CONTAINER_ID,
        "host_name": DEMO_HOST_NAME,
        "service_name": EXAMPLE_SERVICE,
    }
    return {
        "observations": [
            {
                "source": "compose-demo-fixture",
                "source_version": "0.1.0",
                "measurement_type": "energy",
                "value": 120.0,
                "unit": "J",
                "period_start": _iso(live_start),
                "period_end": _iso(live_end),
                "method": "synthetic_fixture",
                "direct_measurement": False,
                "evidence_class": "synthetic",
                "collection_method": "Synthetic compose fixture; no hardware was read.",
                "target": target,
                "quality": {
                    "grade": "unknown",
                    "warnings": [
                        "SYNTHETIC FIXTURE - generated by deploy/demo-measurements, not a measurement."
                    ],
                    "limitations": [
                        "Whole-container window, not per span.",
                        "Constant average power assumed.",
                    ],
                },
            },
            {
                "source": "compose-demo-fixture",
                "source_version": "0.1.0",
                "measurement_type": "energy",
                "value": 40.0,
                "unit": "J",
                "period_start": _iso(gap_start),
                "period_end": _iso(gap_end),
                "method": "synthetic_fixture",
                "direct_measurement": False,
                "evidence_class": "synthetic",
                "collection_method": "Synthetic compose fixture; no hardware was read.",
                "target": target,
                "quality": {
                    "grade": "unknown",
                    "warnings": [
                        "SYNTHETIC FIXTURE - generated by deploy/demo-measurements, not a measurement."
                    ],
                    "limitations": [
                        "Deliberately covers no demo spans so unattributed energy is visible.",
                        "Whole-container window, not per span.",
                    ],
                },
            },
        ]
    }


def _post_sci_report(first_start: datetime, last_end: datetime, checkouts: int) -> None:
    """Store one complete SCI report built only from synthetic, clearly labelled inputs."""
    request_payload = {
        "boundary": (
            "SYNTHETIC COMPOSE DEMO - checkout path for the four synthetic requests driven "
            "by the feeder; no real energy, grid or LCA data"
        ),
        "functional_unit": "synthetic checkout request",
        "r_value": checkouts,
        "period_start": _iso(first_start),
        "period_end": _iso(last_end),
        "energy": {
            "value": 0.5,
            "unit": "kWh",
            "source": "compose-demo-fixture (synthetic, not a measurement)",
            "evidence_class": "synthetic",
            "note": "Illustrative constant energy for the driven window; no meter was read.",
        },
        "carbon_intensity": {
            "value": 200,
            "unit": "gCO2e/kWh",
            "source": "compose-demo-fixture (synthetic, not a grid intensity)",
            "evidence_class": "synthetic",
            "note": "Illustrative constant intensity; not a location- or time-specific grid value.",
        },
        "embodied": {
            "value": 150,
            "unit": "gCO2e",
            "source": "compose-demo-fixture (synthetic, not an LCA estimate)",
            "evidence_class": "synthetic",
            "note": "Illustrative embodied emissions; not derived from hardware inventory.",
        },
        "assumptions": [
            "Every numeric input in this report is a synthetic fixture, not a measurement.",
            "PUE is not applied; the boundary excludes supporting infrastructure.",
        ],
        "notes": (
            "Synthetic Compose demo: O = 0.5 x 200 = 100 g; C = 100 + 150 = 250 g; "
            "SCI = 250 / R. Replace every input with your own labelled evidence."
        ),
    }
    _, report = _http_json(
        "POST",
        f"{TRACECARBON_URL}/api/v1/sci/calculate",
        data=json.dumps(request_payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        timeout=30,
    )
    result = report.get("result") or {}
    _log(
        "stored synthetic SCI report {report_id}: status={status} sci={value} {unit} (R={r})".format(
            report_id=report.get("report_id"),
            status=report.get("status"),
            value=result.get("sci_value"),
            unit=result.get("unit"),
            r=checkouts,
        )
    )


def main() -> int:
    _log("SYNTHETIC DEMO - every observation posted here is a generated fixture, not a measurement.")
    _wait_for("TraceCarbon", f"{TRACECARBON_URL}/api/v1/health", timeout=120)
    _wait_for("demo-service", f"{DEMO_SERVICE_URL}/healthz", timeout=90)

    # Static example snapshots populate every available adapter (fixed 2026-03-01 windows).
    _post_example(
        "codecarbon-csv",
        "codecarbon/emissions.csv",
        host=DEMO_HOST_NAME,
        container_id=DEMO_CONTAINER_ID,
        service=EXAMPLE_SERVICE,
    )
    _post_example(
        "powerjoular-csv",
        "powerjoular/system.csv",
        host=DEMO_HOST_NAME,
        container_id=DEMO_CONTAINER_ID,
        service=EXAMPLE_SERVICE,
    )
    _post_example(
        "kepler-prometheus",
        "kepler/kepler_snapshot.txt",
        metric="kepler_container_cpu_joules_total",
        zone="package",
        service=EXAMPLE_SERVICE,
    )
    _post_example(
        "scaphandre-prometheus",
        "scaphandre/scaphandre_snapshot.txt",
        host=DEMO_HOST_NAME,
        service=EXAMPLE_SERVICE,
    )
    _post_example("generic-json", "generic/observations.json")

    first_start, last_end, expected_traces = _drive_demo_service()
    _wait_for_traces(expected_traces)

    live = _live_observation_payload(first_start, last_end)
    payload = _post_snapshot(
        "generic-json",
        "compose-live-observation.json",
        json.dumps(live, indent=2).encode("utf-8"),
    )
    _log(
        f"imported current-window synthetic observation: inserted={payload.get('inserted')} "
        f"duplicates_skipped={payload.get('duplicates_skipped')}"
    )

    _, allocated = _http_json(
        "POST",
        f"{TRACECARBON_URL}/api/v1/allocations/run",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        timeout=60,
    )
    run = allocated["run"]
    _log(
        "allocation run {run_id}: observations={obs_alloc}/{obs_seen} allocated, spans={spans_alloc} allocated, "
        "allocated={alloc:.3f} J, unattributed={unattr:.3f} J, conservation={ratio:.4f}".format(
            run_id=run["run_id"],
            obs_alloc=run["observations_allocated"],
            obs_seen=run["observations_considered"],
            spans_alloc=run["spans_allocated"],
            alloc=run["allocated_joules_total"],
            unattr=run["unattributed_joules_total"],
            ratio=run["conservation_ratio"],
        )
    )
    _post_sci_report(first_start, last_end, expected_traces)
    _log(f"open the ledger: {TRACECARBON_URL}/#/overview")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
