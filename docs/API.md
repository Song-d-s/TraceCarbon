# CSV exports

## Allocation runs over time

`tracecarbon export allocation-runs --db ledger.db --out runs.csv` and
`GET /api/v1/export/allocation-runs` return one row per retained allocation run,
ordered by `created_at` ascending, then `run_id` ascending. There is no page limit.
The API sends `tracecarbon-allocation-runs.csv` as a `text/csv` attachment. Omit
`--out` for CSV on stdout. An empty selection returns the header alone.

Use `start` and `end` (CLI `--start` and `--end`) to select run windows that
overlap the half-open interval `[start, end)`. Rows keep the full run window and
totals. `policy` (`--policy`) selects a policy id. `run_id` (`--run-id`) selects a
single run. A missing or pruned id gives HTTP 404 or CLI exit 2. A known run
excluded by other filters gives just the header. Invalid windows and unknown
policies give HTTP 422 or CLI exit 2.

## Column order

```csv
run_id,schema_version,created_at,window_start,window_end,policy,policy_version,policy_parameters,engine_version,observations_considered,observations_allocated,observations_skipped,spans_considered,spans_allocated,matched_observation_joules,allocated_joules_total,unattributed_joules_total,archived_share_count,share_history,archived_observation_evidence_classes,warnings
```

The run payload supplies the policy, window, counts, energy totals in joules and
warnings. These are policy results. Two runs can cover the same observations,
so adding rows can double count energy. The export never adds across runs or
recalculates an older run from current shares.

- `archived_share_count` counts retained per-span shares for this run only.
  `share_history` is `present` if any remain, `missing` if the run allocated
  spans but no shares remain, or `no_shares` if it allocated no spans.
  `present` cannot establish that every original share survived retention.
- `archived_observation_evidence_classes` lists the distinct evidence classes
  (including `synthetic`) of surviving observations linked to archived shares,
  sorted by name. An empty list means no such evidence is available. It cannot
  classify missing shares or energy that was never attributed to a span.
- `policy_parameters`, `archived_observation_evidence_classes` and `warnings` are
  compact JSON cells. See [CSV serialization and the other exports](DATA_MODEL.md#csv-exports-read-only)
  for formatting and per-run detail.
