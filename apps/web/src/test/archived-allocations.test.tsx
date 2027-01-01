import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setAuthToken } from '../auth';
import { ArchivedAllocationsPanel } from '../pages/ArchivedAllocations';
import type { AllocationRecord, AllocationRun, AllocationRunDetail } from '../types';

const run = (id: string, policy = 'concurrent-equal-share/v1'): AllocationRun => ({
  schema_version: '1', run_id: id, policy, policy_version: '1', policy_parameters: { weight: 'cpu' },
  window_start: '2026-12-27T00:00:00Z', window_end: '2026-12-27T00:01:00Z', created_at: '2026-12-27T00:02:00Z',
  observations_considered: 2, observations_allocated: 1, observations_skipped: 1,
  spans_considered: 53, spans_allocated: 51, matched_observation_joules: 900,
  allocated_joules_total: 800, unattributed_joules_total: 100, conservation_ratio: 1,
  unattributed: [{ observation_id: 'obs-1', service_name: 'synthetic', start: '2026-12-27T00:00:00Z', end: '2026-12-27T00:01:00Z', joules: 100 }],
  warnings: ['Synthetic fixture only'], engine_version: '0.2.0',
});
const first = run('run-a');
const second = run('run-b', 'cpu-time-weighted/v1');
const row = (id: string, n: number): AllocationRecord => ({
  schema_version: '1', allocation_id: `${id}-${n}`, run_id: id, policy: id === 'run-a' ? first.policy : second.policy, policy_version: '1',
  observation_ids: ['obs-1'], trace_id: 'trace-demo', span_id: `span-${n}`, service_name: `synthetic-${id}-${n}`,
  target_basis: 'container_id', allocated_joules: 3, allocated_unit: 'J', evidence_class: 'allocated',
  basis: 'Example policy share', inputs: {}, quality: { grade: 'medium', warnings: [], limitations: [] },
  assumptions: [], limitations: ['Synthetic only'], engine_version: '0.2.0', computed_at: first.created_at,
});
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { 'content-type': 'application/json' } });
const detail = (record: AllocationRun, offset = 0, total = 51): AllocationRunDetail => ({
  run: record, allocations: Array.from({ length: Math.min(50, Math.max(0, total - offset)) }, (_, i) => row(record.run_id, i + offset)),
  total, limit: 50, offset, note: 'Policy results, not measurements.',
});
function mock(handler?: (url: URL, init?: RequestInit) => Response | Promise<Response> | undefined) {
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const override = await handler?.(url, init);
    if (override) return override;
    if (url.pathname === '/api/v1/allocations/runs') return json({ runs: [first, second], total: 2 });
    return json(detail(url.pathname.endsWith('run-a') ? first : second, Number(url.searchParams.get('offset'))));
  });
  vi.stubGlobal('fetch', fn);
  return fn;
}
async function select(id = 'run-a') {
  fireEvent.change(await screen.findByLabelText('Select archived run'), { target: { value: id } });
}
beforeEach(() => setAuthToken(''));
afterEach(() => { setAuthToken(''); vi.unstubAllGlobals(); });

describe('Archived allocation runs', () => {
  it('shows loading then empty, without requesting a detail', async () => {
    let resolve!: (response: Response) => void;
    const f = mock(() => new Promise<Response>((r) => { resolve = r; }));
    render(<ArchivedAllocationsPanel />);
    expect(screen.getByRole('status')).toHaveTextContent('Loading archived allocation runs');
    await act(async () => resolve(json({ runs: [], total: 0 })));
    expect(await screen.findByText('No archived allocation runs')).toBeInTheDocument();
    expect(f).toHaveBeenCalledTimes(1);
  });
  it('selects a run, shows stored metadata and never combines shares across runs or pages', async () => {
    const f = mock();
    render(<ArchivedAllocationsPanel />);
    await select();
    const table = await screen.findByRole('table');
    expect(within(table).getByText('synthetic-run-a-0')).toBeInTheDocument();
    expect(screen.getByText('{"weight":"cpu"}')).toBeInTheDocument();
    expect(screen.getByText('800 J')).toBeInTheDocument();
    expect(screen.getByText('100 J')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(await screen.findByText('synthetic-run-a-50')).toBeInTheDocument();
    expect(screen.queryByText('synthetic-run-a-0')).not.toBeInTheDocument();
    await select('run-b');
    expect(await screen.findByText('synthetic-run-b-0')).toBeInTheDocument();
    expect(screen.queryByText('synthetic-run-a-50')).not.toBeInTheDocument();
    expect(f.mock.calls.some(([url]) => String(url).includes('run-b?limit=50&offset=0'))).toBe(true);
  });
  it('labels pruned shares missing rather than zero energy', async () => {
    mock((url) => url.pathname.endsWith('run-a') ? json(detail(first, 0, 0)) : undefined);
    render(<ArchivedAllocationsPanel />); await select();
    expect(await screen.findByText('Archived shares missing')).toBeInTheDocument();
    expect(screen.getByText('800 J')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });
  it('distinguishes a run that originally allocated no spans', async () => {
    mock((url) => url.pathname.endsWith('run-a') ? json(detail({ ...first, spans_allocated: 0, allocated_joules_total: 0 }, 0, 0)) : undefined);
    render(<ArchivedAllocationsPanel />); await select();
    expect(await screen.findByText('No archived shares in this run')).toBeInTheDocument();
  });
  it('prompts for a token and refetches with the new token', async () => {
    const f = mock((_url, init) => !(init?.headers as Record<string, string>).Authorization ? json({}, 401) : undefined);
    render(<ArchivedAllocationsPanel />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Enter the API token in the sidebar');
    act(() => setAuthToken('synthetic-test-token'));
    await select();
    expect(await screen.findByText('synthetic-run-a-0')).toBeInTheDocument();
    expect(f.mock.calls.every(([url, init]) => !String(url).includes('run-a?') || (init?.headers as Record<string, string>).Authorization === 'Bearer synthetic-test-token')).toBe(true);
    act(() => setAuthToken(''));
    expect(await screen.findByRole('alert')).toHaveTextContent('Authentication required');
    expect(screen.queryByText('synthetic-run-a-0')).not.toBeInTheDocument();
  });
  it('shows unknown run 404 instead of stale shares', async () => {
    mock((url) => url.pathname.endsWith('run-b') ? json({ detail: 'not found' }, 404) : undefined);
    render(<ArchivedAllocationsPanel />); await select();
    expect(await screen.findByText('synthetic-run-a-0')).toBeInTheDocument();
    await select('run-b');
    expect(await screen.findByRole('alert')).toHaveTextContent('This archived allocation run was not found');
    expect(screen.queryByText('synthetic-run-a-0')).not.toBeInTheDocument();
  });
  it('does not treat a non-paginated API response as empty history', async () => {
    mock((url) => url.pathname.endsWith('run-a') ? json({ run: first, allocations: [] }) : undefined);
    render(<ArchivedAllocationsPanel />); await select();
    expect(await screen.findByRole('alert')).toHaveTextContent('invalid or non-paginated response');
  });
  it('rejects cross-run history returned by the API', async () => {
    mock((url) => url.pathname.endsWith('run-a') ? json({ ...detail(first, 0, 1), allocations: [row('run-b', 0)] }) : undefined);
    render(<ArchivedAllocationsPanel />); await select();
    expect(await screen.findByRole('alert')).toHaveTextContent('invalid or non-paginated response');
  });
  it('ignores a stale response when a different run is selected', async () => {
    let resolve!: (response: Response) => void;
    mock((url) => url.pathname.endsWith('run-a') ? new Promise<Response>((r) => { resolve = r; }) : undefined);
    render(<ArchivedAllocationsPanel />); await select();
    await waitFor(() => expect(resolve).toBeDefined());
    expect(screen.getByRole('status')).toHaveTextContent('Loading archived run');
    await select('run-b'); expect(await screen.findByText('synthetic-run-b-0')).toBeInTheDocument();
    await act(async () => resolve(json(detail(first))));
    expect(screen.queryByText('synthetic-run-a-0')).not.toBeInTheDocument();
  });
});
