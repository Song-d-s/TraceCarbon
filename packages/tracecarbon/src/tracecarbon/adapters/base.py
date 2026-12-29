"""Shared adapter types and metadata."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..schemas import ResourceIdentity


class AdapterError(ValueError):
    """The imported content was not valid for the selected adapter."""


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
    # Extra provenance merged into the adapter's raw_reference.extra by adapters that support it.
    raw_extra: dict[str, Any] = field(default_factory=dict)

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
