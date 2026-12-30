"""Shared adapter types and metadata."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, timedelta, timezone, tzinfo
from typing import Any

from ..schemas import ResourceIdentity


class AdapterError(ValueError):
    """The imported content was not valid for the selected adapter."""


_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


def parse_utc_offset(value: str) -> timezone:
    """Parse a UTC offset such as ``+05:30``, ``-0700`` or ``Z`` into a fixed timezone.

    Used only for source timestamps that carry no offset of their own (for example
    CodeCarbon writes ``datetime.now()`` as local wall-clock time). Raises
    :class:`AdapterError` for anything outside -14:00..+14:00 or malformed.
    """
    text = value.strip()
    if text.upper() in ("Z", "UTC"):
        return UTC
    match = _OFFSET_RE.match(text)
    if not match:
        raise AdapterError(f"invalid utc_offset {value!r}; expected Z or ±HH:MM (for example +05:30)")
    sign = 1 if match.group(1) == "+" else -1
    hours = int(match.group(2))
    minutes = int(match.group(3))
    if hours > 14 or minutes > 59 or (hours == 14 and minutes != 0):
        raise AdapterError(f"utc_offset {value!r} is outside the valid range -14:00..+14:00")
    return timezone(sign * timedelta(hours=hours, minutes=minutes))


@dataclass
class ImportOptions:
    """Identity supplied by the importer when the source file lacks it."""

    host_name: str | None = None
    host_id: str | None = None
    container_id: str | None = None
    container_name: str | None = None
    k8s_pod_name: str | None = None
    k8s_namespace: str | None = None
    service_name: str | None = None
    process_pid: int | None = None
    source_version: str | None = None
    source_file: str | None = None
    metric: str | None = None
    zone: str | None = "package"
    # Timezone assumed for timezone-less timestamps in the source (Z or ±HH:MM).
    # None keeps the historical behaviour of treating naive timestamps as UTC.
    utc_offset: str | None = None
    # Extra provenance merged into the adapter's raw_reference.extra by adapters that support it.
    raw_extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.utc_offset is not None:
            parse_utc_offset(self.utc_offset)

    def source_tz(self) -> tzinfo:
        """Timezone to apply to timezone-less source timestamps (UTC when unset)."""
        return parse_utc_offset(self.utc_offset) if self.utc_offset is not None else UTC

    def target(self, **extra: object) -> ResourceIdentity:
        data: dict[str, object] = {
            "host_name": self.host_name,
            "host_id": self.host_id,
            "container_id": self.container_id,
            "container_name": self.container_name,
            "k8s_pod_name": self.k8s_pod_name,
            "k8s_namespace": self.k8s_namespace,
            "service_name": self.service_name,
            "process_pid": self.process_pid,
        }
        data = {k: v for k, v in data.items() if v is not None}
        for key, value in extra.items():
            if value is not None and key not in data:
                data[key] = value
        return ResourceIdentity.model_validate(data)

    def has_identity(self) -> bool:
        return any(
            v is not None
            for v in (
                self.host_name,
                self.host_id,
                self.container_id,
                self.container_name,
                self.k8s_pod_name,
                self.service_name,
            )
        )


@dataclass(frozen=True)
class AdapterInfo:
    id: str
    name: str
    kind: str  # "import" | "receiver" | "planned"
    status: str  # "available" | "planned"
    source: str
    source_version_checked: str | None
    license: str
    capabilities: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    required_permissions: list[str] = field(default_factory=list)
    sample_command: str | None = None
    documentation_url: str | None = None


ADAPTER_REGISTRY: dict[str, AdapterInfo] = {}


def register(info: AdapterInfo) -> AdapterInfo:
    ADAPTER_REGISTRY[info.id] = info
    return info


def adapter_info() -> list[dict[str, object]]:
    return [
        {
            "id": i.id,
            "name": i.name,
            "kind": i.kind,
            "status": i.status,
            "source": i.source,
            "source_version_checked": i.source_version_checked,
            "license": i.license,
            "capabilities": i.capabilities,
            "limitations": i.limitations,
            "required_permissions": i.required_permissions,
            "sample_command": i.sample_command,
            "documentation_url": i.documentation_url,
        }
        for i in ADAPTER_REGISTRY.values()
    ]
