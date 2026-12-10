// Thin typed wrapper over the FastAPI /api/v1 endpoints.
export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { ...(init.headers as Record<string, string>) };
  if (init.body && !(init.body instanceof FormData)) headers["Content-Type"] = "application/json";
  const res = await fetch(`/api/v1${path}`, { ...init, headers });
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const body = await res.json();
      msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, msg);
  }
  return res.json() as Promise<T>;
}

export const api = {
  get: <T>(p: string) => request<T>(p),
  post: <T>(p: string, body?: unknown) =>
    request<T>(p, { method: "POST", body: body instanceof FormData ? body : JSON.stringify(body ?? {}) }),
  put: <T>(p: string, body: unknown) => request<T>(p, { method: "PUT", body: JSON.stringify(body) }),
  patch: <T>(p: string, body: unknown) => request<T>(p, { method: "PATCH", body: JSON.stringify(body) }),
  del: <T>(p: string) => request<T>(p, { method: "DELETE" }),
};

export interface Meta {
  env: "dev" | "uat" | "prod";
  version: string;
  embedding_provider: string;
  embedding_model: string;
  embedding_price_per_1m_tokens: number;
  thresholds: { similar: number; high: number };
  write_step_markers: string[];
  index_version: number | null;
}

export interface Job {
  id: number;
  kind: string;
  status: "queued" | "running" | "succeeded" | "failed";
  progress: number;
  message: string;
  result: Record<string, unknown>;
}

export interface KbImport {
  id: number;
  filename: string;
  uploaded_at: string;
  uploaded_by: string;
  row_count: number;
  columns: string[];
  mapping: Record<string, string[]>;
  filters: { include_statuses?: string[]; require_resolution_text?: boolean };
  status: string;
  stats: Record<string, any>;
  raw_available: boolean;
  error: string | null;
}

export interface KbDoc {
  id?: number;
  jira_key: string;
  status: string;
  summary: string;
  exception_type: string;
  signature: string;
  est_tokens: number;
  included: boolean;
  exclude_reason: string;
  masking_counts: Record<string, number>;
  text?: string;
  masked_text?: string;
}

export interface IncidentGroup {
  signature: string;
  exception_type: string;
  normalised_message: string;
  occurrences: number;
  first_line: number;
  last_line: number;
  current_step: string;
  affected_items: string[];
  frames: string[];
}

export interface LabRun {
  index: number;
  bot: string;
  version: string;
  role: string;
  records: number;
  errors: number;
  last_step: string;
  write_step_reached: boolean;
  breadcrumbs: string[];
  groups: IncidentGroup[];
  log: { line: number; ts: string; level: string; text: string }[];
}

export interface LabResult {
  masked_text: string;
  masking_counts: Record<string, number>;
  leak_findings: { type: string }[];
  records: number;
  unparsed_lines: number;
  runs: LabRun[];
}

export interface SearchResult {
  masked_query: string;
  masking_counts: Record<string, number>;
  index_version: number;
  results: { doc_id: number; jira_key: string; score: number; band: "high" | "similar" | "low";
             summary: string; exception_type: string; text: string }[];
}
