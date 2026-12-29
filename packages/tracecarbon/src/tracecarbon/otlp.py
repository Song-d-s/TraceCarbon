"""OTLP trace ingestion: protobuf and JSON decoding into TraceCarbon span records.

We reuse the official ``opentelemetry-proto`` definitions (OTLP v1.12.0) instead of
hand-rolling the wire format. Both ``application/x-protobuf`` and ``application/json``
bodies of ``ExportTraceServiceRequest`` are accepted, exactly like an OTLP/HTTP receiver.
"""

from __future__ import annotations

import base64
import json
import re
import zlib
from datetime import UTC
from typing import Any

from google.protobuf import json_format
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status

from .schemas import (
    OTEL_RESOURCE_ATTRIBUTE_MAP,
    ResourceIdentity,
    SpanKind,
    SpanRecord,
    utcnow,
)

__all__ = [
    "DEFAULT_SPAN_ATTRIBUTE_ALLOWLIST",
    "OtlpParseError",
    "RedactionPolicy",
    "parse_otlp_request",
]

MAX_ATTRIBUTE_STRING = 512
# Upper bound on a decoded OTLP request body. The API overrides this with
# TRACECARBON_MAX_OTLP_BYTES; the default keeps direct callers bounded too.
MAX_OTLP_BODY_BYTES = 25 * 1024 * 1024

# Default privacy posture: span attributes are stored only when allow-listed.
# Resource attributes carry identity and are redacted by key instead.
DEFAULT_SPAN_ATTRIBUTE_ALLOWLIST: frozenset[str] = frozenset(
    {
        "http.request.method",
        "http.route",
        "http.response.status_code",
        "http.response.body.size",
        "url.path",
        "url.full",
        "url.scheme",
        "server.address",
        "server.port",
        "client.address",
        "rpc.system",
        "rpc.service",
        "rpc.method",
        "db.system",
        "db.operation.name",
        "db.collection.name",
        "messaging.system",
        "messaging.operation.type",
        "messaging.destination.name",
        "code.function",
        "code.namespace",
        "error.type",
        "exception.type",
        "peer.service",
        "tracecarbon.cpu_time_ms",
        "tracecarbon.workload",
        "http.method",
        "http.status_code",
        "http.target",
    }
)

# Resource attributes keep identity (the ResourceIdentity field map) plus SDK provenance.
DEFAULT_RESOURCE_ATTRIBUTE_ALLOWLIST: frozenset[str] = frozenset(OTEL_RESOURCE_ATTRIBUTE_MAP) | frozenset(
    {
        "telemetry.sdk.name",
        "telemetry.sdk.language",
        "telemetry.sdk.version",
        "telemetry.auto.version",
    }
)

_SENSITIVE_KEY = re.compile(
    r"(password|passwd|secret|token|authorization|cookie|api[_.-]?key|session[_.-]?id|credit[_.-]?card|ssn|e-?mail)",
    re.IGNORECASE,
)


class OtlpParseError(ValueError):
    """The request body was not a valid OTLP trace export."""


class RedactionPolicy:
    """Controls which span/resource attributes are persisted."""

    def __init__(
        self,
        allowlist: frozenset[str] | None = None,
        store_all_attributes: bool = False,
        extra_sensitive_patterns: list[str] | None = None,
    ) -> None:
        self.allowlist = allowlist or DEFAULT_SPAN_ATTRIBUTE_ALLOWLIST
        self.resource_allowlist = DEFAULT_RESOURCE_ATTRIBUTE_ALLOWLIST
        self.store_all_attributes = store_all_attributes
        patterns = [_SENSITIVE_KEY.pattern, *(extra_sensitive_patterns or [])]
        self.sensitive = re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE)

    def is_sensitive(self, key: str) -> bool:
        return bool(self.sensitive.search(key))

    def span_attribute_kept(self, key: str) -> bool:
        if self.is_sensitive(key):
            return False
        return self.store_all_attributes or key in self.allowlist

    def resource_attribute_kept(self, key: str) -> bool:
        if self.is_sensitive(key):
            return False
        return self.store_all_attributes or key in self.resource_allowlist

    def clean_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return (
                value if len(value) <= MAX_ATTRIBUTE_STRING else value[:MAX_ATTRIBUTE_STRING] + "…[truncated]"
            )
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        text = json.dumps(value, default=str, sort_keys=True)
        return text if len(text) <= MAX_ATTRIBUTE_STRING else text[:MAX_ATTRIBUTE_STRING] + "…[truncated]"


def _any_value(value: Any) -> Any:
    """Convert an OTLP AnyValue protobuf message into a plain Python value."""
    kind = value.WhichOneof("value")
    if kind is None:
        return None
    if kind == "string_value":
        return value.string_value
    if kind == "bool_value":
        return value.bool_value
    if kind == "int_value":
        return int(value.int_value)
    if kind == "double_value":
        return float(value.double_value)
    if kind == "bytes_value":
        return value.bytes_value.hex()
    if kind == "array_value":
        return [_any_value(v) for v in value.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: _any_value(kv.value) for kv in value.kvlist_value.values}
    return None


def _attrs(items: Any) -> dict[str, Any]:
    return {kv.key: _any_value(kv.value) for kv in items}


_KIND_NAMES: dict[int, str] = {
    0: SpanKind.unspecified.value,
    1: SpanKind.internal.value,
    2: SpanKind.server.value,
    3: SpanKind.client.value,
    4: SpanKind.producer.value,
    5: SpanKind.consumer.value,
}
_STATUS_NAMES: dict[int, str] = {
    Status.STATUS_CODE_UNSET: "STATUS_CODE_UNSET",
    Status.STATUS_CODE_OK: "STATUS_CODE_OK",
    Status.STATUS_CODE_ERROR: "STATUS_CODE_ERROR",
}


def _resource_identity(resource_attrs: dict[str, Any]) -> ResourceIdentity:
    data: dict[str, Any] = {}
    for otel_key, field in OTEL_RESOURCE_ATTRIBUTE_MAP.items():
        if otel_key in resource_attrs and resource_attrs[otel_key] is not None:
            data[field] = resource_attrs[otel_key]
    if "process_pid" in data:
        try:
            data["process_pid"] = int(data["process_pid"])
        except (TypeError, ValueError):
            data.pop("process_pid", None)
    return ResourceIdentity(**data)


def _parse_protobuf(body: bytes) -> ExportTraceServiceRequest:
    request = ExportTraceServiceRequest()
    try:
        request.ParseFromString(body)
    except Exception as exc:  # protobuf raises DecodeError
        raise OtlpParseError(f"invalid OTLP protobuf payload: {exc}") from exc
    if len(request.resource_spans) == 0 and len(body) > 0:
        # An empty ExportTraceServiceRequest is valid (e.g. collector keepalive), anything else is suspicious.
        raise OtlpParseError("protobuf payload contained no resource spans")
    return request


_HEX_ID_FIELDS = {"traceId": 32, "spanId": 16, "parentSpanId": 16}


def _normalise_json_ids(node: Any) -> Any:
    """OTLP/HTTP JSON encodes traceId/spanId as hex; protobuf JSON expects base64 bytes."""
    if isinstance(node, list):
        return [_normalise_json_ids(item) for item in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        expected_len = _HEX_ID_FIELDS.get(key)
        if expected_len and isinstance(value, str) and re.fullmatch(rf"[0-9a-fA-F]{{{expected_len}}}", value):
            out[key] = base64.b64encode(bytes.fromhex(value)).decode("ascii")
        else:
            out[key] = _normalise_json_ids(value)
    return out


def _parse_json(body: bytes) -> ExportTraceServiceRequest:
    try:
        text = body.decode("utf-8")
        data = json.loads(text) if text.strip() else {}
        data = _normalise_json_ids(data)
        request = json_format.ParseDict(data, ExportTraceServiceRequest(), ignore_unknown_fields=False)
    except Exception as exc:
        raise OtlpParseError(f"invalid OTLP JSON payload: {exc}") from exc
    return request


def _request_to_spans(request: ExportTraceServiceRequest, policy: RedactionPolicy) -> list[SpanRecord]:
    records: list[SpanRecord] = []
    now = utcnow()
    for resource_spans in request.resource_spans:
        raw_resource_attrs = _attrs(resource_spans.resource.attributes)
        resource_attrs = {
            key: policy.clean_value(value)
            for key, value in raw_resource_attrs.items()
            if policy.resource_attribute_kept(key)
        }
        identity = _resource_identity(raw_resource_attrs)
        service_name = identity.service_name or "unknown_service"
        identity.service_name = service_name
        for scope_spans in resource_spans.scope_spans:
            scope = scope_spans.scope
            for span in scope_spans.spans:
                records.append(
                    _convert_span(
                        span, identity, resource_attrs, service_name, scope.name, scope.version, policy, now
                    )
                )
    return records


def _convert_span(
    span: Span,
    identity: ResourceIdentity,
    resource_attrs: dict[str, Any],
    service_name: str,
    scope_name: str,
    scope_version: str,
    policy: RedactionPolicy,
    now: Any,
) -> SpanRecord:
    if not span.trace_id or not span.span_id:
        raise OtlpParseError("span is missing trace_id or span_id")
    start = span.start_time_unix_nano
    end = span.end_time_unix_nano
    if end < start:
        raise OtlpParseError(f"span {span.name!r} ends before it starts")
    attrs = {
        key: policy.clean_value(value)
        for key, value in _attrs(span.attributes).items()
        if policy.span_attribute_kept(key)
    }
    duration_ms = (end - start) / 1_000_000.0
    return SpanRecord(
        trace_id=span.trace_id.hex(),
        span_id=span.span_id.hex(),
        parent_span_id=span.parent_span_id.hex() if span.parent_span_id else None,
        name=span.name or "(unnamed span)",
        kind=_KIND_NAMES.get(int(span.kind), SpanKind.unspecified.value),
        service_name=service_name,
        start_time=_ns_to_dt(start),
        end_time=_ns_to_dt(end),
        duration_ms=duration_ms,
        status_code=_STATUS_NAMES.get(int(span.status.code), "STATUS_CODE_UNSET"),
        attributes=attrs,
        resource_attributes=resource_attrs,
        resource=identity,
        scope_name=scope_name or None,
        scope_version=scope_version or None,
        ingested_at=now,
    )


def _ns_to_dt(ns: int) -> Any:
    from datetime import datetime

    return datetime.fromtimestamp(ns / 1_000_000_000, tz=UTC)


def _decode_content_encoding(body: bytes, content_encoding: str | None, max_bytes: int) -> bytes:
    """Decode an OTLP/HTTP request body, with gzip support bounded by ``max_bytes``."""
    encodings = [part.strip().lower() for part in (content_encoding or "").split(",") if part.strip()]
    if not encodings or encodings == ["identity"]:
        if len(body) > max_bytes:
            raise OtlpParseError(f"OTLP request body exceeds {max_bytes} bytes")
        return body
    if encodings != ["gzip"]:
        raise OtlpParseError(f"unsupported content encoding {content_encoding!r}; use gzip or identity")
    try:
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        # max_length caps memory even if the payload is a decompression bomb.
        decoded = decompressor.decompress(body, max_bytes + 1)
        if len(decoded) > max_bytes or decompressor.unconsumed_tail:
            raise OtlpParseError(f"decompressed OTLP request exceeds {max_bytes} bytes")
        if not decompressor.eof:
            raise OtlpParseError("invalid gzip OTLP payload: truncated stream")
        decoded += decompressor.flush()
    except zlib.error as exc:
        raise OtlpParseError(f"invalid gzip OTLP payload: {exc}") from exc
    if len(decoded) > max_bytes:
        raise OtlpParseError(f"decompressed OTLP request exceeds {max_bytes} bytes")
    return decoded


def parse_otlp_request(
    body: bytes,
    content_type: str | None = None,
    policy: RedactionPolicy | None = None,
    *,
    content_encoding: str | None = None,
    max_bytes: int = MAX_OTLP_BODY_BYTES,
) -> list[SpanRecord]:
    """Decode an OTLP/HTTP ExportTraceServiceRequest body into span records.

    ``Content-Encoding: gzip`` is supported (the OpenTelemetry Collector's OTLP/HTTP
    exporter uses it by default) and decoded output is capped at ``max_bytes``.
    """
    policy = policy or RedactionPolicy()
    body = _decode_content_encoding(body, content_encoding, max_bytes)
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype == "application/json" or (not ctype and body.lstrip()[:1] in (b"{", b"[")):
        request = _parse_json(body)
    elif ctype in ("application/x-protobuf", "application/protobuf", "application/octet-stream", ""):
        request = _parse_protobuf(body)
    else:
        raise OtlpParseError(
            f"unsupported content type {content_type!r}; use application/x-protobuf or application/json"
        )
    return _request_to_spans(request, policy)
