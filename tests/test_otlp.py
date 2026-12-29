import gzip
import json

import pytest
from google.protobuf import json_format
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, ArrayValue, KeyValue, KeyValueList
from opentelemetry.proto.resource.v1.resource_pb2 import Resource
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span, Status

from tracecarbon.otlp import (
    DEFAULT_SPAN_ATTRIBUTE_ALLOWLIST,
    OtlpParseError,
    RedactionPolicy,
    parse_otlp_request,
)


def _kv(key: str, value):
    if isinstance(value, bool):
        return KeyValue(key=key, value=AnyValue(bool_value=value))
    if isinstance(value, int):
        return KeyValue(key=key, value=AnyValue(int_value=value))
    if isinstance(value, float):
        return KeyValue(key=key, value=AnyValue(double_value=value))
    if isinstance(value, list):
        return KeyValue(
            key=key, value=AnyValue(array_value=ArrayValue(values=[_kv("", v).value for v in value]))
        )
    if isinstance(value, dict):
        return KeyValue(
            key=key, value=AnyValue(kvlist_value=KeyValueList(values=[_kv(k, v) for k, v in value.items()]))
        )
    return KeyValue(key=key, value=AnyValue(string_value=str(value)))


def build_request(*, bad_window: bool = False) -> ExportTraceServiceRequest:
    resource = Resource(
        attributes=[
            _kv("service.name", "checkout"),
            _kv("service.namespace", "shop"),
            _kv("service.instance.id", "instance-1"),
            _kv("deployment.environment.name", "staging"),
            _kv("host.name", "node-1"),
            _kv("container.id", "docker://ctr-abc"),
            _kv("k8s.pod.name", "checkout-0"),
            _kv("k8s.namespace.name", "shop"),
            _kv("process.pid", 4242),
            _kv("db.password", "hunter2"),
            _kv("cloud.account.id", "1234567890"),
        ]
    )
    start_ns = 1_772_366_400_000_000_000  # 2026-03-01T12:00:00Z
    root = Span(
        trace_id=bytes.fromhex("aa" * 16),
        span_id=bytes.fromhex("11" * 8),
        name="POST /api/checkout",
        kind=Span.SPAN_KIND_SERVER,
        start_time_unix_nano=start_ns,
        end_time_unix_nano=start_ns + (1_500_000_000 if not bad_window else -1),
        attributes=[
            _kv("http.request.method", "POST"),
            _kv("http.route", "/api/checkout"),
            _kv("http.response.status_code", 201),
            _kv("custom.cart_id", "cart-1"),
            _kv("user.email", "shopper@example.com"),
            _kv("authorization", "Bearer secret-token"),
            _kv("long.note", None) if False else _kv("tracecarbon.workload", "x" * 600),
            _kv("tags", ["a", "b"]),
        ],
        status=Status(code=Status.STATUS_CODE_OK),
    )
    child = Span(
        trace_id=bytes.fromhex("aa" * 16),
        span_id=bytes.fromhex("22" * 8),
        parent_span_id=bytes.fromhex("11" * 8),
        name="charge_payment",
        kind=Span.SPAN_KIND_CLIENT,
        start_time_unix_nano=start_ns + 200_000_000,
        end_time_unix_nano=start_ns + 1_000_000_000,
        attributes=[_kv("rpc.system", "http"), _kv("api_key", "sk-secret"), _kv("custom.debug", True)],
        status=Status(code=Status.STATUS_CODE_ERROR),
    )
    return ExportTraceServiceRequest(
        resource_spans=[
            ResourceSpans(
                resource=resource,
                scope_spans=[
                    ScopeSpans(
                        scope={"name": "opentelemetry.instrumentation.fastapi", "version": "0.50b0"},
                        spans=[root, child],
                    )
                ],
            )
        ]
    )


def test_protobuf_parsing_maps_spans_and_resource_identity():
    body = build_request().SerializeToString()
    spans = parse_otlp_request(body, "application/x-protobuf")
    assert len(spans) == 2
    root, child = spans
    assert root.trace_id == "aa" * 16
    assert root.span_id == "11" * 8
    assert child.parent_span_id == "11" * 8
    assert root.name == "POST /api/checkout"
    assert root.kind == "SPAN_KIND_SERVER"
    assert child.kind == "SPAN_KIND_CLIENT"
    assert root.status_code == "STATUS_CODE_OK"
    assert child.status_code == "STATUS_CODE_ERROR"
    assert root.duration_ms == pytest.approx(1500.0)
    assert root.start_time.isoformat() == "2026-03-01T12:00:00+00:00"
    assert root.service_name == "checkout"
    assert root.resource.service_name == "checkout"
    assert root.resource.service_namespace == "shop"
    assert root.resource.service_instance_id == "instance-1"
    assert root.resource.deployment_environment == "staging"
    assert root.resource.host_name == "node-1"
    assert root.resource.container_id == "ctr-abc"  # docker:// prefix stripped
    assert root.resource.k8s_pod_name == "checkout-0"
    assert root.resource.k8s_namespace == "shop"
    assert root.resource.process_pid == 4242
    assert root.scope_name == "opentelemetry.instrumentation.fastapi"
    assert root.scope_version == "0.50b0"


def test_sensitive_resource_attributes_are_not_persisted():
    spans = parse_otlp_request(build_request().SerializeToString(), "application/x-protobuf")
    root = spans[0]
    assert "db.password" not in root.resource_attributes
    assert "cloud.account.id" not in root.resource_attributes  # not allow-listed in identity map
    assert root.resource_attributes["service.name"] == "checkout"


def test_span_attribute_allowlist_and_sensitive_keys():
    root, child = parse_otlp_request(build_request().SerializeToString(), "application/x-protobuf")
    assert set(root.attributes) == {
        "http.request.method",
        "http.route",
        "http.response.status_code",
        "tracecarbon.workload",
    }
    assert "custom.cart_id" not in root.attributes
    assert "user.email" not in root.attributes
    assert "authorization" not in root.attributes
    assert root.attributes["tracecarbon.workload"].endswith("…[truncated]")
    assert len(root.attributes["tracecarbon.workload"]) == 512 + len("…[truncated]")
    assert set(child.attributes) == {"rpc.system"}
    assert "api_key" not in child.attributes
    assert "custom.debug" not in child.attributes


def test_store_all_attributes_still_drops_secrets():
    policy = RedactionPolicy(store_all_attributes=True)
    root, child = parse_otlp_request(build_request().SerializeToString(), "application/x-protobuf", policy)
    assert "custom.cart_id" in root.attributes
    assert "custom.debug" in child.attributes
    for key in ("user.email", "authorization", "api_key"):
        assert key not in root.attributes and key not in child.attributes


def test_extra_sensitive_patterns_and_custom_allowlist():
    policy = RedactionPolicy(
        allowlist=frozenset({"custom.cart_id", "custom.debug"}), extra_sensitive_patterns=[r"cart[_.-]?id"]
    )
    root, child = parse_otlp_request(build_request().SerializeToString(), "application/x-protobuf", policy)
    assert root.attributes == {}
    assert child.attributes == {"custom.debug": True}
    assert "http.request.method" in DEFAULT_SPAN_ATTRIBUTE_ALLOWLIST


def test_json_parsing_matches_protobuf():
    message = build_request()
    body = json_format.MessageToJson(message).encode("utf-8")
    spans_json = parse_otlp_request(body, "application/json")
    spans_proto = parse_otlp_request(message.SerializeToString(), "application/x-protobuf")
    assert [s.span_id for s in spans_json] == [s.span_id for s in spans_proto]
    root = spans_json[0]
    assert root.trace_id == "aa" * 16
    assert root.attributes["http.response.status_code"] == 201
    assert root.resource.container_id == "ctr-abc"
    assert root.duration_ms == pytest.approx(1500.0)


def test_json_sniffed_when_content_type_missing():
    body = json_format.MessageToJson(build_request()).encode("utf-8")
    spans = parse_otlp_request(body, None)
    assert len(spans) == 2


def test_empty_json_object_is_an_empty_export():
    assert parse_otlp_request(b"{}", "application/json") == []


def test_invalid_payloads_raise_parse_error():
    with pytest.raises(OtlpParseError, match="protobuf"):
        parse_otlp_request(b"\xff\xff\xff\xffnot protobuf", "application/x-protobuf")
    with pytest.raises(OtlpParseError, match="JSON"):
        parse_otlp_request(b"{not json", "application/json")
    with pytest.raises(OtlpParseError, match="unsupported content type"):
        parse_otlp_request(b"hello", "text/plain")
    with pytest.raises(OtlpParseError, match="no resource spans"):
        parse_otlp_request(b"\x08\x01", "application/x-protobuf")
    with pytest.raises(OtlpParseError, match="ends before it starts"):
        parse_otlp_request(build_request(bad_window=True).SerializeToString(), "application/x-protobuf")


def test_gzip_encoded_otlp_requests_are_decoded():
    message = build_request()
    proto = gzip.compress(message.SerializeToString())
    spans = parse_otlp_request(proto, "application/x-protobuf", content_encoding="gzip")
    assert len(spans) == 2
    assert spans[0].trace_id == "aa" * 16

    body = gzip.compress(json_format.MessageToJson(message).encode("utf-8"))
    spans_json = parse_otlp_request(body, "application/json", content_encoding="gzip")
    assert [s.span_id for s in spans_json] == [s.span_id for s in spans]

    identity = parse_otlp_request(
        message.SerializeToString(), "application/x-protobuf", content_encoding="identity"
    )
    assert len(identity) == 2


def test_encoded_otlp_requests_are_validated_and_bounded():
    message = build_request()
    compressed = gzip.compress(message.SerializeToString())

    with pytest.raises(OtlpParseError, match="unsupported content encoding"):
        parse_otlp_request(compressed, "application/x-protobuf", content_encoding="br")
    with pytest.raises(OtlpParseError, match="invalid gzip"):
        parse_otlp_request(b"not gzip at all", "application/x-protobuf", content_encoding="gzip")
    with pytest.raises(OtlpParseError, match="invalid gzip"):
        parse_otlp_request(compressed[:-4], "application/x-protobuf", content_encoding="gzip")

    # A small compressed payload that expands past the limit must be rejected, not buffered.
    bomb = gzip.compress(b"x" * 5000)
    with pytest.raises(OtlpParseError, match="exceeds 64 bytes"):
        parse_otlp_request(bomb, "application/x-protobuf", content_encoding="gzip", max_bytes=64)
    with pytest.raises(OtlpParseError, match="exceeds 8 bytes"):
        parse_otlp_request(
            message.SerializeToString(), "application/x-protobuf", content_encoding="identity", max_bytes=8
        )


def test_json_with_unknown_fields_is_rejected():
    body = json.dumps({"resourceSpans": [], "somethingElse": 1}).encode()
    with pytest.raises(OtlpParseError):
        parse_otlp_request(body, "application/json")


def test_missing_service_name_defaults_to_unknown_service():
    request = ExportTraceServiceRequest(
        resource_spans=[
            ResourceSpans(
                resource=Resource(attributes=[]),
                scope_spans=[
                    ScopeSpans(
                        spans=[
                            Span(
                                trace_id=b"\x01" * 16,
                                span_id=b"\x02" * 8,
                                name="orphan",
                                start_time_unix_nano=1_000_000_000,
                                end_time_unix_nano=2_000_000_000,
                            )
                        ]
                    )
                ],
            )
        ]
    )
    spans = parse_otlp_request(request.SerializeToString(), "application/x-protobuf")
    assert spans[0].service_name == "unknown_service"
    assert spans[0].kind == "SPAN_KIND_UNSPECIFIED"
    assert spans[0].status_code == "STATUS_CODE_UNSET"
