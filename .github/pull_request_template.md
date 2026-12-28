## What changed

<!-- A short description of the change and why it is needed. -->

## Evidence

<!-- For measurement sources, policies or SCI logic: link docs, versions and dates checked. -->

## Honesty checklist

- [ ] Raw measurements, derived metrics, allocations, estimates and SCI results remain distinct.
- [ ] Any new value shown in the UI/API exposes source, unit, time window, method, quality and limitations.
- [ ] Synthetic fixtures are labelled `synthetic` and are never presented as real data.
- [ ] No certification/compliance claim was added (TraceCarbon produces evidence and calculations, not certificates).
- [ ] Licence implications were checked (PowerJoular GPL-3.0, Green Metrics Tool AGPL-3.0, etc.).
- [ ] Docs / OpenAPI descriptions were updated where behaviour changed.

## Checks run

- [ ] `pytest`
- [ ] `ruff check packages tests apps/demo-service deploy/demo-measurements`
- [ ] `ruff format --check packages tests apps/demo-service deploy/demo-measurements`
- [ ] `mypy packages/tracecarbon/src`
- [ ] `apps/web`: `npm run lint`, `npm test -- --run`, `npm run build`
- [ ] UI screenshots / accessibility check (if UI changed)

## Related issues

<!-- Closes #... -->
