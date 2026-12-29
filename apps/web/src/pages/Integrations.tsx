import type { AdaptersResponse, AdapterInfo } from '../types';
import { PageHead } from '../components/PageHead';
import { Badge, CodeBlock, ErrorNotice, Icon, Loading, Notice, Panel } from '../components/ui';
import { useApi } from '../hooks/useApi';

function AdapterCard({ adapter }: { adapter: AdapterInfo }) {
  const planned = adapter.status !== 'available';
  return (
    <article className={`adapter-card${planned ? ' is-planned' : ''}`} aria-label={`${adapter.name} adapter`}>
      <div className="adapter-top">
        <div>
          <h3 className="adapter-name">{adapter.name}</h3>
          <span className="adapter-id">{adapter.id}</span>
        </div>
        {planned ? <Badge tone="muted">Planned</Badge> : <Badge tone="ok">Available</Badge>}
      </div>

      <dl className="adapter-meta">
        <dt>Source</dt>
        <dd>{adapter.source}</dd>
        <dt>Checked</dt>
        <dd>{adapter.source_version_checked ?? 'not applicable'}</dd>
        <dt>Licence</dt>
        <dd>{adapter.license}</dd>
        {adapter.required_permissions.length > 0 && (
          <>
            <dt>Needs</dt>
            <dd>{adapter.required_permissions.join(', ')}</dd>
          </>
        )}
        {adapter.documentation_url && (
          <>
            <dt>Docs</dt>
            <dd>
              <a href={adapter.documentation_url} target="_blank" rel="noreferrer">
                Source documentation <Icon name="external" size={12} />
              </a>
            </dd>
          </>
        )}
      </dl>

      {planned ? (
        <p className="field-hint">
          Not implemented. Importing this id fails with an explicit error; the entry records intent only, so the registry
          does not overstate coverage.
        </p>
      ) : (
        <>
          {adapter.capabilities.length > 0 && (
            <div>
              <div className="adapter-block-label">Reads</div>
              <ul className="bullet-list is-accent">
                {adapter.capabilities.map((item, index) => (
                  <li key={index}>{item}</li>
                ))}
              </ul>
            </div>
          )}
          {adapter.limitations.length > 0 && (
            <div>
              <div className="adapter-block-label">Limits to keep in mind</div>
              <ul className="bullet-list">
                {adapter.limitations.map((item, index) => (
                  <li key={index}>{item}</li>
                ))}
              </ul>
            </div>
          )}
          {adapter.sample_command && (
            <div>
              <div className="adapter-block-label">Example command</div>
              <CodeBlock code={adapter.sample_command} wrap copyLabel={`Copy example command for ${adapter.name}`} />
            </div>
          )}
        </>
      )}
    </article>
  );
}

export function IntegrationsPage() {
  const adapters = useApi<AdaptersResponse>('/api/v1/adapters');

  const available = adapters.data?.adapters.filter((a) => a.status === 'available') ?? [];
  const planned = adapters.data?.adapters.filter((a) => a.status !== 'available') ?? [];

  return (
    <>
      <PageHead
        eyebrow="Ledger 06 · Integrations"
        title="Bring your own evidence."
        lede="TraceCarbon integrates with the OpenTelemetry Collector and existing energy tools instead of replacing them. Adapters are pure parsers from exported text to validated observations; they never call the network, never claim a class they cannot justify, and never hide a limitation."
        side={
          <>
            <a className="btn" href="/openapi.json" target="_blank" rel="noreferrer">
              OpenAPI JSON <Icon name="external" size={14} />
            </a>
            <a className="btn" href="/docs" target="_blank" rel="noreferrer">
              Swagger UI <Icon name="external" size={14} />
            </a>
          </>
        }
      />

      <div className="stack">
        <Notice tone="info" tag="Read this first">
          Every adapter below reads a <strong>file or snapshot you already exported</strong>. TraceCarbon ships no daemon
          that reads hardware, no grid-intensity client, no embodied-emissions factor database and no analytics. If a
          source is not listed as available, it is not implemented — planned entries exist so gaps are visible.
        </Notice>

        <section aria-labelledby="adapters-heading">
          <div className="row-between" style={{ marginBottom: 12 }}>
            <div>
              <h2 id="adapters-heading" className="panel-title">
                Measurement adapters
              </h2>
              <p className="field-hint" style={{ marginTop: 4 }}>
                {adapters.data
                  ? `${available.length} available · ${planned.length} planned · imported observations are never upgraded by TraceCarbon`
                  : 'Loading registry…'}
              </p>
            </div>
          </div>

          {adapters.loading && !adapters.data && (
            <Panel>
              <Loading label="Loading adapters" />
            </Panel>
          )}
          {adapters.error && <ErrorNotice message={adapters.error} onRetry={adapters.reload} />}
          {adapters.data && (
            <div className="stack">
              <div className="adapter-grid">
                {available.map((adapter) => (
                  <AdapterCard key={adapter.id} adapter={adapter} />
                ))}
              </div>
              {planned.length > 0 && (
                <div>
                  <h3 className="subhead" style={{ marginTop: 10 }}>
                    Planned · not implemented
                  </h3>
                  <div className="adapter-grid">
                    {planned.map((adapter) => (
                      <AdapterCard key={adapter.id} adapter={adapter} />
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </section>

        <div className="grid grid-2">
          <Panel
            title="OTLP trace receiver"
            eyebrow="OpenTelemetry native"
            description="Point any OpenTelemetry SDK or Collector exporter at TraceCarbon. Spans are stored after the redaction policy; they are never treated as energy measurements."
          >
            <div className="stack">
              <dl className="def-list">
                <dt>Endpoint</dt>
                <dd className="mono" style={{ fontSize: 12.5 }}>POST /v1/traces</dd>
                <dt>Content types</dt>
                <dd className="mono" style={{ fontSize: 12.5 }}>application/x-protobuf · application/json</dd>
                <dt>Success</dt>
                <dd className="mono" style={{ fontSize: 12.5 }}>200 · ExportTraceServiceResponse / {'{"partialSuccess":{}}'}</dd>
                <dt>Malformed body</dt>
                <dd className="mono" style={{ fontSize: 12.5 }}>400 with a reason</dd>
              </dl>
              <div>
                <div className="adapter-block-label">SDK / Collector environment</div>
                <CodeBlock
                  code={'OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:8420\nOTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf\nOTEL_SERVICE_NAME=my-service'}
                  copyLabel="Copy OpenTelemetry environment variables"
                />
              </div>
              <div>
                <div className="adapter-block-label">Try the bundled JSON example</div>
                <CodeBlock
                  code={'curl -X POST http://127.0.0.1:8420/v1/traces \\\n  -H "Content-Type: application/json" \\\n  --data-binary "@examples/otlp/otlp_json_trace.json"'}
                  wrap
                  copyLabel="Copy OTLP curl example"
                />
              </div>
              <p className="field-hint">
                <span className="mono">examples/otlp/otlp_json_trace.json</span> contains an example trace with a{' '}
                <span className="mono">example.api_key</span> resource attribute that the redaction policy drops. Resource
                attributes are allow-listed by key; sensitive key patterns are always removed and long strings truncated at
                512 characters.
              </p>
            </div>
          </Panel>

          <Panel
            title="Collector and import paths"
            eyebrow="How data arrives"
            description="Two ingestion paths, both local to the API process."
          >
            <div className="stack">
              <div>
                <div className="adapter-block-label">OpenTelemetry Collector exporter</div>
                <CodeBlock
                  code={'exporters:\n  otlphttp/tracecarbon:\n    endpoint: http://tracecarbon:8420\n    tls:\n      insecure: true\n\nservice:\n  pipelines:\n    traces:\n      receivers: [otlp]\n      exporters: [otlphttp/tracecarbon]'}
                  wrap
                  copyLabel="Copy Collector exporter configuration"
                />
              </div>
              <div>
                <div className="adapter-block-label">Measurement snapshot upload</div>
                <CodeBlock
                  code={'curl -X POST http://127.0.0.1:8420/api/v1/import \\\n  -F adapter=codecarbon-csv \\\n  -F file=@examples/codecarbon/emissions.csv \\\n  -F host=demo-host -F container_id=ctr-storefront-01 \\\n  -F service=storefront'}
                  wrap
                  copyLabel="Copy import curl example"
                />
              </div>
              <div>
                <div className="adapter-block-label">Same import from the CLI</div>
                <CodeBlock
                  code={'tracecarbon import codecarbon-csv examples/codecarbon/emissions.csv \\\n  --db data/tracecarbon.db --host demo-host \\\n  --container-id ctr-storefront-01 --service storefront'}
                  wrap
                  copyLabel="Copy import CLI example"
                />
              </div>
              <p className="field-hint">
                Import bodies are capped by <span className="mono">TRACECARBON_MAX_IMPORT_BYTES</span> (default 25 MiB) in
                both the API and the CLI. Re-importing the same snapshot is idempotent: observation ids are deterministic
                and duplicates are skipped.
              </p>
            </div>
          </Panel>
        </div>

        <Notice tone="warn" tag="Not built in">
          There is no CodeCarbon, PowerJoular, Kepler, Scaphandre, Green Metrics Tool or Spanergy runtime dependency
          here — only format import from files or snapshots those tools produce. Green Metrics Tool and Spanergy
          adapters are planned, not implemented. No adapter authenticates to a cloud provider or reads live hardware
          counters; Scaphandre imports need timestamped Prometheus-stored samples because its own /metrics endpoint
          emits no timestamps.
        </Notice>
      </div>
    </>
  );
}
