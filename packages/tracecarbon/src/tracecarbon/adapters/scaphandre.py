"""Scaphandre Prometheus metrics import adapter.

Verified against Scaphandre **v1.0.3** (released 2026-07-17, checked 2026-12-29):

* ``docs_src/references/metrics.md`` — metric names, units and the labels added with
  ``--containers``.
* ``src/sensors/mod.rs`` — ``get_process_power_consumption_microwatts`` derives a process's
  power from the host's power difference and the process's CPU-usage share between scrapes.
* ``src/exporters/prometheus.rs`` — the Prometheus text exporter. It calls
  ``format_prometheus_metric(name, labels, value)`` **without** the sample timestamp, so a
  raw ``/metrics`` scrape has no time information. Prometheus attaches scrape timestamps
  when it stores, federates or exports samples; this adapter therefore requires timestamped
  samples (milliseconds since the Unix epoch, as in Prometheus text exposition with explicit
  timestamps) and refuses to invent a window for untimestamped scrapes.

Supported metrics:

``scaph_host_energy_microjoules`` (counter, µJ, host scope)
    Raw sensor energy counter. Consecutive timestamped samples are differenced into window
    energy in joules. Recorded as ``measured`` / ``measured_hardware_counter``.

``scaph_host_power_microwatts`` (gauge, µW, host scope)
    Host power reported by Scaphandre (RAPL PSYS when available, otherwise PKG+DRAM plus an
    estimate of other components). Consecutive timestamped samples form constant-power
    windows ``[t_i, t_{i+1})`` using sample ``i`` (left Riemann sum). Recorded as
    ``measured`` / ``measured_platform_telemetry``.

``scaph_process_power_consumption_microwatts`` (gauge, µW, process scope)
    Scaphandre's per-process power is a derived share of host power based on CPU-use
    percentage, not a per-process sensor reading. It is recorded as ``estimated`` /
    ``modeled_estimate`` with ``direct_measurement=False`` and quality ``low``.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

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

SOURCE = "scaphandre"
ADAPTER_ID = "scaphandre-prometheus"
JSON_ADAPTER_ID = "scaphandre-json"

METRIC_HOST_ENERGY = "scaph_host_energy_microjoules"
METRIC_HOST_POWER = "scaph_host_power_microwatts"
METRIC_PROCESS_POWER = "scaph_process_power_consumption_microwatts"
SUPPORTED_METRICS = (METRIC_HOST_ENERGY, METRIC_HOST_POWER, METRIC_PROCESS_POWER)

INFO = register(
    AdapterInfo(
        id=ADAPTER_ID,
        name="Scaphandre Prometheus metrics (host and process power/energy)",
        kind="import",
        status="available",
        source="Scaphandre",
        source_version_checked="v1.0.3 (2026-07-17)",
        license="Apache-2.0",
        capabilities=[
            "Parses Prometheus text exposition snapshots containing timestamped Scaphandre samples",
            "scaph_host_energy_microjoules: counter deltas converted from microjoules to joules as host energy windows",
            "scaph_host_power_microwatts: gauge converted from microwatts to watts, held constant over [t_i, t_i+1)",
            "scaph_process_power_consumption_microwatts: gauge converted to watts with pid/exe and optional "
            "container or Kubernetes labels mapped to resource identity",
            "Optional --metric filter; by default every supported Scaphandre metric present is imported",
            "Host telemetry stays measured; per-process power is recorded as an estimated, modelled share",
        ],
        limitations=[
            "Requires at least two timestamped samples per series. Scaphandre's own /metrics endpoint emits "
            "no sample timestamps; use a Prometheus-stored, federated or exported snapshot that carries "
            "millisecond timestamps.",
            "Linux only upstream: sensors are RAPL/powercap or MSR based; Windows and macOS hosts expose no "
            "such series.",
            "scaph_process_power_consumption_microwatts is estimated by Scaphandre as host power delta × the "
            "process's CPU usage share between scrapes. It is not a per-process sensor measurement and "
            "inherits any host-power error.",
            "scaph_host_power_microwatts uses RAPL PSYS when available, otherwise PKG+DRAM plus an estimate of "
            "other components, so 'host power' is not purely CPU power.",
            "Gauge windows use the left sample's value as constant power over [t_i, t_i+1); the last sample is "
            "dropped and long sampling gaps are flagged.",
            "Scaphandre's free-form cmdline label and any label whose key looks credential-like are redacted "
            "before storage.",
        ],
        required_permissions=[
            "Import needs file read access only. Collecting with Scaphandre on Linux needs host RAPL/powercap or "
            "MSR access (often root or a dedicated group) and, for container labels, access to the "
            "Docker/Kubernetes API via --containers; TraceCarbon itself needs no host permissions.",
        ],
        sample_command=("tracecarbon import scaphandre-prometheus scaphandre_snapshot.txt --host demo-host"),
        documentation_url="https://github.com/hubblo-org/scaphandre/blob/v1.0.3/docs_src/references/metrics.md",
    )
)

INFO_JSON = register(
    AdapterInfo(
        id=JSON_ADAPTER_ID,
        name="Scaphandre JSON exporter (host and process power)",
        kind="import",
        status="available",
        source="Scaphandre",
        source_version_checked="v1.0.3 (2026-07-17)",
        license="Apache-2.0",
        capabilities=[
            "Parses the JSON array written by Scaphandre's JSON exporter for a bounded run",
            "host.consumption in microwatts becomes host power in watts over [t_i, t_i+1), recorded "
            "as measured platform telemetry",
            "consumers[].consumption in microwatts becomes per-process (and optional container) power "
            "in watts over [t_i, t_i+1), recorded as an estimated modelled share",
            "Consumer container metadata (id, name, runtime, scheduler) and pid/exe map to resource identity",
            "Optional --metric filter for scaph_host_power_microwatts or "
            "scaph_process_power_consumption_microwatts",
        ],
        limitations=[
            "Expects one complete JSON array of reports, as written after a timed run or a clean Ctrl+C. "
            "A file still being appended to is not valid JSON until the closing bracket is written.",
            "Each report is a gauge sample, not a counter: the left sample is held constant over "
            "[t_i, t_i+1) and the final sample is dropped because its duration is unknown.",
            "Linux only upstream: sensors are RAPL/powercap or MSR based; Windows and macOS hosts expose no "
            "such series.",
            "consumers[].consumption is Scaphandre's modelled per-process share (host power delta x CPU "
            "usage share between scrapes), not a per-process sensor measurement.",
            "Scaphandre reports only the top N consumers per report (default 10); processes outside that "
            "set in one report have no sample for that interval and their missing power is not invented.",
            "The exporter repeats the full cmdline and container fields in every report. cmdline is always "
            "redacted before storage; pid reuse can still misattribute a process series.",
        ],
        required_permissions=[
            "Import needs file read access only. Producing the JSON export with Scaphandre needs the same "
            "Linux host sensor permissions as the Prometheus exporter (often root or a dedicated group); "
            "TraceCarbon itself needs no host permissions.",
        ],
        sample_command=("tracecarbon import scaphandre-json scaphandre_export.json --host demo-host"),
        documentation_url="https://github.com/hubblo-org/scaphandre/blob/v1.0.3/src/exporters/json.rs",
    )
)

_HOST_ENERGY_LIMITATIONS = [
    "Host-scoped energy from Scaphandre's sensor counter: RAPL/powercap or MSR platform telemetry, "
    "not a per-process or per-request measurement.",
    "Cumulative counter is converted by delta between consecutive timestamped samples; resets (negative "
    "deltas) and zero deltas are skipped.",
    "Per-process shares require the separate scaph_process_* metric and are estimates derived from CPU time.",
    "Linux only upstream; unsupported hardware exposes no such series.",
]

_HOST_POWER_LIMITATIONS = [
    "Host-scoped power gauge converted from microwatts. Scaphandre derives it from RAPL PSYS when available, "
    "otherwise PKG+DRAM plus an estimate of other components; it is platform telemetry, not a per-request "
    "or per-process measurement.",
    "The left gauge sample is treated as constant power over [sample_i, sample_i+1); the final sample is "
    "dropped because its duration is unknown.",
    "A raw Scaphandre /metrics scrape has no timestamps; samples must come from a Prometheus-stored, "
    "federated or exported series.",
    "Linux only upstream; unsupported hardware exposes no such series.",
]

_PROCESS_POWER_LIMITATIONS = [
    "Estimated, not measured per process: Scaphandre computes process power as host power delta × the "
    "process's CPU usage share between scrapes. It is a modelled attribution that assumes CPU use explains "
    "the share and inherits any host-power error.",
    "The left gauge sample is treated as constant power over [sample_i, sample_i+1); the final sample is "
    "dropped because its duration is unknown.",
    "Identity comes from Scaphandre labels (pid, exe) and, with --containers, container or Kubernetes "
    "labels; PID reuse or missing cgroup labels can misattribute a series.",
    "A raw Scaphandre /metrics scrape has no timestamps; samples must come from a Prometheus-stored, "
    "federated or exported series.",
    "Linux only upstream; unsupported hardware exposes no such series.",
]

_JSON_HOST_POWER_LIMITATIONS = [
    "Host-scoped power gauge from Scaphandre's JSON export, converted from microwatts to watts. "
    "Scaphandre derives it from RAPL PSYS when available, otherwise PKG+DRAM plus an estimate of "
    "other components; it is platform telemetry, not a per-request or per-process measurement.",
    "The left report sample is treated as constant power over [sample_i, sample_i+1); the final "
    "report's host sample is dropped because its duration is unknown.",
    "Only one host series exists in a JSON export; identify it with --host or another explicit "
    "identity option.",
    "Linux only upstream; unsupported hardware exposes no such series.",
]

_JSON_PROCESS_POWER_LIMITATIONS = [
    "Estimated, not measured per process: Scaphandre computes consumers[].consumption as host power "
    "delta x the process's CPU usage share between scrapes. It is a modelled attribution that "
    "assumes CPU use explains the share and inherits any host-power error.",
    "The left report sample is treated as constant power over [sample_i, sample_i+1); the final "
    "report's sample for a consumer is dropped because its duration is unknown.",
    "Scaphandre reports only the top consumers per report (default 10). A consumer missing from one "
    "report simply has no window for that interval; no value is interpolated.",
    "Identity comes from the consumer record (pid, exe, container id/name). PID reuse or missing "
    "container metadata can misattribute a series.",
    "Linux only upstream; unsupported hardware exposes no such series.",
]

_MICRO = 1_000_000.0

_SAMPLE = re.compile(
    r"^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)"
    r'(?:\{(?P<labels>(?:"(?:[^"\\]|\\.)*"|[^}])*)\})?'
    r"\s+(?P<value>\S+)(?:\s+(?P<ts>-?\d+))?\s*$"
)
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"((?:[^"\\]|\\.)*)"')

# Labels whose values are never stored verbatim. Scaphandre's `cmdline` is a full
# command line (which can contain credentials) and container labels are user-defined.
_SENSITIVE_LABEL_PARTS = (
    "cmdline",
    "command",
    "secret",
    "token",
    "password",
    "passwd",
    "credential",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
)

_OPTION_FIELDS = (
    "host_name",
    "host_id",
    "container_id",
    "container_name",
    "k8s_pod_name",
    "k8s_namespace",
    "service_name",
    "process_pid",
)

_HARDWARE_LABEL_KEYS = (
    "value_source",
    "exe",
    "pid",
    "container_scheduler",
    "container_runtime",
    "container_names",
    "kubernetes_node_name",
    "kubernetes_pod_name",
    "kubernetes_pod_namespace",
)


@dataclass
class _Sample:
    ts_ms: int
    value: float
    line: int


def _unescape(value: str) -> str:
    return value.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")


def _parse_labels(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    return {m.group(1): _unescape(m.group(2)) for m in _LABEL.finditer(raw)}


def _sanitize_labels(labels: dict[str, str]) -> dict[str, str]:
    sanitized: dict[str, str] = {}
    for key, value in labels.items():
        lowered = key.lower()
        if any(part in lowered for part in _SENSITIVE_LABEL_PARTS):
            sanitized[key] = "[redacted]"
        else:
            sanitized[key] = value
    return sanitized


def _resolve_metric_filter(raw: str | None) -> str | None:
    text = (raw or "").strip()
    if text.lower() in ("", "all", "*"):
        return None
    if text in SUPPORTED_METRICS:
        return text
    raise AdapterError(
        f"unsupported Scaphandre metric {text!r}; supported metrics: {', '.join(SUPPORTED_METRICS)} "
        "(omit --metric or use 'all' to import every supported metric present)"
    )


def _identity_from_labels(metric: str, labels: dict[str, str]) -> dict[str, object]:
    identity: dict[str, object] = {}
    container_id = labels.get("container_id")
    if container_id:
        identity["container_id"] = container_id
    container_names = labels.get("container_names")
    if container_names:
        # Scaphandre stores Docker names with a leading '/'; use the first name if several.
        first = container_names.split(",")[0].strip().lstrip("/")
        if first:
            identity["container_name"] = first
    pod_name = labels.get("kubernetes_pod_name")
    if pod_name:
        identity["k8s_pod_name"] = pod_name
    pod_namespace = labels.get("kubernetes_pod_namespace")
    if pod_namespace:
        identity["k8s_namespace"] = pod_namespace
    node_name = labels.get("kubernetes_node_name")
    if node_name:
        identity["k8s_node_name"] = node_name
        identity["host_name"] = node_name
    if metric == METRIC_PROCESS_POWER:
        pid_text = labels.get("pid")
        if pid_text:
            with contextlib.suppress(ValueError):
                identity["process_pid"] = int(pid_text)
    return identity


def _apply_options(identity: dict[str, object], options: ImportOptions) -> None:
    """Explicit importer options override identity derived from labels."""
    for field_name in _OPTION_FIELDS:
        value = getattr(options, field_name)
        if value is not None:
            identity[field_name] = value


def _hardware(labels: dict[str, str], sanitized: dict[str, str], metric: str) -> dict[str, object]:
    hardware: dict[str, object] = {"metric": metric, "labels": sanitized}
    for key in _HARDWARE_LABEL_KEYS:
        value = labels.get(key)
        if value is not None:
            hardware[key] = value
    return hardware


def _timestamp(ts_ms: int) -> datetime:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC)


def parse_scaphandre(text: str, options: ImportOptions) -> list[MeasurementObservation]:
    metric_filter = _resolve_metric_filter(options.metric)

    series: dict[tuple[str, tuple[tuple[str, str], ...]], list[_Sample]] = defaultdict(list)
    labels_cache: dict[tuple[str, tuple[tuple[str, str], ...]], dict[str, str]] = {}
    metrics_present: set[str] = set()
    missing_ts = 0
    nonfinite = 0

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _SAMPLE.match(line)
        if not match:
            continue
        name = match.group("name")
        if name not in SUPPORTED_METRICS:
            continue
        metrics_present.add(name)
        if metric_filter is not None and name != metric_filter:
            continue
        labels = _parse_labels(match.group("labels"))
        value_text = match.group("value")
        if value_text.lower() in ("nan", "+inf", "-inf", "inf"):
            nonfinite += 1
            continue
        try:
            value = float(value_text)
        except ValueError as exc:
            raise AdapterError(f"line {line_no}: invalid value {value_text!r} for {name}") from exc
        if not math.isfinite(value):
            nonfinite += 1
            continue
        if value < 0:
            raise AdapterError(
                f"line {line_no}: negative value {value} for {name}; Scaphandre power/energy samples "
                "must be non-negative"
            )
        ts_text = match.group("ts")
        if ts_text is None:
            missing_ts += 1
            continue
        ts_ms = int(ts_text)
        key = (name, tuple(sorted(labels.items())))
        series[key].append(_Sample(ts_ms=ts_ms, value=value, line=line_no))
        labels_cache[key] = labels

    if metric_filter is not None and metric_filter not in metrics_present:
        raise AdapterError(
            f"no samples of metric {metric_filter!r} were found in the Prometheus snapshot; supported "
            f"Scaphandre metrics present: {', '.join(sorted(metrics_present)) or 'none'}"
        )
    if not metrics_present:
        raise AdapterError(
            "no supported Scaphandre metrics were found in the snapshot; supported metrics: "
            f"{', '.join(SUPPORTED_METRICS)}"
        )
    if not series:
        if missing_ts:
            raise AdapterError(
                f"{missing_ts} sample(s) had no timestamp. Scaphandre's own /metrics exporter emits no sample "
                "timestamps; import a Prometheus-stored, federated or exported snapshot that attaches "
                "millisecond timestamps and contains at least two scrapes per series."
            )
        raise AdapterError(
            "no usable timestamped samples were found for the selected Scaphandre metric(s) "
            f"(non-finite samples skipped: {nonfinite})"
        )

    observations: list[MeasurementObservation] = []
    skipped_single = 0
    skipped_pairs = 0
    resets = 0

    for (metric, _label_key), samples in series.items():
        labels = labels_cache[(metric, _label_key)]
        samples.sort(key=lambda sample: sample.ts_ms)
        if len(samples) < 2:
            skipped_single += 1
            continue

        identity = _identity_from_labels(metric, labels)
        _apply_options(identity, options)
        if not identity:
            raise AdapterError(
                f"{metric} samples carry no host, container or process identity; pass --host (or another "
                "identity option such as --container-id) so the series has a target"
            )
        target = ResourceIdentity.model_validate(identity)
        sanitized = _sanitize_labels(labels)
        hardware = _hardware(labels, sanitized, metric)

        if metric == METRIC_HOST_ENERGY:
            for start_sample, end_sample in zip(samples, samples[1:], strict=False):
                if end_sample.ts_ms <= start_sample.ts_ms:
                    skipped_pairs += 1
                    continue
                delta_uj = end_sample.value - start_sample.value
                if delta_uj < 0:
                    resets += 1
                    continue
                if delta_uj == 0:
                    continue
                start = _timestamp(start_sample.ts_ms)
                end = _timestamp(end_sample.ts_ms)
                interval = (end_sample.ts_ms - start_sample.ts_ms) / 1000.0
                observations.append(
                    MeasurementObservation(
                        source=SOURCE,
                        source_version=options.source_version,
                        adapter=ADAPTER_ID,
                        measurement_type=MeasurementType.energy,
                        value=delta_uj / _MICRO,
                        unit="J",
                        target=target.model_copy(deep=True),
                        period_start=start,
                        period_end=end,
                        sampled_at=start,
                        direct_measurement=True,
                        method=MeasurementMethod.measured_hardware_counter,
                        evidence_class=EvidenceClass.measured,
                        collection_method=(
                            f"delta of Scaphandre cumulative counter {metric} between consecutive timestamped "
                            "scrapes, converted from microjoules to joules"
                        ),
                        hardware=dict(hardware),
                        quality=QualityAssessment(
                            grade=QualityGrade.medium,
                            warnings=[],
                            limitations=list(_HOST_ENERGY_LIMITATIONS),
                        ),
                        raw_reference=RawReference(
                            source_file=options.source_file,
                            row=start_sample.line,
                            imported_from=ADAPTER_ID,
                            extra={
                                **options.raw_extra,
                                "metric": metric,
                                "labels": sanitized,
                                "counter_start_microjoules": start_sample.value,
                                "counter_end_microjoules": end_sample.value,
                                "delta_microjoules": delta_uj,
                                "sample_start_ms": start_sample.ts_ms,
                                "sample_end_ms": end_sample.ts_ms,
                                "interval_seconds": interval,
                            },
                        ),
                    )
                )
            continue

        # Gauge metrics: hold the left sample constant over [t_i, t_i+1).
        deltas = [
            (b.ts_ms - a.ts_ms) / 1000.0
            for a, b in zip(samples, samples[1:], strict=False)
            if b.ts_ms > a.ts_ms
        ]
        median_delta = statistics.median(deltas) if deltas else None
        is_host_power = metric == METRIC_HOST_POWER
        for start_sample, end_sample in zip(samples, samples[1:], strict=False):
            if end_sample.ts_ms <= start_sample.ts_ms:
                skipped_pairs += 1
                continue
            interval = (end_sample.ts_ms - start_sample.ts_ms) / 1000.0
            power_w = start_sample.value / _MICRO
            warnings: list[str] = []
            if median_delta is not None and interval > max(60.0, 10 * median_delta):
                warnings.append(
                    f"sampling gap: this interval spans {interval:.1f} s while the median sampling interval "
                    f"is {median_delta:.3f} s"
                )
            if is_host_power:
                limitations = list(_HOST_POWER_LIMITATIONS)
                method = MeasurementMethod.measured_platform_telemetry
                direct = True
                evidence = EvidenceClass.measured
                grade = QualityGrade.medium
                collection = (
                    f"Scaphandre host power gauge {metric} at the left sample, converted from microwatts to "
                    "watts and treated as constant power over [sample_i, sample_i+1)"
                )
            else:
                limitations = list(_PROCESS_POWER_LIMITATIONS)
                method = MeasurementMethod.modeled_estimate
                direct = False
                evidence = EvidenceClass.estimated
                grade = QualityGrade.low
                collection = (
                    f"Scaphandre per-process power gauge {metric} (host power delta × process CPU usage share "
                    "between scrapes) at the left sample, converted from microwatts to watts and treated as "
                    "constant power over [sample_i, sample_i+1); derived estimate, not a per-process measurement"
                )
            start = _timestamp(start_sample.ts_ms)
            end = _timestamp(end_sample.ts_ms)
            observations.append(
                MeasurementObservation(
                    source=SOURCE,
                    source_version=options.source_version,
                    adapter=ADAPTER_ID,
                    measurement_type=MeasurementType.power,
                    value=power_w,
                    unit="W",
                    target=target.model_copy(deep=True),
                    period_start=start,
                    period_end=end,
                    sampled_at=start,
                    direct_measurement=direct,
                    method=method,
                    evidence_class=evidence,
                    collection_method=collection,
                    hardware=dict(hardware),
                    quality=QualityAssessment(grade=grade, warnings=warnings, limitations=limitations),
                    raw_reference=RawReference(
                        source_file=options.source_file,
                        row=start_sample.line,
                        imported_from=ADAPTER_ID,
                        extra={
                            **options.raw_extra,
                            "metric": metric,
                            "labels": sanitized,
                            "raw_value_microwatts": start_sample.value,
                            "value_watts": power_w,
                            "sample_start_ms": start_sample.ts_ms,
                            "sample_end_ms": end_sample.ts_ms,
                            "interval_seconds": interval,
                        },
                    ),
                )
            )

    if not observations:
        raise AdapterError(
            "no Scaphandre observations could be derived from the snapshot "
            f"(series with fewer than two timestamped samples: {skipped_single}, counter resets: {resets}, "
            f"non-increasing timestamp pairs: {skipped_pairs}, non-finite samples skipped: {nonfinite})"
        )

    global_warnings: list[str] = []
    if skipped_single:
        global_warnings.append(
            f"{skipped_single} series with fewer than two timestamped samples were skipped"
        )
    if skipped_pairs:
        global_warnings.append(
            f"{skipped_pairs} sample pair(s) with duplicate or non-increasing timestamps were skipped"
        )
    if missing_ts:
        global_warnings.append(f"{missing_ts} sample(s) without a timestamp were skipped")
    if nonfinite:
        global_warnings.append(f"{nonfinite} non-finite (NaN/Inf) sample(s) were skipped")
    for obs in observations:
        obs.quality.warnings.extend(global_warnings)
        if resets and obs.measurement_type == MeasurementType.energy:
            obs.quality.warnings.append(f"{resets} counter reset(s) across series were skipped")
    return observations


@dataclass
class _JsonSample:
    ts_ms: int
    value_uw: float
    report: int
    exe: str = ""
    pid: int | None = None
    container_id: str = ""
    container_name: str = ""
    container_runtime: str = ""
    container_scheduler: str = ""


def _json_number(value: Any, *, field: str, report: int) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AdapterError(f"report {report}: {field} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise AdapterError(f"report {report}: {field} must be finite")
    return number


def _json_timestamp_ms(value: Any, *, field: str, report: int) -> int:
    seconds = _json_number(value, field=field, report=report)
    if seconds < 0:
        raise AdapterError(f"report {report}: {field} must not be negative")
    return round(seconds * 1000)


def _json_consumption(value: Any, *, field: str, report: int) -> float:
    microwatts = _json_number(value, field=field, report=report)
    if microwatts < 0:
        raise AdapterError(
            f"report {report}: negative value {microwatts} for {field}; Scaphandre power samples "
            "must be non-negative"
        )
    return microwatts


def _resolve_json_metric_filter(raw: str | None) -> str | None:
    text = (raw or "").strip()
    if text.lower() in ("", "all", "*"):
        return None
    if text in (METRIC_HOST_POWER, METRIC_PROCESS_POWER):
        return text
    raise AdapterError(
        f"unsupported Scaphandre JSON metric {text!r}; supported metrics: {METRIC_HOST_POWER}, "
        f"{METRIC_PROCESS_POWER} (omit --metric or use 'all' to import both)"
    )


def _json_host_target(options: ImportOptions) -> ResourceIdentity:
    identity: dict[str, object] = {}
    _apply_options(identity, options)
    if not identity:
        raise AdapterError(
            f"{METRIC_HOST_POWER} from the JSON export carries no host name; pass --host (or "
            "another identity option such as --host-id) so the host series has a target"
        )
    return ResourceIdentity.model_validate(identity)


def parse_scaphandre_json(text: str, options: ImportOptions) -> list[MeasurementObservation]:
    """Parse Scaphandre's JSON exporter output (a JSON array of host/consumer reports)."""
    metric_filter = _resolve_json_metric_filter(options.metric)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AdapterError(
            f"Scaphandre JSON export is not valid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno}); "
            "expect one complete JSON array written by the JSON exporter"
        ) from exc
    if not isinstance(payload, list):
        raise AdapterError(
            "Scaphandre JSON export must be a JSON array of report objects, one per measurement interval"
        )
    if not payload:
        raise AdapterError("Scaphandre JSON export contains no reports")

    host_samples: list[_JsonSample] = []
    consumer_series: dict[tuple[str, int, str], list[_JsonSample]] = defaultdict(list)
    metrics_present: set[str] = set()
    missing_ts = 0
    nonfinite = 0

    for index, report in enumerate(payload, start=1):
        if not isinstance(report, dict):
            raise AdapterError(f"report {index}: each entry must be an object")
        host = report.get("host")
        if not isinstance(host, dict):
            raise AdapterError(f"report {index}: host must be an object")
        if "timestamp" not in host:
            missing_ts += 1
        elif host["timestamp"] is None:
            nonfinite += 1
        else:
            ts_ms = _json_timestamp_ms(host["timestamp"], field="host.timestamp", report=index)
            if host.get("consumption") is None:
                nonfinite += 1
            else:
                value = _json_consumption(host["consumption"], field="host.consumption", report=index)
                metrics_present.add(METRIC_HOST_POWER)
                if metric_filter in (None, METRIC_HOST_POWER):
                    host_samples.append(_JsonSample(ts_ms=ts_ms, value_uw=value, report=index))

        consumers = report.get("consumers")
        if consumers is None:
            consumers = []
        if not isinstance(consumers, list):
            raise AdapterError(f"report {index}: consumers must be a list")
        for position, consumer in enumerate(consumers, start=1):
            where = f"consumers[{position}]"
            if not isinstance(consumer, dict):
                raise AdapterError(f"report {index}: {where} must be an object")
            if "timestamp" not in consumer:
                missing_ts += 1
                continue
            if consumer["timestamp"] is None or consumer.get("consumption") is None:
                nonfinite += 1
                continue
            ts_ms = _json_timestamp_ms(consumer["timestamp"], field=f"{where}.timestamp", report=index)
            value = _json_consumption(consumer["consumption"], field=f"{where}.consumption", report=index)
            metrics_present.add(METRIC_PROCESS_POWER)
            if metric_filter not in (None, METRIC_PROCESS_POWER):
                continue
            pid_raw = consumer.get("pid")
            if isinstance(pid_raw, bool) or not isinstance(pid_raw, int):
                raise AdapterError(f"report {index}: {where}.pid must be an integer")
            exe_raw = consumer.get("exe")
            if not isinstance(exe_raw, str) or not exe_raw:
                raise AdapterError(f"report {index}: {where}.exe must be a non-empty string")
            cmdline_raw = consumer.get("cmdline")
            if cmdline_raw is not None and not isinstance(cmdline_raw, str):
                raise AdapterError(f"report {index}: {where}.cmdline must be a string or null")
            container = consumer.get("container")
            container_id = ""
            container_name = ""
            container_runtime = ""
            container_scheduler = ""
            if container is not None:
                if not isinstance(container, dict):
                    raise AdapterError(f"report {index}: {where}.container must be an object or null")
                raw_id = container.get("id")
                if raw_id is not None and not isinstance(raw_id, str):
                    raise AdapterError(f"report {index}: {where}.container.id must be a string")
                container_id = raw_id or ""
                raw_name = container.get("name")
                if raw_name is not None and not isinstance(raw_name, str):
                    raise AdapterError(f"report {index}: {where}.container.name must be a string")
                container_name = (raw_name or "").strip().lstrip("/")
                raw_runtime = container.get("runtime")
                if raw_runtime is not None and not isinstance(raw_runtime, str):
                    raise AdapterError(f"report {index}: {where}.container.runtime must be a string")
                container_runtime = raw_runtime or ""
                raw_scheduler = container.get("scheduler")
                if raw_scheduler is not None and not isinstance(raw_scheduler, str):
                    raise AdapterError(f"report {index}: {where}.container.scheduler must be a string")
                container_scheduler = raw_scheduler or ""
            key = (container_id, pid_raw, exe_raw)
            consumer_series[key].append(
                _JsonSample(
                    ts_ms=ts_ms,
                    value_uw=value,
                    report=index,
                    exe=exe_raw,
                    pid=pid_raw,
                    container_id=container_id,
                    container_name=container_name,
                    container_runtime=container_runtime,
                    container_scheduler=container_scheduler,
                )
            )

    if metric_filter is not None and metric_filter not in metrics_present:
        raise AdapterError(
            f"no samples of metric {metric_filter!r} were found in the Scaphandre JSON export; "
            f"metrics present: {', '.join(sorted(metrics_present)) or 'none'}"
        )
    if not host_samples and not consumer_series:
        if missing_ts:
            raise AdapterError(
                f"{missing_ts} sample(s) had no timestamp; Scaphandre JSON host/consumer records need "
                "an epoch-seconds timestamp"
            )
        if nonfinite:
            raise AdapterError(
                "no usable timestamped samples were found in the Scaphandre JSON export "
                f"(null/non-finite samples skipped: {nonfinite})"
            )
        raise AdapterError("no host or consumer samples were found in the Scaphandre JSON export")

    observations: list[MeasurementObservation] = []
    skipped_single = 0
    skipped_pairs = 0
    host_target = _json_host_target(options) if host_samples else None

    def add_gauge_windows(
        samples: list[_JsonSample],
        *,
        metric: str,
        host: bool,
        target: ResourceIdentity | None = None,
    ) -> None:
        nonlocal skipped_single, skipped_pairs
        samples.sort(key=lambda sample: sample.ts_ms)
        if len(samples) < 2:
            skipped_single += 1
            return
        deltas = [
            (b.ts_ms - a.ts_ms) / 1000.0
            for a, b in zip(samples, samples[1:], strict=False)
            if b.ts_ms > a.ts_ms
        ]
        median_delta = statistics.median(deltas) if deltas else None
        for start_sample, end_sample in zip(samples, samples[1:], strict=False):
            if end_sample.ts_ms <= start_sample.ts_ms:
                skipped_pairs += 1
                continue
            interval = (end_sample.ts_ms - start_sample.ts_ms) / 1000.0
            power_w = start_sample.value_uw / _MICRO
            warnings: list[str] = []
            if median_delta is not None and interval > max(60.0, 10 * median_delta):
                warnings.append(
                    f"sampling gap: this interval spans {interval:.1f} s while the median sampling "
                    f"interval is {median_delta:.3f} s"
                )
            start = _timestamp(start_sample.ts_ms)
            end = _timestamp(end_sample.ts_ms)
            if host:
                limitations = list(_JSON_HOST_POWER_LIMITATIONS)
                method = MeasurementMethod.measured_platform_telemetry
                direct = True
                evidence = EvidenceClass.measured
                grade = QualityGrade.medium
                collection = (
                    f"Scaphandre JSON host.consumption ({metric}) at the left report, converted from "
                    "microwatts to watts and treated as constant power over [sample_i, sample_i+1)"
                )
                hardware: dict[str, object] = {"metric": metric, "labels": {}, "format": "json"}
                raw_extra: dict[str, Any] = {
                    "format": "scaphandre-json",
                    "metric": metric,
                    "raw_value_microwatts": start_sample.value_uw,
                    "value_watts": power_w,
                    "sample_start_ms": start_sample.ts_ms,
                    "sample_end_ms": end_sample.ts_ms,
                    "interval_seconds": interval,
                    "report_index": start_sample.report,
                }
            else:
                if target is None:
                    raise AdapterError("internal error: process gauge window without a target")
                limitations = list(_JSON_PROCESS_POWER_LIMITATIONS)
                method = MeasurementMethod.modeled_estimate
                direct = False
                evidence = EvidenceClass.estimated
                grade = QualityGrade.low
                collection = (
                    f"Scaphandre JSON consumers[].consumption ({metric}; host power delta x process "
                    "CPU usage share) at the left report, converted from microwatts to watts and "
                    "treated as constant power over [sample_i, sample_i+1); derived estimate, not a "
                    "per-process measurement"
                )
                labels: dict[str, object] = {
                    "exe": start_sample.exe,
                    "pid": start_sample.pid,
                    "cmdline": "[redacted]",
                }
                hardware = {
                    "metric": metric,
                    "labels": labels,
                    "format": "json",
                    "exe": start_sample.exe,
                    "pid": start_sample.pid,
                    "cmdline": "[redacted]",
                }
                if start_sample.container_id:
                    hardware["container_id"] = start_sample.container_id
                if start_sample.container_name:
                    hardware["container_names"] = start_sample.container_name
                if start_sample.container_runtime:
                    hardware["container_runtime"] = start_sample.container_runtime
                if start_sample.container_scheduler:
                    hardware["container_scheduler"] = start_sample.container_scheduler
                raw_extra = {
                    "format": "scaphandre-json",
                    "metric": metric,
                    "labels": labels,
                    "raw_value_microwatts": start_sample.value_uw,
                    "value_watts": power_w,
                    "sample_start_ms": start_sample.ts_ms,
                    "sample_end_ms": end_sample.ts_ms,
                    "interval_seconds": interval,
                    "report_index": start_sample.report,
                }
            expected_target = target if target is not None else host_target
            if expected_target is None:
                raise AdapterError("internal error: gauge window without a target")
            observations.append(
                MeasurementObservation(
                    source=SOURCE,
                    source_version=options.source_version,
                    adapter=JSON_ADAPTER_ID,
                    measurement_type=MeasurementType.power,
                    value=power_w,
                    unit="W",
                    target=expected_target.model_copy(deep=True),
                    period_start=start,
                    period_end=end,
                    sampled_at=start,
                    direct_measurement=direct,
                    method=method,
                    evidence_class=evidence,
                    collection_method=collection,
                    hardware=hardware,
                    quality=QualityAssessment(grade=grade, warnings=warnings, limitations=limitations),
                    raw_reference=RawReference(
                        source_file=options.source_file,
                        row=start_sample.report,
                        imported_from=JSON_ADAPTER_ID,
                        extra=raw_extra,
                    ),
                )
            )

    if host_samples:
        add_gauge_windows(host_samples, metric=METRIC_HOST_POWER, host=True)

    for key in sorted(consumer_series):
        series = consumer_series[key]
        first = series[0]
        identity: dict[str, object] = {"process_pid": first.pid}
        if first.container_id:
            identity["container_id"] = first.container_id
            if first.container_name:
                identity["container_name"] = first.container_name
        elif first.container_name:
            identity["container_name"] = first.container_name
        _apply_options(identity, options)
        process_target = ResourceIdentity.model_validate(identity)
        add_gauge_windows(series, metric=METRIC_PROCESS_POWER, host=False, target=process_target)

    if not observations:
        raise AdapterError(
            "no Scaphandre observations could be derived from the JSON export "
            f"(series with fewer than two timestamped reports: {skipped_single}, non-increasing "
            f"timestamp pairs: {skipped_pairs}, null/non-finite samples skipped: {nonfinite})"
        )

    global_warnings: list[str] = []
    if skipped_single:
        global_warnings.append(
            f"{skipped_single} series with fewer than two timestamped reports were skipped"
        )
    if skipped_pairs:
        global_warnings.append(
            f"{skipped_pairs} sample pair(s) with duplicate or non-increasing timestamps were skipped"
        )
    if missing_ts:
        global_warnings.append(f"{missing_ts} sample(s) without a timestamp were skipped")
    if nonfinite:
        global_warnings.append(f"{nonfinite} null/non-finite sample(s) were skipped")
    for obs in observations:
        obs.quality.warnings.extend(global_warnings)
    return observations
