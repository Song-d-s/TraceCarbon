import { useState } from 'react';
import { DefinitionList, EmptyState, ErrorNotice, EvidenceBadge, Field, Loading, Notice, Pagination, Panel } from '../components/ui';
import { fmtNumber, formatDateTime, formatJoules } from '../format';
import { useApi } from '../hooks/useApi';
import type { AllocationRunDetail, AllocationRunsResponse } from '../types';

const LIMIT = 50;
const RECENT_LIMIT = 100;

function ArchivedRunDetail({ runId }: { runId: string }) {
  const [offset, setOffset] = useState(0);
  const detail = useApi<AllocationRunDetail>(`/api/v1/allocations/runs/${encodeURIComponent(runId)}?limit=${LIMIT}&offset=${offset}`);
  if (detail.loading) return <Loading label="Loading archived run" />;
  if (detail.error) return <ErrorNotice message={detail.errorStatus === 404 ? 'This archived allocation run was not found.' : detail.error} onRetry={detail.reload} />;
  const payload = detail.data;
  // Do not render a malformed or mismatched response as the selected run.
  if (!payload || payload.run?.run_id !== runId || !Array.isArray(payload.allocations) ||
      !Number.isInteger(payload.total) || payload.total < 0 || payload.limit !== LIMIT || payload.offset !== offset ||
      payload.allocations.some((row) => row.run_id !== runId) ||
      payload.allocations.length !== Math.min(LIMIT, Math.max(0, payload.total - offset))) {
    return <ErrorNotice message="The archived run returned an invalid or non-paginated response." onRetry={detail.reload} />;
  }
  const { run, allocations, total } = payload;
  const missing = total === 0 && run.spans_allocated > 0;
  return (
    <div className="stack-sm">
      <Notice tone="info" tag="Archived history">
        Only surviving shares for this run are shown. Stored run totals describe the original run, not the sum of surviving shares. Shares are policy allocations, not measurements.
      </Notice>
      <DefinitionList items={[
        ['Run ID', <span className="mono" style={{ overflowWrap: 'anywhere' }}>{run.run_id}</span>],
        ['Created (UTC)', formatDateTime(run.created_at, true)],
        ['Window (UTC)', `${formatDateTime(run.window_start, true)} → ${formatDateTime(run.window_end, true)}`],
        ['Policy', `${run.policy} · version ${run.policy_version}`],
        ['Policy parameters', <code style={{ overflowWrap: 'anywhere' }}>{JSON.stringify(run.policy_parameters ?? {})}</code>],
        ['Original run allocated total', formatJoules(run.allocated_joules_total)],
        ['Original observations skipped (unallocated)', fmtNumber(run.observations_skipped)],
        ['Original run unattributed total', formatJoules(run.unattributed_joules_total)],
        ['Surviving archived shares', missing ? 'Missing' : fmtNumber(total)],
      ]} />
      {run.unattributed.length > 0 && <p className="field-hint">Unattributed energy remains at the observation level; it is not assigned to any archived span.</p>}
      {run.warnings.length > 0 && <Notice tone="warn" tag="Run warnings"><ul>{run.warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul></Notice>}
      {missing ? (
        <EmptyState title="Archived shares missing">This run allocated spans, but its shares are no longer available (for example, after retention pruning or a pre-archive migration). Missing history is not zero energy.</EmptyState>
      ) : total === 0 ? (
        <EmptyState title="No archived shares in this run">The stored run reports no allocated spans.</EmptyState>
      ) : allocations.length === 0 ? (
        <EmptyState title="No surviving shares on this page"><button type="button" className="btn is-small" onClick={() => setOffset(0)}>Back to first page</button></EmptyState>
      ) : (
        <>
          <Pagination total={total} limit={LIMIT} offset={offset} onChange={setOffset} />
          <div className="table-wrap" style={{ position: 'relative' }} tabIndex={0} role="group" aria-label="Surviving archived shares">
            <table className="table is-compact">
              <caption className="sr-only">Surviving archived shares for the selected run</caption>
              <thead><tr><th scope="col">Service</th><th scope="col">Trace / span</th><th scope="col">Observations</th><th scope="col">Allocated share</th><th scope="col">Basis / quality</th></tr></thead>
              <tbody>{allocations.map((row) => (
                <tr key={row.allocation_id}>
                  <td>{row.service_name}</td>
                  <td className="mono" style={{ overflowWrap: 'anywhere' }}>{row.trace_id}<span className="cell-sub">{row.span_id}</span></td>
                  <td style={{ overflowWrap: 'anywhere' }}>{row.observation_ids.join(', ')}</td>
                  <td className="is-nowrap">{formatJoules(row.allocated_joules)} <EvidenceBadge value="allocated" /></td>
                  <td style={{ overflowWrap: 'anywhere' }}>{row.basis}<span className="cell-sub">{row.quality.grade}</span></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        </>
      )}
      <p className="field-hint">{payload.note}</p>
    </div>
  );
}

export function ArchivedAllocationsPanel() {
  const runs = useApi<AllocationRunsResponse>(`/api/v1/allocations/runs?limit=${RECENT_LIMIT}`);
  const [selected, setSelected] = useState('');
  const items = runs.data?.runs;
  const active = items?.some((run) => run.run_id === selected) ? selected : '';
  return (
    <Panel title="Archived allocation runs" eyebrow="Read-only · surviving history"
      description="Inspect up to 100 recent allocation runs separately. Never combine shares from different runs or policies.">
      {runs.loading ? <Loading label="Loading archived allocation runs" /> : runs.error ? (
        <ErrorNotice message={runs.error} onRetry={runs.reload} />
      ) : !Array.isArray(items) ? (
        <ErrorNotice message="The archived runs list returned an invalid response." onRetry={runs.reload} />
      ) : items.length === 0 ? (
        <EmptyState title="No archived allocation runs">Recorded runs will appear here, even when their shares have been pruned.</EmptyState>
      ) : (
        <div className="stack-sm">
          <div className="row-between">
            <Field label="Select archived run" htmlFor="archived-run">
              <select id="archived-run" className="select" style={{ maxWidth: '100%', width: 'min(100%, 38rem)' }} value={active} onChange={(event) => setSelected(event.target.value)}>
                <option value="">Choose a run</option>
                {items.map((run) => <option key={run.run_id} value={run.run_id}>{run.run_id} · {run.policy} · {formatDateTime(run.created_at)}</option>)}
              </select>
            </Field>
            <button type="button" className="btn is-small" onClick={runs.reload}>Refresh runs</button>
          </div>
          {active ? <ArchivedRunDetail key={active} runId={active} /> : <p className="field-hint">Select a run to inspect its policy and archived shares.</p>}
        </div>
      )}
    </Panel>
  );
}
