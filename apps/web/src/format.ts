const numberFormatters = new Map<string, Intl.NumberFormat>();

export function fmtNumber(value: number | null | undefined, maxFractionDigits = 2): string {
  if (value == null || Number.isNaN(value)) return '—';
  const key = String(maxFractionDigits);
  let formatter = numberFormatters.get(key);
  if (!formatter) {
    formatter = new Intl.NumberFormat('en-US', {
      minimumFractionDigits: 0,
      maximumFractionDigits: maxFractionDigits,
    });
    numberFormatters.set(key, formatter);
  }
  return formatter.format(value);
}

export function fmtSignificant(value: number | null | undefined, digits = 4): string {
  if (value == null || Number.isNaN(value)) return '—';
  if (value === 0) return '0';
  const abs = Math.abs(value);
  if (abs >= 1) {
    // Treat `digits` as significant figures, not decimal places: 47,586.18 with
    // 5 digits reads "47,586" rather than "47,586.18276".
    const magnitude = Math.floor(Math.log10(abs)) + 1;
    return fmtNumber(value, Math.max(0, digits - magnitude));
  }
  return Number(value.toPrecision(digits)).toString();
}

export function formatJoules(joules: number | null | undefined): string {
  if (joules == null) return '—';
  return `${fmtNumber(joules, 1)} J`;
}

export function formatKwh(joules: number | null | undefined): string {
  if (joules == null) return '—';
  return `${fmtSignificant(joules / 3_600_000, 4)} kWh`;
}

export function formatWh(joules: number | null | undefined): string {
  if (joules == null) return '—';
  const wh = joules / 3600;
  if (Math.abs(wh) >= 1) return `${fmtNumber(wh, 2)} Wh`;
  return `${fmtNumber(joules, 1)} J`;
}

export function formatDateTime(value: string | null | undefined, withSeconds = false): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const iso = date.toISOString();
  return withSeconds ? `${iso.slice(0, 10)} ${iso.slice(11, 19)}Z` : `${iso.slice(0, 10)} ${iso.slice(11, 16)}Z`;
}

export function formatTime(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return `${date.toISOString().slice(11, 19)}Z`;
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toISOString().slice(0, 10);
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms == null || Number.isNaN(ms)) return '—';
  if (ms < 0.001) return `${fmtNumber(ms * 1_000_000, 1)} µs`;
  if (ms < 1) return `${fmtNumber(ms * 1000, 1)} µs`;
  if (ms < 1000) return `${fmtNumber(ms, 1)} ms`;
  if (ms < 60_000) return `${fmtNumber(ms / 1000, 2)} s`;
  return `${fmtNumber(ms / 60_000, 2)} min`;
}

export function percent(value: number | null | undefined, digits = 1): string {
  if (value == null || Number.isNaN(value)) return '—';
  return `${fmtNumber(value * 100, digits)}%`;
}

export function shortId(value: string | null | undefined, head = 10, tail = 4): string {
  if (!value) return '—';
  if (value.length <= head + tail + 1) return value;
  if (tail <= 0) return `${value.slice(0, head)}…`;
  return `${value.slice(0, head)}…${value.slice(-tail)}`;
}

export function prettyLabel(value: string): string {
  return value.replace(/_/g, ' ');
}

export function prettyMethod(value: string): string {
  const labels: Record<string, string> = {
    measured_platform_telemetry: 'Measured · platform telemetry',
    measured_hardware_counter: 'Measured · hardware counter',
    modeled_estimate: 'Modelled estimate',
    synthetic_fixture: 'Synthetic fixture',
  };
  return labels[value] ?? prettyLabel(value);
}

export function targetLabel(target: Record<string, unknown> | undefined | null): string {
  if (!target) return 'unidentified target';
  const pick = (key: string): string | null => {
    const value = target[key];
    if (value == null || value === '') return null;
    return String(value);
  };
  const containerId = pick('container_id');
  const containerName = pick('container_name');
  if (containerName && containerId) return `container ${containerName} · ${shortId(containerId, 12, 0)}`;
  if (containerName) return `container ${containerName}`;
  if (containerId) return `container ${shortId(containerId, 16, 0)}`;
  const pod = pick('k8s_pod_name');
  const ns = pick('k8s_namespace');
  if (pod) return `pod ${ns ? `${ns}/` : ''}${pod}`;
  const host = pick('host_name') ?? pick('host_id');
  if (host) return `host ${host}`;
  const service = pick('service_name');
  if (service) return `service ${service}`;
  return 'unidentified target';
}

/** Render an ISO timestamp as a value suitable for <input type="datetime-local">. */
export function toLocalInput(iso: string | null | undefined): string {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 16);
}

/** Convert a datetime-local input value (interpreted as UTC by convention here) to ISO. */
export function fromUtcInput(value: string): string {
  if (!value) return '';
  const normalized = value.length === 16 ? `${value}:00` : value;
  const date = new Date(`${normalized}Z`);
  return Number.isNaN(date.getTime()) ? '' : date.toISOString();
}

export function classNames(...values: Array<string | false | null | undefined>): string {
  return values.filter(Boolean).join(' ');
}
