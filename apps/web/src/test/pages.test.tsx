import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../App';
import type {
  AdaptersResponse,
  CorrelationSummary,
  HealthResponse,
  MeasurementDetail,
  MeasurementsResponse,
  Overview,
  SCIReport,
  SCIReportsResponse,
  ServicesResponse,
  TraceDetail,
  TracesResponse,
} from '../types';

const HEALTH: HealthResponse = {
  status: 'ok',
  version: '0.1.0',
  schema_version: '1',
  api_version: 'v1',
  storage: { schema_version: 1, spans: 2, observations: 1, allocations: 1, sci_reports: 0, db_path: 'data/test.db' },
};

const OVERVIEW: Overview = {
  generated_at: '2026-12-27T00:00:00Z',
  totals: {
    spans: 2,
    traces: 1,
    services: 2,
    error_spans: 0,
    observations: 1,
    sci_reports: 0,
    sci_reports_complete: 0,
    allocation_runs: 1,
    allocations: 1,
  },
  time_range: { spans_start: '2026-03-01T12:00:00Z', spans_end: '2026-03-01T12:00:04Z' },
  observations_by_evidence_class: {
    synthetic: { count: 1, joules: 400, carbon_g: 0 },
  },
  sources: [
    {
      source: 'synthetic.fixture',
      observations: 1,
      evidence_classes: ['synthetic'],
      measurement_types: ['energy'],
      normalized_joules: 400,
      latest_period_end: '2026-03-01T12:00:10Z',
    },
  ],
  synthetic_data_present: true,
  synthetic_notice: 'This ledger contains synthetic demo data.',
  latest_allocation_run: null,
  latest_allocation_totals: { allocations: 1, spans: 1, traces: 1, allocated_joules: 400 },
};

const SERVICES: ServicesResponse = {
  services: [
    {
      service_name: 'storefront',
      service_namespace: 'synthetic',
      spans: 2,
      traces: 1,
      errors: 0,
      error_rate: 0,
      p50_duration_ms: 2000,
      p95_duration_ms: 4000,
      first_seen: '2026-03-01T12:00:00Z',
      last_seen: '2026-03-01T12:00:04Z',
      correlation: { correlated: 1, ambiguous: 0, unmatched: 1 },
      allocated_joules: 400,
      allocated_spans: 1,
      allocations: 1,
      identities: { container_id: ['ctr-storefront-01'], host_name: ['demo-host'] },
    },
  ],
  total: 1,
};

const CORRELATION: CorrelationSummary = {
  spans_considered: 2,
  observations_available: 1,
  status_counts: { correlated: 1, ambiguous: 0, unmatched: 1 },
  basis_counts: { container_id: 1 },
  by_service: { storefront: { correlated: 1, unmatched: 1 } },
  policy_note: 'Strongest shared identity wins; competing observations make a span ambiguous.',
};

const TRACES: TracesResponse = {
  traces: [
    {
      trace_id: 'a'.repeat(32),
      root_name: 'POST /checkout',
      root_service: 'storefront',
      root_kind: 'SERVER',
      start_time: '2026-03-01T12:00:00Z',
      end_time: '2026-03-01T12:00:04Z',
      duration_ms: 4000,
      span_count: 2,
      services: ['storefront'],
      error_count: 0,
      status: 'ok',
      allocated_joules: 400,
      correlation: { correlated: 1, ambiguous: 0, unmatched: 1 },
    },
  ],
  total: 1,
  limit: 25,
  offset: 0,
};

const traceDetail = (): TraceDetail => {
  const baseSpan = {
    schema_version: '1',
    trace_id: 'a'.repeat(32),
    kind: 'SERVER',
    start_time: '2026-03-01T12:00:00Z',
    attributes: { 'http.method': 'POST' },
    resource_attributes: { 'service.name': 'storefront' },
    scope_name: 'demo',
    scope_version: '1.0',
    ingested_at: '2026-03-01T12:00:05Z',
  };
  return {
    trace_id: 'a'.repeat(32),
    root: {
      span_id: '1111111111111111',
      name: 'POST /checkout',
      service_name: 'storefront',
      start_time: '2026-03-01T12:00:00Z',
      end_time: '2026-03-01T12:00:04Z',
      duration_ms: 4000,
      status: 'ok',
    },
    span_count: 2,
    services: ['storefront', 'payments'],
    correlation_totals: { correlated: 1, ambiguous: 0, unmatched: 1 },
    allocated_joules_total: 400,
    allocated_note: 'Allocated shares come from the concurrent-equal-share policy and are not measurements.',
    spans: [
      {
        span: {
          ...baseSpan,
          span_id: '1111111111111111',
          parent_span_id: null,
          name: 'POST /checkout',
          service_name: 'storefront',
          end_time: '2026-03-01T12:00:04Z',
          duration_ms: 4000,
          status_code: 'STATUS_CODE_UNSET',
          resource: { service_name: 'storefront', container_id: 'ctr-storefront-01', host_name: 'demo-host' },
        },
        correlation: {
          trace_id: 'a'.repeat(32),
          span_id: '1111111111111111',
          service_name: 'storefront',
          status: 'correlated',
          basis: 'container_id',
          matches: [
            {
              observation_id: 'obs-1',
              basis: 'container_id',
              overlap_seconds: 4,
              observation_fraction_in_span_window: 0.4,
              source: 'synthetic.fixture',
              measurement_type: 'energy',
              value: 1000,
              unit: 'J',
              evidence_class: 'synthetic',
              note: 'fixture window',
            },
          ],
          candidate_observation_ids: ['obs-1'],
          reason: 'Matched on container_id ctr-storefront-01.',
          warnings: [],
        },
        allocations: [
          {
            schema_version: '1',
            allocation_id: 'alloc-1',
            run_id: 'run-1',
            policy: 'concurrent-equal-share',
            policy_version: 'v1',
            observation_ids: ['obs-1'],
            trace_id: 'a'.repeat(32),
            span_id: '1111111111111111',
            service_name: 'storefront',
            target_basis: 'container_id',
            allocated_joules: 400,
            allocated_unit: 'J',
            evidence_class: 'allocated',
            basis: 'Equal share of 1000 J over 4 s across 1 active eligible span.',
            inputs: { active_spans: 1, window_seconds: 4 },
            quality: { grade: 'medium', warnings: [], limitations: ['Policy allocation, not a measurement.'] },
            assumptions: ['Uniform power within the observation window.'],
            limitations: ['Synthetic fixture; not a real system.'],
            engine_version: '0.1.0',
            computed_at: '2026-03-01T12:00:10Z',
          },
        ],
        allocated_joules: 400,
        allocated_share_of_trace: 1,
      },
      {
        span: {
          ...baseSpan,
          span_id: '2222222222222222',
          parent_span_id: '1111111111111111',
          name: 'charge card',
          service_name: 'payments',
          start_time: '2026-03-01T12:00:01Z',
          end_time: '2026-03-01T12:00:02Z',
          duration_ms: 1000,
          status_code: 'STATUS_CODE_ERROR',
          resource: { service_name: 'payments' },
        },
        correlation: {
          trace_id: 'a'.repeat(32),
          span_id: '2222222222222222',
          service_name: 'payments',
          status: 'unmatched',
          basis: null,
          matches: [],
          candidate_observation_ids: [],
          reason: 'No stored observation shares an identity tier or overlaps this span window.',
          warnings: [],
        },
        allocations: [],
        allocated_joules: 0,
        allocated_share_of_trace: 0,
      },
    ],
  };
};

const OBSERVATION: MeasurementDetail = {
  schema_version: '1',
  observation_id: 'obs-1',
  source: 'synthetic.fixture',
  source_version: '1',
  adapter: 'synthetic.fixture',
  measurement_type: 'power',
  value: 150,
  unit: 'W',
  normalized_value: 150,
  normalized_unit: 'W',
  target: { container_id: 'ctr-storefront-01', host_name: 'demo-host' },
  period_start: '2026-03-01T12:00:00Z',
  period_end: '2026-03-01T12:00:10Z',
  sampled_at: null,
  direct_measurement: true,
  method: 'synthetic_fixture',
  evidence_class: 'synthetic',
  collection_method: 'generated',
  hardware: { cpu_model: 'synthetic CPU' },
  quality: { grade: 'low', warnings: ['Synthetic fixture.'], limitations: ['Not a real measurement.'] },
  raw_reference: { source_file: 'synthetic', row: null, imported_from: 'demo', extra: {} },
  created_at: '2026-03-01T12:00:11Z',
  derived_scalar: {
    label: 'Window energy',
    value: 1500,
    unit: 'J',
    derivation: 'power × window duration',
  },
  coverage: {
    series: {
      source: 'synthetic.fixture',
      measurement_type: 'power',
      target: { container_id: 'ctr-storefront-01', host_name: 'demo-host' },
    },
    series_observations: 3,
    series_start: '2026-03-01T12:00:00Z',
    series_end: '2026-03-01T12:20:00Z',
    covered_seconds: 900,
    missing_seconds: 300,
    coverage_ratio: 0.75,
    missing_intervals: [
      {
        start: '2026-03-01T12:10:00Z',
        end: '2026-03-01T12:15:00Z',
        duration_seconds: 300,
        note: 'No stored window of this series covers this interval.',
      },
    ],
    missing_intervals_total: 1,
    missing_intervals_truncated: false,
    note: 'Missing intervals are gaps between consecutive stored windows with the same source, measurement type and exact target.',
  },
  correlation: {
    correlated_spans: 2,
    ambiguous_spans: 1,
    traces_total: 1,
    traces: [
      {
        trace_id: 'a'.repeat(32),
        root_name: 'POST /checkout',
        root_service: 'storefront',
        start_time: '2026-03-01T12:00:00Z',
        end_time: '2026-03-01T12:00:01Z',
        span_count: 3,
        services: ['storefront'],
        correlated_spans: 2,
      },
    ],
    traces_truncated: false,
    note: 'Spans listed here currently correlate with this observation under the stored-data rules.',
  },
};

const MEASUREMENTS: MeasurementsResponse = {
  measurements: [OBSERVATION],
  total: 1,
  limit: 25,
  offset: 0,
};

const ADAPTERS: AdaptersResponse = {
  adapters: [
    {
      id: 'codecarbon-csv',
      name: 'CodeCarbon CSV',
      kind: 'file',
      status: 'available',
      source: 'CodeCarbon',
      source_version_checked: 'v3.3.3',
      license: 'MIT',
      capabilities: ['Reads emissions.csv'],
      limitations: ['Modelled estimate, not a direct measurement.'],
      required_permissions: ['Read the exported file'],
      sample_command: 'tracecarbon import codecarbon-csv emissions.csv',
      documentation_url: 'https://github.com/mlco2/codecarbon',
    },
    {
      id: 'scaphandre-prometheus',
      name: 'Scaphandre Prometheus',
      kind: 'import',
      status: 'available',
      source: 'Scaphandre',
      source_version_checked: 'v1.0.3 (2026-07-17)',
      license: 'Apache-2.0',
      capabilities: ['Parses timestamped Scaphandre Prometheus samples'],
      limitations: ['Per-process power is an estimated share.'],
      required_permissions: ['Read the exported file'],
      sample_command: 'tracecarbon import scaphandre-prometheus scaphandre_snapshot.txt --host demo-host',
      documentation_url: 'https://github.com/hubblo-org/scaphandre',
    },
    {
      id: 'green-metrics-tool-export',
      name: 'Green Metrics Tool measurement export',
      kind: 'planned',
      status: 'planned',
      source: 'Green Metrics Tool',
      source_version_checked: 'v5.0 (2026-12-09)',
      license: 'AGPL-3.0 (upstream); TraceCarbon would import exported data only',
      capabilities: [],
      limitations: [],
      required_permissions: [],
      sample_command: null,
      documentation_url: null,
    },
  ],
  available: ['codecarbon-csv', 'scaphandre-prometheus'],
  planned: ['green-metrics-tool-export'],
};

function jsonResponse(payload: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => payload,
    text: async () => JSON.stringify(payload),
  } as unknown as Response;
}

function buildReport(request: Record<string, unknown>): SCIReport {
  const toKwh = (input: { value: number; unit: string } | null | undefined): number | null => {
    if (!input) return null;
    const factor: Record<string, number> = { J: 1 / 3_600_000, kJ: 1 / 3600, MJ: 1 / 3.6, Wh: 1 / 1000, kWh: 1, MWh: 1000 };
    return input.value * (factor[input.unit] ?? 1);
  };
  const toG = (input: { value: number; unit: string } | null | undefined): number | null => {
    if (!input) return null;
    const factor: Record<string, number> = { mgCO2e: 1e-3, gCO2e: 1, kgCO2e: 1000, tCO2e: 1e6 };
    return input.value * (factor[input.unit] ?? 1);
  };
  const energy = request.energy as { value: number; unit: string } | null;
  const intensity = request.carbon_intensity as { value: number; unit: string } | null;
  const embodied = request.embodied as { value: number; unit: string } | null;
  const e = toKwh(energy);
  const i = intensity ? intensity.value : null;
  const m = toG(embodied);
  const r = request.r_value as number;
  const missing: string[] = [];
  if (e == null) missing.push('E');
  if (i == null) missing.push('I');
  if (m == null) missing.push('M');
  const o = e != null && i != null ? e * i : null;
  const c = o != null && m != null ? o + m : null;
  const complete = missing.length === 0 && c != null;
  const fu = request.functional_unit as string;
  return {
    schema_version: '1',
    report_id: 'rep-test-1',
    specification: 'Software Carbon Intensity (SCI) Specification',
    specification_version: '1.1.0',
    iso_reference: 'ISO/IEC 21031:2024',
    status: complete ? 'complete' : 'incomplete',
    inputs: request as unknown as SCIReport['inputs'],
    normalized: {
      energy_kwh: e,
      carbon_intensity_g_per_kwh: i,
      embodied_g: m,
    },
    missing_inputs: missing,
    warnings: complete ? ['Energy (E) comes from synthetic fixture data; this result demonstrates the calculation only.'] : [],
    steps: complete
      ? [
          { step: 'operational', description: 'Operational emissions', formula: 'O = E × I', value: o as number, unit: 'gCO2e' },
          { step: 'sci', description: 'Software Carbon Intensity', formula: 'SCI = C / R', value: (c as number) / r, unit: `gCO2e per ${fu}` },
        ]
      : [],
    operational_emissions_g: o,
    embodied_emissions_g: m,
    total_emissions_g: c,
    result: complete ? { sci_value: (c as number) / r, unit: `gCO2e per ${fu}` } : null,
    assumptions: (request.assumptions as string[]) ?? [],
    limitations: ['Synthetic fixture inputs.'],
    disclaimer: 'This report does not constitute an ISO/IEC 21031:2024 certification.',
    created_at: '2026-12-27T00:00:00Z',
    engine_version: '0.1.0',
    report_sha256: 'f'.repeat(64),
  };
}

let reports: SCIReport[] = [];

function installFetch() {
  reports = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const path = url.pathname;
    const method = init?.method ?? 'GET';
    if (path === '/api/v1/health') return jsonResponse(HEALTH);
    if (path === '/api/v1/overview') return jsonResponse(OVERVIEW);
    if (path === '/api/v1/services') return jsonResponse(SERVICES);
    if (path === '/api/v1/correlation/summary') return jsonResponse(CORRELATION);
    if (path === '/api/v1/traces') return jsonResponse(TRACES);
    if (path === `/api/v1/traces/${'a'.repeat(32)}`) return jsonResponse(traceDetail());
    if (path === '/api/v1/measurements') return jsonResponse(MEASUREMENTS);
    if (path === '/api/v1/measurements/obs-1') return jsonResponse(OBSERVATION);
    if (path === '/api/v1/adapters') return jsonResponse(ADAPTERS);
    if (path === '/api/v1/sci/reports') return jsonResponse({ reports, total: reports.length, limit: 30, offset: 0 } satisfies SCIReportsResponse);
    if (path === '/api/v1/sci/calculate' && method === 'POST') {
      const report = buildReport(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>);
      report.report_id = `rep-test-${reports.length + 1}`;
      reports = [report, ...reports];
      return jsonResponse(report);
    }
    if (path === '/api/v1/allocations/run' && method === 'POST') {
      return jsonResponse({
        run: { run_id: 'run-new', conservation_ratio: 1, created_at: '2026-12-27T00:00:00Z' },
        records_stored: 1,
      });
    }
    return jsonResponse({ detail: `Unhandled mock route ${method} ${path}` }, 404);
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function renderAt(hash: string) {
  window.location.hash = hash;
  return render(<App />);
}

beforeEach(() => {
  installFetch();
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.location.hash = '';
});

describe('Overview', () => {
  it('shows the synthetic banner and stored totals', async () => {
    renderAt('#/overview');
    expect((await screen.findAllByText(/This ledger contains synthetic demo data/i)).length).toBeGreaterThan(0);
    expect(await screen.findByRole('heading', { name: 'The evidence ledger.' })).toBeInTheDocument();
    expect((await screen.findAllByText('synthetic.fixture')).length).toBeGreaterThan(0);
    expect(screen.getByText('400 J · 1 obs')).toBeInTheDocument();
  });
});

describe('Services page', () => {
  it('renders correlation coverage and the service ledger', async () => {
    renderAt('#/services');
    expect(await screen.findByRole('heading', { name: 'Services under the lens.' })).toBeInTheDocument();
    expect(await screen.findByText('Correlation coverage')).toBeInTheDocument();
    expect((await screen.findAllByText('storefront')).length).toBeGreaterThan(0);
    expect(screen.getByText('container_id')).toBeInTheDocument();
    expect(screen.getByText('400 J')).toBeInTheDocument();
  });
});

describe('Traces page', () => {
  it('lists traces and opens the detail view on click', async () => {
    const user = userEvent.setup();
    renderAt('#/traces');
    const link = await screen.findByRole('link', { name: 'POST /checkout' });
    expect(screen.getByText('1 corr.')).toBeInTheDocument();
    expect(screen.getByText('1 unmat.')).toBeInTheDocument();
    await user.click(link);
    expect((await screen.findAllByRole('heading', { name: 'POST /checkout' })).length).toBeGreaterThan(0);
    expect(await screen.findByText(/Root service/i)).toBeInTheDocument();
  });
});

describe('Trace detail', () => {
  it('renders the waterfall, selection and allocation evidence', async () => {
    const user = userEvent.setup();
    renderAt(`#/traces/${'a'.repeat(32)}`);
    expect((await screen.findAllByRole('heading', { name: 'POST /checkout' })).length).toBeGreaterThan(0);
    const second = await screen.findByRole('button', { name: /charge card/ });
    await user.click(second);
    const detail = screen.getByRole('region', { name: 'Selected span detail' });
    expect(within(detail).getByRole('heading', { name: 'charge card' })).toBeInTheDocument();
    expect(within(detail).getByText('unmatched')).toBeInTheDocument();

    const rootButton = screen.getByRole('button', { name: /checkout/i });
    await user.click(rootButton);
    expect(within(detail).getByText('correlated')).toBeInTheDocument();
    expect(within(detail).getByText(/Equal share of 1000 J/)).toBeInTheDocument();
    expect(within(detail).getByText('Policy allocation, not a measurement.')).toBeInTheDocument();
  });
});

describe('Measurements page', () => {
  it('lists observations and opens provenance detail with a derived scalar', async () => {
    const user = userEvent.setup();
    renderAt('#/measurements');
    expect(await screen.findByRole('heading', { name: 'What the sources actually reported.' })).toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: 'Stored observations' })).toBeInTheDocument();
    const toggle = await screen.findByRole('button', { name: 'synthetic.fixture' });
    await user.click(toggle);
    const detail = await screen.findByRole('region', { name: 'Observation detail' });
    expect(await within(detail).findByText('Window energy')).toBeInTheDocument();
    expect(within(detail).getByText('Derived scalar · computed, not reported')).toBeInTheDocument();
    expect(within(detail).getAllByText('Synthetic fixture').length).toBeGreaterThan(0);
    expect(within(detail).getByText('power × window duration')).toBeInTheDocument();
    expect(within(detail).getByRole('heading', { name: 'Coverage · same source, type and target' })).toBeInTheDocument();
    expect(within(detail).getByText('1 missing interval')).toBeInTheDocument();
    expect(within(detail).getByText(/300 s uncovered|uncovered/)).toBeInTheDocument();
    expect(within(detail).getByText('75.0%')).toBeInTheDocument();
    expect(within(detail).getByRole('heading', { name: 'Correlated traces · derived on demand' })).toBeInTheDocument();
    const traceLink = within(detail).getByRole('link', { name: 'POST /checkout' });
    expect(traceLink).toHaveAttribute('href', `#/traces/${'a'.repeat(32)}`);
    expect(within(detail).getByText(/1 more span is ambiguous/)).toBeInTheDocument();
  });
});

describe('SCI workspace', () => {
  it('refuses an incomplete calculation and produces a result for complete inputs', async () => {
    const user = userEvent.setup();
    renderAt('#/sci');
    expect(await screen.findByRole('heading', { name: 'Calculate, with every input on the record.' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Load missing-M example' }));
    await user.click(screen.getByRole('button', { name: 'Calculate and record SCI' }));
    expect(await screen.findByText('No SCI result produced')).toBeInTheDocument();
    expect(screen.getAllByText('Incomplete').length).toBeGreaterThan(0);
    expect(screen.getAllByText(/No result — incomplete/).length).toBeGreaterThan(0);

    await user.click(screen.getByRole('button', { name: 'Load synthetic complete example' }));
    await user.click(screen.getByRole('button', { name: 'Calculate and record SCI' }));
    expect(await screen.findByText('Software Carbon Intensity · derived result')).toBeInTheDocument();
    expect(screen.getAllByText('0.25').length).toBeGreaterThan(0);
    expect(screen.getAllByText('gCO2e per checkout request').length).toBeGreaterThan(0);
    expect(screen.getByText(/does not constitute an ISO\/IEC 21031:2024 certification/)).toBeInTheDocument();
  });

  it('rejects submission without required declaration fields', async () => {
    const user = userEvent.setup();
    renderAt('#/sci');
    await screen.findByRole('heading', { name: 'Calculate, with every input on the record.' });
    await user.click(screen.getByRole('button', { name: 'Calculate and record SCI' }));
    expect(await screen.findByText('Functional unit count (R) must be a number greater than 0.')).toBeInTheDocument();
  });
});

describe('Integrations page', () => {
  it('separates available adapters from planned ones', async () => {
    renderAt('#/integrations');
    expect(await screen.findByRole('heading', { name: 'Bring your own evidence.' })).toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: 'CodeCarbon CSV' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Scaphandre Prometheus' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Green Metrics Tool measurement export' })).toBeInTheDocument();
    expect(screen.getByText('Planned')).toBeInTheDocument();
    expect(screen.getAllByText('Available').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('Modelled estimate, not a direct measurement.')).toBeInTheDocument();
    expect(screen.getByText('Per-process power is an estimated share.')).toBeInTheDocument();
    expect(screen.getByText('POST /v1/traces')).toBeInTheDocument();
  });
});
