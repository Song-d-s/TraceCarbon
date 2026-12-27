"""Register integrations that are identified but not implemented in this release."""

from __future__ import annotations

from .base import AdapterInfo, register


def _planned(
    *,
    id: str,
    name: str,
    source: str,
    source_version: str,
    license_name: str,
    capabilities: list[str],
    limitations: list[str],
    required_permissions: list[str],
    documentation_url: str,
) -> None:
    register(
        AdapterInfo(
            id=id,
            name=name,
            kind="planned",
            status="planned",
            source=source,
            source_version_checked=source_version,
            license=license_name,
            capabilities=capabilities,
            limitations=limitations,
            required_permissions=required_permissions,
            sample_command=None,
            documentation_url=documentation_url,
        )
    )


_planned(
    id="scaphandre-prometheus",
    name="Scaphandre (Prometheus / JSON exporter)",
    source="Scaphandre",
    source_version="v1.0.3 (2026-07-17)",
    license_name="Apache-2.0",
    capabilities=[
        "Planned: scrape scaphandre_power_watts / process-scope power series and import them as power windows",
        "Planned: map process or cgroup scope to container identity",
    ],
    limitations=[
        "Not implemented in this release. Scaphandre reads RAPL/powercap or MSR counters on Linux; Windows and "
        "macOS host sensors are not supported by upstream.",
        "Per-process splitting is an estimate derived from CPU time between scrapes.",
    ],
    required_permissions=[
        "Host powercap/RAPL access (often root or a dedicated group) on Linux. TraceCarbon only imports an "
        "exported snapshot today and needs no host permissions itself.",
    ],
    documentation_url="https://github.com/hubblo-org/scaphandre",
)

_planned(
    id="green-metrics-tool-export",
    name="Green Metrics Tool measurement export",
    source="Green Metrics Tool",
    source_version="v5.0 (2026-12-09)",
    license_name="AGPL-3.0 (upstream); TraceCarbon would import exported data only",
    capabilities=[
        "Planned: import container-level energy and machine-wide totals from a GMT measurement export",
        "Planned: keep GMT's machine-wide headline value distinct from its optional per-container estimate",
    ],
    limitations=[
        "Not implemented in this release. GMT orchestrates Docker containers and needs a dedicated Linux host; "
        "it is a scenario measurement tool rather than a live observability agent.",
        "GMT is AGPL-3.0; TraceCarbon must not copy its code into this Apache-2.0 repository.",
    ],
    required_permissions=[
        "Collecting with GMT requires controlling Docker on a measurement machine. Importing an export requires "
        "no elevated permissions in TraceCarbon.",
    ],
    documentation_url="https://docs.green-coding.io/",
)

_planned(
    id="spanergy",
    name="Spanergy post-processing",
    source="Spanergy research artifact (CCGrid 2026)",
    source_version="arXiv:2607.24902 (checked 2026-12-27)",
    license_name="See artifact (Zenodo record 18677258)",
    capabilities=[
        "Research prior art for the concurrent-equal-share allocation implemented here",
        "Planned: optional import of Spanergy-enriched span attributes for comparison",
    ],
    limitations=[
        "Not integrated. Spanergy is a research pipeline that pairs Scaphandre power series with exported traces; "
        "TraceCarbon implements the same equal-share sweep directly and documents it as a policy, not a measurement.",
    ],
    required_permissions=["None currently; no integration is shipped."],
    documentation_url="https://arxiv.org/abs/2607.24902",
)
