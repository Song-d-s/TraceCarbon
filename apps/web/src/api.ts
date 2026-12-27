export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

function describeDetail(body: unknown): string | null {
  if (body == null) return null;
  if (typeof body === 'string') return body;
  if (typeof body === 'object' && 'detail' in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((item) => {
          if (item && typeof item === 'object') {
            const record = item as { loc?: unknown[]; msg?: string };
            const loc = Array.isArray(record.loc) ? record.loc.filter((part) => part !== 'body').join('.') : '';
            return loc ? `${loc}: ${record.msg ?? 'invalid value'}` : (record.msg ?? 'invalid value');
          }
          return String(item);
        })
        .join('; ');
    }
  }
  return null;
}

export async function apiGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, { headers: { Accept: 'application/json' }, signal });
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error;
    throw new ApiError(0, 'Cannot reach the TraceCarbon API. Is `tracecarbon serve` running?');
  }
  let body: unknown = null;
  if (!response.ok) {
    try {
      body = await response.json();
    } catch {
      // Keep null; the status code is enough to describe the failure.
    }
    throw new ApiError(response.status, describeDetail(body) ?? `Request failed with HTTP ${response.status}.`);
  }
  return (await response.json()) as T;
}

export async function apiSend<T>(
  path: string,
  options: { method?: string; json?: unknown; form?: FormData },
): Promise<T> {
  const init: RequestInit = { method: options.method ?? 'POST', headers: { Accept: 'application/json' } };
  if (options.form) {
    init.body = options.form;
  } else if (options.json !== undefined) {
    init.headers = { ...init.headers, 'Content-Type': 'application/json' };
    init.body = JSON.stringify(options.json);
  }
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new ApiError(0, 'Cannot reach the TraceCarbon API. Is `tracecarbon serve` running?');
  }
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    // Non-JSON response; handled below.
  }
  if (!response.ok) {
    throw new ApiError(response.status, describeDetail(body) ?? `Request failed with HTTP ${response.status}.`);
  }
  return body as T;
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.detail;
  if (error instanceof Error) return error.message;
  return 'Unexpected error.';
}
