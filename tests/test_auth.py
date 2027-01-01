from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.resource.v1.resource_pb2 import Resource
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span

from tracecarbon.api import create_app
from tracecarbon.api.auth import (
    MIN_TOKEN_LENGTH,
    TOKEN_ENV_VAR,
    AuthConfigurationError,
    bearer_credential,
    resolve_api_token,
    token_matches,
)
from tracecarbon.cli import main

TOKEN = "test-token-0123456789-abcdefghijklmnopqrstuvwxyz"  # 46 printable ASCII chars
OTHER_TOKEN = "another-token-9876543210-zyxwvutsrqponmlkjihgfedcba"
START_NS = 1_772_366_400_000_000_000


def _otlp_proto(trace_suffix: str = "aa") -> bytes:
    request = ExportTraceServiceRequest(
        resource_spans=[
            ResourceSpans(
                resource=Resource(
                    attributes=[
                        KeyValue(key="service.name", value=AnyValue(string_value="checkout")),
                        KeyValue(key="container.id", value=AnyValue(string_value="ctr-auth")),
                    ]
                ),
                scope_spans=[
                    ScopeSpans(
                        spans=[
                            Span(
                                trace_id=bytes.fromhex(trace_suffix * 16),
                                span_id=bytes.fromhex("ab" * 8),
                                name="POST /api/checkout",
                                kind=Span.SPAN_KIND_SERVER,
                                start_time_unix_nano=START_NS,
                                end_time_unix_nano=START_NS + 1_000_000_000,
                            )
                        ]
                    )
                ],
            )
        ]
    )
    return request.SerializeToString()


@pytest.fixture
def auth_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv(TOKEN_ENV_VAR, TOKEN)
    web_dir = tmp_path / "web"
    web_dir.mkdir()
    (web_dir / "index.html").write_text("<!doctype html><title>TraceCarbon UI</title>", encoding="utf-8")
    app = create_app(str(tmp_path / "auth.db"), web_dir=web_dir)
    with TestClient(app) as client:
        yield client


# ---------------------------------------------------------------------------
# token resolution and header parsing
# ---------------------------------------------------------------------------


def test_resolve_api_token_disabled_by_default_and_with_empty_value(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(TOKEN_ENV_VAR, raising=False)
    assert resolve_api_token() is None
    assert resolve_api_token("") is None
    monkeypatch.setenv(TOKEN_ENV_VAR, "")
    assert resolve_api_token() is None
    monkeypatch.setenv(TOKEN_ENV_VAR, TOKEN)
    assert resolve_api_token() == TOKEN
    # An explicit argument takes precedence over the environment; "" explicitly disables.
    assert resolve_api_token(OTHER_TOKEN) == OTHER_TOKEN
    assert resolve_api_token("") is None


@pytest.mark.parametrize(
    "value",
    [
        "short",
        "a" * (MIN_TOKEN_LENGTH - 1),
        " " * MIN_TOKEN_LENGTH,
        "has space in the token value",
        " leading-space-token-value",
        "trailing-space-token-value ",
        "tab\tinside-the-token-value",
        "newline\ninside-the-token-value",
        "non-ascii-\u00e9-token-value-1234567890",
        "control-\x01-token-value-1234567890",
    ],
)
def test_malformed_tokens_are_rejected(value: str):
    with pytest.raises(AuthConfigurationError):
        resolve_api_token(value)


def test_minimum_length_token_is_accepted():
    token = "a" * MIN_TOKEN_LENGTH
    assert resolve_api_token(token) == token


def test_bearer_credential_parsing():
    assert bearer_credential(f"Bearer {TOKEN}") == TOKEN
    assert bearer_credential(f"bearer {TOKEN}") == TOKEN
    assert bearer_credential(f"BEARER   {TOKEN}  ") == TOKEN
    for header in (None, "", "Bearer", "Bearer   ", TOKEN, f"Basic {TOKEN}", f"Token {TOKEN}"):
        assert bearer_credential(header) is None
    assert bearer_credential(f"Bearer {TOKEN}\nX-Injected: 1") is None


def test_token_comparison_requires_exact_match():
    assert token_matches(TOKEN, TOKEN)
    assert not token_matches(None, TOKEN)
    assert not token_matches("", TOKEN)
    assert not token_matches(TOKEN + "x", TOKEN)
    assert not token_matches(TOKEN[:-1], TOKEN)
    assert not token_matches(OTHER_TOKEN, TOKEN)


# ---------------------------------------------------------------------------
# HTTP behaviour
# ---------------------------------------------------------------------------


def test_default_app_remains_unauthenticated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(TOKEN_ENV_VAR, raising=False)
    app = create_app(str(tmp_path / "open.db"))
    assert app.state.api_token is None
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert client.post("/v1/traces", content=_otlp_proto()).status_code == 200
        spec = client.get("/openapi.json").json()
        assert "security" not in spec


def test_missing_or_wrong_token_is_401_on_api_and_otlp(auth_client: TestClient):
    for headers in (
        {},
        {"Authorization": f"Bearer {OTHER_TOKEN}"},
        {"Authorization": f"Bearer {TOKEN}x"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer "},
        {"Authorization": TOKEN},
        {"Authorization": f"bearer {TOKEN[:-1]}"},
    ):
        api = auth_client.get("/api/v1/health", headers=headers)
        assert api.status_code == 401
        assert api.json() == {"detail": "authentication required"}
        assert api.headers["WWW-Authenticate"] == 'Bearer realm="TraceCarbon"'
        assert api.headers["Cache-Control"] == "no-store"
        assert api.headers["X-Content-Type-Options"] == "nosniff"
        assert api.headers["X-Frame-Options"] == "DENY"
        assert "default-src 'self'" in api.headers["Content-Security-Policy"]
        # The presented credential is never echoed back.
        assert TOKEN not in api.text
        assert OTHER_TOKEN not in api.text

        otlp = auth_client.post(
            "/v1/traces",
            content=_otlp_proto(),
            headers={"content-type": "application/x-protobuf", **headers},
        )
        assert otlp.status_code == 401
        assert otlp.headers["WWW-Authenticate"] == 'Bearer realm="TraceCarbon"'

    # Nothing was stored by the rejected OTLP requests, and the route was not even reached:
    # unknown API paths get 401 without a token and 404 only with one.
    valid = {"Authorization": f"Bearer {TOKEN}"}
    assert auth_client.get("/api/v1/health", headers=valid).json()["storage"]["spans"] == 0
    assert auth_client.get("/api/v1/does-not-exist").status_code == 401
    assert auth_client.get("/api/v1/does-not-exist", headers=valid).status_code == 404
    assert auth_client.get("/api", headers=valid).status_code == 404
    assert auth_client.get("/api").status_code == 401
    assert auth_client.get("/v1").status_code == 401


def test_valid_token_grants_api_and_otlp_access(auth_client: TestClient):
    auth = {"Authorization": f"Bearer {TOKEN}"}
    health = auth_client.get("/api/v1/health", headers=auth)
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    # Scheme matching is case-insensitive and the OTLP protobuf body is parsed normally.
    ingested = auth_client.post(
        "/v1/traces",
        content=_otlp_proto("dd"),
        headers={"content-type": "application/x-protobuf", "Authorization": f"bearer {TOKEN}"},
    )
    assert ingested.status_code == 200
    assert ingested.headers["content-type"].startswith("application/x-protobuf")
    assert auth_client.get("/api/v1/health", headers=auth).json()["storage"]["spans"] == 1

    # Routes that do work (read-only breakdown, allocation policy listing) are reachable.
    assert auth_client.get("/api/v1/allocations/by-service", headers=auth).status_code == 200
    assert auth_client.get("/api/v1/allocation-policies", headers=auth).status_code == 200
    # POST routes require auth too; with it, the validation error is the route's own 422.
    assert auth_client.post("/api/v1/allocations/run", json={"policy": "nope"}).status_code == 401
    assert (
        auth_client.post("/api/v1/allocations/run", headers=auth, json={"policy": "nope"}).status_code == 422
    )
    # Explicit network fetch routes are protected before any request validation or upstream I/O.
    assert auth_client.post("/api/v1/fetch/scaphandre", json={}).status_code == 401
    assert auth_client.post("/api/v1/fetch/scaphandre", headers=auth, json={}).status_code == 422
    assert auth_client.post("/api/v1/fetch/kepler", headers=auth, json={}).status_code == 422


def test_docs_openapi_and_static_ui_stay_public_but_api_needs_token(auth_client: TestClient):
    assert auth_client.get("/").status_code == 200
    assert "TraceCarbon UI" in auth_client.get("/").text
    assert auth_client.get("/docs").status_code == 200
    assert auth_client.get("/redoc").status_code == 200

    spec_response = auth_client.get("/openapi.json")
    assert spec_response.status_code == 200
    spec = spec_response.json()
    scheme = spec["components"]["securitySchemes"]["BearerAuth"]
    assert scheme["type"] == "http"
    assert scheme["scheme"] == "bearer"
    assert spec["security"] == [{"BearerAuth": []}]
    assert TOKEN not in spec_response.text

    # The static UI loads, but its data calls are rejected without the header.
    assert auth_client.get("/api/v1/overview").status_code == 401


def test_explicit_api_token_overrides_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(TOKEN_ENV_VAR, "too-short")
    app = create_app(str(tmp_path / "override.db"), api_token=TOKEN)
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 401
        assert client.get("/api/v1/health", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200

    # An explicit empty string disables auth even when a valid environment token is set.
    monkeypatch.setenv(TOKEN_ENV_VAR, TOKEN)
    open_app = create_app(str(tmp_path / "explicit-off.db"), api_token="")
    with TestClient(open_app) as client:
        assert client.get("/api/v1/health").status_code == 200


@pytest.mark.parametrize("token", ["short", "contains space and is long enough", "x" * 15])
def test_invalid_token_configuration_fails_at_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, token: str
):
    monkeypatch.setenv(TOKEN_ENV_VAR, token)
    db_path = tmp_path / "never-created.db"
    with pytest.raises(ValueError, match=TOKEN_ENV_VAR):
        create_app(str(db_path))
    assert not db_path.exists()


def test_serve_cli_reports_invalid_token_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setenv(TOKEN_ENV_VAR, "short-token")
    code = main(["serve", "--db", str(tmp_path / "cli-auth.db"), "--host", "127.0.0.1", "--port", "0"])
    captured = capsys.readouterr()
    assert code == 2
    assert TOKEN_ENV_VAR in captured.err
    assert "short-token" not in captured.err
    assert not (tmp_path / "cli-auth.db").exists()


def test_serve_mode_reads_token_from_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # create_app is what `tracecarbon serve` calls; verify the env path picks up the token.
    monkeypatch.delenv(TOKEN_ENV_VAR, raising=False)
    monkeypatch.setenv(TOKEN_ENV_VAR, TOKEN)
    app = create_app(str(tmp_path / "serve.db"))
    assert app.state.api_token == TOKEN
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 401
        assert client.get("/api/v1/health", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def test_auth_does_not_change_stored_span_or_observation_content(auth_client: TestClient):
    """Authentication is a transport gate: accepted payloads are processed unchanged."""

    auth = {"Authorization": f"Bearer {TOKEN}"}
    response = auth_client.post(
        "/v1/traces",
        content=_otlp_proto("ee"),
        headers={"content-type": "application/x-protobuf", **auth},
    )
    assert response.status_code == 200
    trace = auth_client.get(f"/api/v1/traces/{'ee' * 16}", headers=auth).json()
    assert trace["span_count"] == 1
    assert trace["spans"][0]["span"]["service_name"] == "checkout"
