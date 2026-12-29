"""Kepler Prometheus metrics import adapter.

Verified against Kepler v0.14.3 metrics documentation (docs/user/metrics.md, checked
2026-12-27) and release v0.14.3 (2026-12-04).

Kepler exports cumulative energy counters such as ``kepler_container_cpu_joules_total``
with labels ``container_id``, ``container_name``, ``zone``, ``pod_id`` and a constant
label ``node_name``. TraceCarbon parses Prometheus text exposition snapshots, groups
samples by series and converts consecutive cumulative counter values into window energy
(delta joules over ``[t_i, t_{i+1})``). Counter resets (negative deltas) are skipped.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime

from ..schemas import (
    EvidenceClass,
    MeasurementMethod,
    MeasurementObservation,
    MeasurementType,
    QualityAssessment,
    QualityGrade,
    RawReference,
    ResourceIdentity,
)
from .base import AdapterError, AdapterInfo, ImportOptions, register

SOURCE = "kepler"
ADAPTER_ID = "kepler-prometheus"

INFO = register(
    AdapterInfo(
        id=ADAPTER_ID,
        name="Kepler Prometheus metrics (container energy counters)",
        kind="import",
        status="available",
        source="Kepler (CNCF)",
        source_version_checked="v0.14.3 (2026-12-04)",
        license="Apache-2.0",
        capabilities=[
            "Parses Prometheus text exposition snapshots for a container-level Kepler counter",
            "Default metric: kepler_container_cpu_joules_total, zone label 'package'",
            "Converts consecutive counter samples into delta-joule window observations",
            "Maps container_id/container_name/node_name labels to resource identity",
        ],
        limitations=[
            "Requires at least two scrapes with timestamps per series to turn a cumulative counter into window energy.",
            "Kepler reports hardware-metered energy (RAPL etc.) but container shares are derived by Kepler; "
            "they are not a per-request measurement.",
            "RAPL zones overlap; only one zone is imported per run (default 'package').",
            "Kepler 0.10+ has no separate DRAM metric; DRAM is a zone of CPU metrics when exposed.",
            "Only Linux hosts exposing RAPL/powercap or another supported meter produce these metrics.",
        ],
        required_permissions=[
            "Import needs file read access only. Collecting Kepler metrics on a cluster requires deploying the "
            "Kepler DaemonSet with its documented host /sys and /proc access; no cloud API is used.",
        ],
        sample_command=(
            "tracecarbon import kepler-prometheus kepler_snapshot.txt --service storefront "
            "--metric kepler_container_cpu_joules_total --zone package"
        ),
        documentation_url="https://sustainable-computing.io/design/metrics/",
    )
)

_LIMITATIONS = [
    "Container-level energy is derived by Kepler from hardware meters; it is not a per-request measurement.",
    "RAPL zones overlap (package contains core and uncore); a single zone is imported to avoid double counting.",
    "Cumulative counters are converted by delta between consecutive scrapes; resets and first samples are skipped.",
    "Kepler reports hardware-metered energy only; unsupported hardware exposes no series at all.",
]

_SAMPLE = re.compile(
    r"^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(?P<labels>[^}]*)\})?\s+(?P<value>\S+)(?:\s+(?P<ts>-?\d+))?\s*$"
)
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"((?:[^"\\]|\\.)*)"')


def _unescape(value: str) -> str:
    # Prometheus text exposition escapes only \\, \" and \n. Unescape in one pass so a
    # literal backslash followed by 'n' round-trips correctly.
    escapes = {"\\": "\\", '"': '"', "n": "\n"}
    out: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value):
            out.append(escapes.get(value[index + 1], value[index + 1]))
            index += 2
        else:
            out.append(char)
            index += 1
    return "".join(out)


def _parse_labels(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    return {m.group(1): _unescape(m.group(2)) for m in _LABEL.finditer(raw)}


def parse_kepler(text: str, options: ImportOptions) -> list[MeasurementObservation]:
    metric = options.metric or "kepler_container_cpu_joules_total"
    zone_filter = options.zone
    series: dict[tuple[tuple[str, str], ...], list[tuple[int, float]]] = defaultdict(list)
    label_cache: dict[tuple[tuple[str, str], ...], dict[str, str]] = {}
    saw_metric = False
    zones_seen: set[str] = set()
    missing_ts = 0

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _SAMPLE.match(line)
        if not match or match.group("name") != metric:
            continue
        saw_metric = True
        labels = _parse_labels(match.group("labels"))
        if zone_filter is not None and labels.get("zone") != zone_filter:
            if "zone" in labels:
                zones_seen.add(labels["zone"])
            continue
        value_text = match.group("value")
        if value_text.lower() in ("nan", "+inf", "-inf", "inf"):
            continue
        ts_text = match.group("ts")
        if ts_text is None:
            missing_ts += 1
            continue
        key = tuple(sorted(labels.items()))
        try:
            value = float(value_text)
            ts_ms = int(ts_text)
        except ValueError:
            continue
        series[key].append((ts_ms, value))
        label_cache[key] = labels

    if not saw_metric:
        raise AdapterError(f"no samples of metric {metric!r} were found in the Prometheus snapshot")
    if not series:
        if missing_ts:
            raise AdapterError(
                f"{missing_ts} sample(s) of {metric!r} have no timestamp; at least two timestamped scrapes "
                "are needed to convert a cumulative counter into window energy"
            )
        raise AdapterError(
            f"no samples of {metric!r} matched zone={zone_filter!r}; zones present in file: "
            f"{', '.join(sorted(zones_seen)) or 'none'}"
        )

    observations: list[MeasurementObservation] = []
    skipped_resets = 0
    skipped_single = 0
    for key, samples in series.items():
        labels = label_cache[key]
        samples.sort(key=lambda x: x[0])
        if len(samples) < 2:
            skipped_single += 1
            continue
        node_name = labels.get("node_name") or labels.get("node")
        container_id = labels.get("container_id")
        container_name = labels.get("container_name")
        # Defaults come from Kepler labels; explicit importer options win.
        identity: dict[str, object] = {}
        if node_name:
            identity["host_name"] = node_name
        if container_id:
            identity["container_id"] = container_id
        if container_name:
            identity["container_name"] = container_name
            identity["k8s_container_name"] = container_name
        for field_name in (
            "host_name",
            "host_id",
            "container_id",
            "container_name",
            "k8s_pod_name",
            "k8s_namespace",
            "service_name",
            "process_pid",
        ):
            value = getattr(options, field_name)
            if value is not None:
                identity[field_name] = value
        target = ResourceIdentity.model_validate(identity)

        for (ts_a, val_a), (ts_b, val_b) in zip(samples, samples[1:], strict=False):
            if ts_b <= ts_a:
                continue
            delta = val_b - val_a
            if delta < 0:
                skipped_resets += 1
                continue
            if delta == 0:
                continue
            start = datetime.fromtimestamp(ts_a / 1000.0, tz=UTC)
            end = datetime.fromtimestamp(ts_b / 1000.0, tz=UTC)
            observations.append(
                MeasurementObservation(
                    source=SOURCE,
                    source_version=options.source_version,
                    adapter=ADAPTER_ID,
                    measurement_type=MeasurementType.energy,
                    value=delta,
                    unit="J",
                    target=target.model_copy(deep=True),
                    period_start=start,
                    period_end=end,
                    sampled_at=start,
                    direct_measurement=True,
                    method=MeasurementMethod.measured_hardware_counter,
                    evidence_class=EvidenceClass.measured,
                    collection_method=(
                        f"delta of Kepler cumulative counter {metric} (zone={labels.get('zone')!r}) between "
                        "consecutive scrapes"
                    ),
                    hardware={
                        "node_name": node_name,
                        "zone": labels.get("zone"),
                        "container_name": container_name,
                        "runtime": labels.get("runtime"),
                        "pod_id": labels.get("pod_id"),
                        "metric": metric,
                        "labels": labels,
                    },
                    quality=QualityAssessment(
                        grade=QualityGrade.medium, warnings=[], limitations=list(_LIMITATIONS)
                    ),
                    raw_reference=RawReference(
                        source_file=options.source_file,
                        imported_from=ADAPTER_ID,
                        extra={
                            **options.raw_extra,
                            "metric": metric,
                            "labels": labels,
                            "counter_start_joules": val_a,
                            "counter_end_joules": val_b,
                            "sample_start_ms": ts_a,
                            "sample_end_ms": ts_b,
                        },
                    ),
                )
            )

    if not observations:
        raise AdapterError(
            "no energy deltas could be derived from the Kepler snapshot "
            f"(series with <2 samples: {skipped_single}, counter resets: {skipped_resets})"
        )
    for obs in observations:
        if skipped_resets:
            obs.quality.warnings.append(f"{skipped_resets} counter reset(s) across series were skipped")
    return observations
