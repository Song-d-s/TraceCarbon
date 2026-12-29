from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from tracecarbon.adapters import AdapterError, ImportOptions
from tracecarbon.adapters.kepler import parse_kepler
from tracecarbon.cli import main
from tracecarbon.fetch import (
    DEFAULT_KEPLER_METRIC,
    FetchRequestError,
    FetchUpstreamError,
    build_query,
    fetch_kepler_snapshot,
    parse_step_seconds,
    render_prometheus_snapshot,
)
from tracecarbon.service import import_kepler_fetch, import_text
from tracecarbon.storage import Database

START = datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC)
END = datetime(2026, 3, 1, 12, 0, 30, tzinfo=UTC)


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    # Wait for handler threads on close so none outlive the test interpreter, and
    # suppress tracebacks from connections the client deliberately abandons.
    daemon_threads = False

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass


class PrometheusStub:
    """Tiny in-process HTTP server that mimics Prometheus /api/v1/query_range."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.status = 200
        self.body: bytes = b'{"status":"success","data":{"resultType":"matrix","result":[]}}'
        self.delay = 0.0
        self.redirect: str | None = None
        self.drop_connection = False
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                stub.requests.append(
                    {
                        "path": self.path,
                        "raw_path": parsed.path,
                        "query": parse_qs(parsed.query),
                    }
                )
                if stub.delay:
                    time.sleep(stub.delay)
                if stub.drop_connection:
                    self.close_connection = True
                    self.connection.close()
                    return
                if stub.redirect:
                    self.send_response(302)
                    self.send_header("Location", stub.redirect)
                    self.end_headers()
                    return
                self.send_response(stub.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(stub.body)))
                self.end_headers()
                self.wfile.write(stub.body)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self.server = _QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def set_json(self, payload: dict[str, Any]) -> None:
        self.status = 200
        self.body = json.dumps(payload).encode("utf-8")

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def stub():
    server = PrometheusStub()
    yield server
    server.close()


def matrix_payload() -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {
                    "metric": {
                        "__name": "kepler_container_cpu_joules_total",
                        "container_id": "ctr-1",
                        "container_name": 'store"front',
                        "node_name": "node-a",
                        "runtime": "containerd",
                        "zone": "package",
                        "note": "a\\b\nc",
                    },
                    "values": [
                        [1772366400, "1000"],
                        [1772366415, "2500"],
                        [1772366430.0, "4000"],
                    ],
                },
                {
                    "metric": {
                        "__name__": "kepler_container_cpu_joules_total",
                        "container_id": "ctr-2",
                        "container_name": "billing",
                        "node_name": "node-a",
                        "runtime": "containerd",
                        "zone": "package",
                    },
                    "values": [
                        [1772366400, "200"],
                        [1772366415, "NaN"],
                        [1772366430, "500"],
                    ],
                },
            ],
        },
    }


def _fetch(stub: PrometheusStub, **overrides: Any) -> Any:
    kwargs: dict[str, Any] = {
        "url": stub.url,
        "start": START,
        "end": END,
        "step": "15s",
    }
    kwargs.update(overrides)
    return fetch_kepler_snapshot(**kwargs)


def _cli_args(
    stub: PrometheusStub, db: Path, *, step: str = "15s", extra: list[str] | None = None
) -> list[str]:
    return [
        "fetch",
        "kepler",
        "--url",
        stub.url,
        "--start",
        "2026-03-01T12:00:00Z",
        "--end",
        "2026-03-01T12:00:30Z",
        "--step",
        step,
        "--db",
        str(db),
        *(extra or []),
    ]


def _api_fetch(client: Any, stub: PrometheusStub, **overrides: Any) -> Any:
    payload: dict[str, Any] = {
        "url": stub.url,
        "start": "2026-03-01T12:00:00Z",
        "end": "2026-03-01T12:00:30Z",
        "step": "15s",
    }
    payload.update(overrides)
    return client.post("/api/v1/fetch/kepler", json=payload)


# ---------------------------------------------------------------------------
# core fetcher
# ---------------------------------------------------------------------------


def test_fetch_kepler_queries_range_and_renders_parser_compatible_snapshot(stub):
    stub.set_json(matrix_payload())
    fetched = _fetch(stub)

    assert len(stub.requests) == 1
    request = stub.requests[0]
    assert request["raw_path"] == "/api/v1/query_range"
    assert request["query"] == {
        "query": ['kepler_container_cpu_joules_total{zone="package"}'],
        "start": ["2026-03-01T12:00:00Z"],
        "end": ["2026-03-01T12:00:30Z"],
        "step": ["15s"],
    }
    assert fetched.query_url == stub.url + request["path"]
    assert fetched.promql == 'kepler_container_cpu_joules_total{zone="package"}'
    assert fetched.metric == DEFAULT_KEPLER_METRIC
    assert fetched.zone == "package"
    assert fetched.step == "15s"
    assert (fetched.series, fetched.samples, fetched.skipped_non_finite) == (2, 5, 1)

    summary = fetched.summary()
    assert summary["query_url"] == fetched.query_url
    assert summary["promql"] == fetched.promql
    assert summary["query_start"] == "2026-03-01T12:00:00Z"
    assert summary["query_end"] == "2026-03-01T12:00:30Z"
    assert summary["query_step"] == "15s"
    assert summary["adapter"] == "kepler-prometheus"
    assert summary["series"] == 2
    assert summary["samples"] == 5
    assert summary["skipped_non_finite"] == 1

    text = fetched.snapshot
    assert text.startswith("# TraceCarbon Prometheus text snapshot\n")
    assert f"# query_url: {fetched.query_url}\n" in text
    assert f"# query: {fetched.promql}\n" in text
    assert "# start: 2026-03-01T12:00:00Z\n# end: 2026-03-01T12:00:30Z\n# step: 15s\n" in text
    assert "# TYPE kepler_container_cpu_joules_total counter\n" in text
    assert "kepler_container_cpu_joules_total{" in text
    assert "1772366400000" in text
    assert "NaN" not in text

    # The existing pure adapter parses the rendered snapshot unchanged.
    observations = parse_kepler(text, ImportOptions(raw_extra=fetched.provenance()))
    assert [o.value for o in observations] == pytest.approx([1500.0, 1500.0, 300.0])
    first = observations[0]
    assert first.source == "kepler"
    assert first.evidence_class.value == "measured"
    assert first.method.value == "measured_hardware_counter"
    assert first.target.container_id == "ctr-1"
    assert first.target.host_name == "node-a"
    # Escaped quotes, backslashes and newlines survive the render/parse round trip.
    assert first.hardware["labels"]["container_name"] == 'store"front'
    assert first.hardware["labels"]["note"] == "a\\b\nc"
    extra = first.raw_reference.extra
    assert extra["query_url"] == fetched.query_url
    assert extra["promql"] == fetched.promql
    assert extra["query_start"] == "2026-03-01T12:00:00Z"
    assert extra["query_end"] == "2026-03-01T12:00:30Z"
    assert extra["query_step"] == "15s"
    assert extra["metric"] == DEFAULT_KEPLER_METRIC
    assert extra["counter_start_joules"] == pytest.approx(1000.0)
    assert extra["counter_end_joules"] == pytest.approx(2500.0)


def test_fetch_kepler_appends_query_range_or_keeps_full_endpoint(stub):
    stub.set_json(matrix_payload())
    _fetch(stub, url=stub.url + "/prometheus")
    assert stub.requests[-1]["raw_path"] == "/prometheus/api/v1/query_range"
    _fetch(stub, url=stub.url + "/api/v1/query_range/")
    assert stub.requests[-1]["raw_path"] == "/api/v1/query_range"


def test_build_query_escapes_zone_and_rejects_bad_metric():
    assert build_query(DEFAULT_KEPLER_METRIC, 'pack"age\\x\n') == (
        'kepler_container_cpu_joules_total{zone="pack\\"age\\\\x\\n"}'
    )
    with pytest.raises(FetchRequestError, match="invalid Prometheus metric name"):
        build_query("bad-metric{", "package")
    with pytest.raises(FetchRequestError, match="zone is required"):
        build_query(DEFAULT_KEPLER_METRIC, "")


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("15s", 15.0),
        ("1m", 60.0),
        ("1h30m", 5400.0),
        ("500ms", 0.5),
        ("2d", 172800.0),
        ("1w", 604800.0),
        ("30", 30.0),
        ("2.5", 2.5),
        (" 10s ", 10.0),
    ],
)
def test_parse_step_seconds_accepts_prometheus_durations(text, seconds):
    assert parse_step_seconds(text) == pytest.approx(seconds)


@pytest.mark.parametrize("text", ["", " ", "0", "-1", "abc", "1m30", "10x", "NaN", "inf", "1e3", "s"])
def test_parse_step_seconds_rejects_invalid_steps(text):
    with pytest.raises(FetchRequestError):
        parse_step_seconds(text)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"url": ""}, "url is required"),
        ({"url": "ftp://127.0.0.1:9090"}, "http:// or https://"),
        ({"url": "http://"}, "must include a host"),
        ({"url": "http://user:pass@127.0.0.1:9090"}, "must not contain credentials"),
        ({"url": "http://127.0.0.1:9090/prom?x=1"}, "query string"),
        ({"url": "http://127.0.0.1:9090/#frag"}, "query string"),
        ({"url": "http://127.0.0.1:99999"}, "invalid port"),
        ({"metric": "bad-metric{"}, "invalid Prometheus metric name"),
        ({"zone": ""}, "zone is required"),
        ({"step": "0s"}, "step must be positive"),
        ({"step": "abc"}, "Prometheus duration"),
        ({"step": "1m30"}, "Prometheus duration"),
        ({"step": "1h"}, "larger than the query range"),
        ({"start": END, "end": START}, "end must be later"),
        ({"start": START, "end": START}, "end must be later"),
        ({"timeout_seconds": 0}, "timeout_seconds"),
        ({"timeout_seconds": 61}, "timeout_seconds"),
        ({"timeout_seconds": float("nan")}, "timeout_seconds"),
        ({"max_bytes": 0}, "max_bytes"),
    ],
)
def test_fetch_kepler_rejects_bad_requests_without_network(stub, overrides, match):
    with pytest.raises(FetchRequestError, match=match):
        _fetch(stub, **overrides)
    assert stub.requests == []


def test_fetch_kepler_http_error_includes_status_and_body_snippet(stub):
    stub.status = 500
    stub.body = b"prometheus is overloaded"
    with pytest.raises(FetchUpstreamError, match="HTTP 500") as exc:
        _fetch(stub)
    assert "overloaded" in str(exc.value)


def test_fetch_kepler_query_error_status(stub):
    stub.set_json({"status": "error", "errorType": "bad_data", "error": 'invalid parameter "step"'})
    with pytest.raises(FetchUpstreamError, match="bad_data") as exc:
        _fetch(stub)
    assert "invalid parameter" in str(exc.value)


def test_fetch_kepler_invalid_json_and_non_object(stub):
    stub.body = b"not json"
    with pytest.raises(FetchUpstreamError, match="not valid JSON"):
        _fetch(stub)
    stub.body = b"[]"
    with pytest.raises(FetchUpstreamError, match="must be an object"):
        _fetch(stub)


def test_fetch_kepler_rejects_non_matrix_result(stub):
    stub.set_json({"status": "success", "data": {"resultType": "vector", "result": []}})
    with pytest.raises(FetchUpstreamError, match="matrix"):
        _fetch(stub)
    stub.set_json({"status": "success", "data": {"resultType": "matrix", "result": "no"}})
    with pytest.raises(FetchUpstreamError, match="must be a list"):
        _fetch(stub)
    stub.set_json({"status": "success"})
    with pytest.raises(FetchUpstreamError, match="no data object"):
        _fetch(stub)


def test_fetch_kepler_empty_and_all_non_finite_results_are_refused(stub):
    stub.set_json({"status": "success", "data": {"resultType": "matrix", "result": []}})
    with pytest.raises(FetchRequestError, match="no series"):
        _fetch(stub)
    stub.set_json(
        {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [
                    {
                        "metric": {
                            "__name__": "kepler_container_cpu_joules_total",
                            "container_id": "ctr-x",
                            "zone": "package",
                        },
                        "values": [[1772366400, "NaN"], [1772366415, "+Inf"]],
                    }
                ],
            },
        }
    )
    with pytest.raises(FetchRequestError, match="no finite samples"):
        _fetch(stub)


def test_fetch_kepler_enforces_response_size_cap(stub):
    stub.set_json(matrix_payload())
    with pytest.raises(FetchUpstreamError, match="exceeds 32 bytes"):
        _fetch(stub, max_bytes=32)


def test_fetch_kepler_times_out(stub):
    stub.set_json(matrix_payload())
    stub.delay = 0.4
    with pytest.raises(FetchUpstreamError, match="timed out"):
        _fetch(stub, timeout_seconds=0.15)


def test_fetch_kepler_refuses_redirects(stub):
    stub.redirect = "http://127.0.0.1:1/elsewhere"
    with pytest.raises(FetchUpstreamError, match="redirect"):
        _fetch(stub)
    assert len(stub.requests) == 1


def test_fetch_kepler_reports_unreachable_endpoint(stub):
    stub.drop_connection = True
    with pytest.raises(FetchUpstreamError, match="could not reach"):
        _fetch(stub, timeout_seconds=1)


def test_render_rejects_malformed_matrix_entries():
    with pytest.raises(FetchRequestError, match="invalid Prometheus metric name"):
        render_prometheus_snapshot("bad-name", [])
    cases: list[tuple[Any, str]] = [
        (["not a dict"], "must be an object"),
        ([{"metric": [], "values": []}], "labels must be an object"),
        ([{"metric": {"bad-label": "x"}, "values": []}], "invalid label name"),
        ([{"metric": {"ok": 5}, "values": []}], "must be a string"),
        ([{"metric": {"ok": "v"}, "values": "nope"}], "must be a list"),
        ([{"metric": {"ok": "v"}, "values": [["a", "1"]]}], "timestamp must be a number"),
        ([{"metric": {"ok": "v"}, "values": [[float("nan"), "1"]]}], "timestamp must be finite"),
        ([{"metric": {"ok": "v"}, "values": [[1, "abc"]]}], "not numeric"),
        ([{"metric": {"ok": "v"}, "values": [[1, True]]}], "value must be a string or number"),
        ([{"metric": {"ok": "v"}, "values": [[1]]}], "timestamp, value"),
    ]
    for result, match in cases:
        with pytest.raises(FetchUpstreamError, match=match):
            render_prometheus_snapshot(DEFAULT_KEPLER_METRIC, result)


# ---------------------------------------------------------------------------
# service layer: provenance and idempotency
# ---------------------------------------------------------------------------


def test_import_kepler_fetch_records_provenance_and_is_idempotent(tmp_path, stub):
    stub.set_json(matrix_payload())
    db = Database(tmp_path / "fetch.db")
    db.migrate()
    try:
        fetched = _fetch(stub)
        options = ImportOptions(service_name="checkout", raw_extra={"custom": "kept"})
        first = import_kepler_fetch(db, fetched, options=options, saved_path="snapshot.txt")
        assert first["inserted"] == 3
        assert first["duplicates_skipped"] == 0

        second_fetched = _fetch(stub)
        second = import_kepler_fetch(db, second_fetched, options=options, saved_path="snapshot.txt")
        assert second["inserted"] == 0
        assert second["duplicates_skipped"] == 3

        observations, total = db.query_observations(source="kepler")
        assert total == 3
        observation = observations[0]
        assert observation.target.service_name == "checkout"
        assert observation.raw_reference.source_file == "snapshot.txt"
        extra = observation.raw_reference.extra
        assert extra["custom"] == "kept"
        assert extra["query_url"] == fetched.query_url
        assert extra["promql"] == fetched.promql
        assert extra["query_start"] == "2026-03-01T12:00:00Z"
        assert extra["query_end"] == "2026-03-01T12:00:30Z"
        assert extra["query_step"] == "15s"
        assert extra["metric"] == DEFAULT_KEPLER_METRIC
    finally:
        db.close()


def test_import_kepler_fetch_without_deltas_raises_adapter_error(tmp_path, stub):
    stub.set_json(
        {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [
                    {
                        "metric": {
                            "__name__": DEFAULT_KEPLER_METRIC,
                            "container_id": "ctr-1",
                            "node_name": "node-a",
                            "zone": "package",
                        },
                        "values": [[1772366400, "100"]],
                    }
                ],
            },
        }
    )
    db = Database(tmp_path / "one-sample.db")
    db.migrate()
    try:
        fetched = _fetch(stub)
        with pytest.raises(AdapterError, match="no energy deltas"):
            import_kepler_fetch(db, fetched)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_fetch_kepler_imports_saves_snapshot_and_is_idempotent(tmp_path, capsys, stub):
    stub.set_json(matrix_payload())
    db = tmp_path / "cli-fetch.db"
    out = tmp_path / "kepler_snapshot.txt"
    argv = _cli_args(
        stub,
        db,
        extra=["--out", str(out), "--service", "checkout", "--preview"],
    )

    assert main(argv) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["fetch"]["series"] == 2
    assert payload["fetch"]["samples"] == 5
    assert payload["fetch"]["skipped_non_finite"] == 1
    assert payload["fetch"]["promql"] == 'kepler_container_cpu_joules_total{zone="package"}'
    assert payload["fetch"]["query_url"] == stub.url + stub.requests[0]["path"]
    assert payload["import"]["inserted"] == 3
    assert payload["import"]["duplicates_skipped"] == 0
    assert payload["import"]["adapter"] == "kepler-prometheus"
    assert payload["import"]["preview"][0]["evidence_class"] == "measured"
    assert payload["snapshot_path"] == str(out)

    text = out.read_text(encoding="utf-8")
    assert text.startswith("# TraceCarbon Prometheus text snapshot\n")
    assert "1772366400000" in text
    # The saved snapshot re-imports on its own through the existing adapter.
    db2 = Database(tmp_path / "file.db")
    db2.migrate()
    try:
        reimported = import_text(
            db2, "kepler-prometheus", text, options=ImportOptions(service_name="checkout")
        )
        assert reimported["inserted"] == 3
    finally:
        db2.close()

    # The same fetch again carries identical provenance and is idempotent.
    argv_again = _cli_args(stub, db, extra=["--out", str(out), "--service", "checkout"])
    assert main(argv_again) == 0
    captured = capsys.readouterr()
    again = json.loads(captured.out)
    assert again["import"]["inserted"] == 0
    assert again["import"]["duplicates_skipped"] == 3
    assert "preview" not in again["import"]

    check = Database(db)
    check.migrate()
    try:
        observations, total = check.query_observations(source="kepler")
        assert total == 3
        assert all(o.target.service_name == "checkout" for o in observations)
        extra = observations[0].raw_reference.extra
        assert extra["query_step"] == "15s"
        assert extra["query_url"] == payload["fetch"]["query_url"]
        assert observations[0].raw_reference.source_file == out.name
    finally:
        check.close()


def test_cli_fetch_kepler_no_import_stdout_and_out(tmp_path, capsys, stub):
    stub.set_json(matrix_payload())
    db = tmp_path / "untouched.db"
    base = _cli_args(stub, db, extra=["--no-import"])

    assert main(base) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("# TraceCarbon Prometheus text snapshot\n")
    assert "kepler_container_cpu_joules_total{" in captured.out
    assert not db.exists()
    assert len(parse_kepler(captured.out, ImportOptions())) == 3

    out = tmp_path / "saved.txt"
    assert main([*base, "--out", str(out)]) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["imported"] is False
    assert payload["snapshot_path"] == str(out)
    assert payload["fetch"]["query_url"].startswith(stub.url + "/api/v1/query_range?")
    assert out.read_text(encoding="utf-8").startswith("# TraceCarbon Prometheus text snapshot\n")
    assert not db.exists()


def test_cli_fetch_kepler_error_paths(tmp_path, capsys, stub):
    db = tmp_path / "cli-errors.db"

    # Upstream HTTP failure: exit 2 and nothing is stored.
    stub.status = 500
    stub.body = b"boom"
    assert main(_cli_args(stub, db)) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error:" in captured.err and "HTTP 500" in captured.err
    assert not db.exists()

    # Invalid step is rejected before any request.
    stub.set_json(matrix_payload())
    before = len(stub.requests)
    assert main(_cli_args(stub, db, step="bogus")) == 2
    captured = capsys.readouterr()
    assert "step" in captured.err
    assert len(stub.requests) == before

    # A response with one sample per series fetches but the adapter refuses it.
    stub.set_json(
        {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [
                    {
                        "metric": {
                            "__name__": DEFAULT_KEPLER_METRIC,
                            "container_id": "ctr-1",
                            "node_name": "node-a",
                            "zone": "package",
                        },
                        "values": [[1772366400, "100"]],
                    }
                ],
            },
        }
    )
    assert main(_cli_args(stub, db)) == 2
    captured = capsys.readouterr()
    assert "no energy deltas" in captured.err
    assert main(["status", "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out)["observations"] == 0

    # Output write failure is reported before importing.
    stub.set_json(matrix_payload())
    bad_out = tmp_path / "missing-dir" / "snap.txt"
    assert main(_cli_args(stub, db, extra=["--out", str(bad_out)])) == 2
    captured = capsys.readouterr()
    assert "could not write snapshot" in captured.err
    assert main(["status", "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out)["observations"] == 0


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


def test_api_fetch_kepler_imports_and_records_provenance(client, stub):
    stub.set_json(matrix_payload())
    response = _api_fetch(client, stub, service="checkout", container_name="checkout-web")
    assert response.status_code == 200
    body = response.json()
    assert body["fetch"]["series"] == 2
    assert body["fetch"]["samples"] == 5
    assert body["fetch"]["query_url"] == stub.url + stub.requests[0]["path"]
    assert body["fetch"]["promql"] == 'kepler_container_cpu_joules_total{zone="package"}'
    assert body["fetch"]["query_step"] == "15s"
    assert body["import"]["inserted"] == 3
    assert body["import"]["evidence_classes"] == ["measured"]

    stored = client.get("/api/v1/measurements?source=kepler").json()
    assert stored["total"] == 3
    item = stored["measurements"][0]
    extra = item["raw_reference"]["extra"]
    assert extra["query_url"] == body["fetch"]["query_url"]
    assert extra["promql"] == body["fetch"]["promql"]
    assert extra["query_start"] == "2026-03-01T12:00:00Z"
    assert extra["query_end"] == "2026-03-01T12:00:30Z"
    assert extra["query_step"] == "15s"
    assert item["target"]["service_name"] == "checkout"
    assert item["target"]["container_name"] == "checkout-web"
    assert item["evidence_class"] == "measured"

    again = _api_fetch(client, stub, service="checkout", container_name="checkout-web")
    assert again.status_code == 200
    assert again.json()["import"]["inserted"] == 0
    assert again.json()["import"]["duplicates_skipped"] == 3
    assert client.get("/api/v1/measurements?source=kepler").json()["total"] == 3


def test_api_fetch_kepler_validation_errors(client, stub):
    bad_step = _api_fetch(client, stub, step="bogus")
    assert bad_step.status_code == 422
    assert "step" in bad_step.json()["detail"]
    assert _api_fetch(client, stub, url="ftp://example.test").status_code == 422
    assert _api_fetch(client, stub, url="http://user:pass@example.test").status_code == 422
    assert _api_fetch(client, stub, end="2026-03-01T11:00:00Z").status_code == 422
    assert _api_fetch(client, stub, start="not-a-date").status_code == 422
    assert _api_fetch(client, stub, timeout_seconds=0).status_code == 422
    assert _api_fetch(client, stub, timeout_seconds=61).status_code == 422
    assert _api_fetch(client, stub, metric="bad metric").status_code == 422
    assert _api_fetch(client, stub, zone="").status_code == 422
    assert stub.requests == []
    assert client.get("/api/v1/measurements").json()["total"] == 0


def test_api_fetch_kepler_upstream_and_parser_errors(client, stub):
    stub.status = 500
    stub.body = b"boom"
    upstream = _api_fetch(client, stub)
    assert upstream.status_code == 502
    assert "HTTP 500" in upstream.json()["detail"]

    stub.set_json({"status": "error", "errorType": "bad_data", "error": "nope"})
    query_error = _api_fetch(client, stub)
    assert query_error.status_code == 502
    assert "bad_data" in query_error.json()["detail"]

    stub.body = b"not json"
    invalid = _api_fetch(client, stub)
    assert invalid.status_code == 502
    assert "not valid JSON" in invalid.json()["detail"]

    # One sample per series is a valid response that the adapter refuses.
    stub.set_json(
        {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [
                    {
                        "metric": {
                            "__name__": DEFAULT_KEPLER_METRIC,
                            "container_id": "ctr-1",
                            "node_name": "node-a",
                            "zone": "package",
                        },
                        "values": [[1772366400, "10"]],
                    }
                ],
            },
        }
    )
    no_deltas = _api_fetch(client, stub)
    assert no_deltas.status_code == 422
    assert "no energy deltas" in no_deltas.json()["detail"]
    assert client.get("/api/v1/measurements").json()["total"] == 0


def test_api_fetch_kepler_timeout_returns_502(client, stub):
    stub.set_json(matrix_payload())
    stub.delay = 0.4
    response = _api_fetch(client, stub, timeout_seconds=0.15)
    assert response.status_code == 502
    assert "timed out" in response.json()["detail"]


def test_api_fetch_kepler_enforces_size_cap(client, stub, monkeypatch):
    from tracecarbon.api import app as app_module

    monkeypatch.setattr(app_module, "MAX_IMPORT_BYTES", 64)
    stub.set_json(matrix_payload())
    response = _api_fetch(client, stub)
    assert response.status_code == 502
    assert "exceeds 64 bytes" in response.json()["detail"]
