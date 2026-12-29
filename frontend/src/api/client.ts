import { activeZone } from "../time";
// Thin typed wrapper over the FastAPI /api/v1 endpoints.
export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  // X-Requested-With: the server refuses changes without it (CSRF protection for the session cookie)
  const headers: Record<string, string> = { "X-Requested-With": "genie", "X-Genie-TZ": activeZone(), ...(init.headers as Record<string, string>) };
  if (init.body && !(init.body instanceof FormData)) headers["Content-Type"] = "application/json";
  const res = await fetch(`/api/v1${path}`, { ...init, headers, credentials: "same-origin" });
  if (res.status === 401 && !path.startsWith("/auth/")) window.dispatchEvent(new Event("genie:signed-out"));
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

/** Download the original bot log of an incident (L2 / managers). Keeps the log's own file name; no path is shown. */
export function downloadIncidentLog(id: number): Promise<void> {
  return downloadFile(`/incidents/${id}/log`, `incident-${id}.log`);
}

/** Save a file the API returns as an attachment, under the name the server gives. */
export async function downloadFile(path: string, fallback: string, body?: unknown): Promise<void> {
  const headers: Record<string, string> = { "X-Requested-With": "genie", "X-Genie-TZ": activeZone() };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(`/api/v1${path}`, { method: body === undefined ? "GET" : "POST", headers, credentials: "same-origin",
    body: body === undefined ? undefined : JSON.stringify(body) });
  if (res.status === 401) window.dispatchEvent(new Event("genie:signed-out"));
  if (!res.ok) {
    let msg = res.statusText;
    try { const b = await res.json(); msg = typeof b.detail === "string" ? b.detail : msg; } catch { /* not JSON */ }
    throw new ApiError(res.status, msg);
  }
  const cd = res.headers.get("content-disposition") ?? "";
  const star = /filename\*=UTF-8''([^;]+)/i.exec(cd);
  const plain = /filename="([^"]+)"/i.exec(cd);
  const name = star ? decodeURIComponent(star[1]) : plain ? plain[1] : fallback;
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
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
  index_status?: { state: string; reason: string; version: number | null };
  index_docs?: number;
  pilot_mode: "shadow" | "live";
  jira_browse_url?: string;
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
  source: "csv" | "jira" | "article" | "group" | "ai" | "findings";
  jira: { epic_names: string[]; summary_text: string; extra_jql: string; max_comments: number; project_key?: string } | null;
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
             summary: string; exception_type: string; text: string; match?: "task" | "bot" | "";
             tier?: string; fix_source?: string; review_status?: string; verified_fix?: boolean }[];
}

export type Category = "EXTERNAL_DEPENDENCY" | "ENVIRONMENT" | "ACCESS" | "DATA" | "BOT_DEFECT" | "UNKNOWN";

export interface IncidentSummary {
  id: number; run_id: string; created_at: string; bot: string; task: string; origin: string; mode: string; user_id: string;
  log_available?: boolean; // the original log can be downloaded (L2 / managers only)
  simulated?: boolean; // made by the GenieGuard simulator (DEV / UAT)
  failure_type: string; category: Category; source: string; rule_id: string; verified: boolean; confidence: number;
  state: string; title: string; exception_type: string; signature: string;
  rerun: { allowed?: boolean; mode?: string; reason?: string }; ticket: { recommended?: boolean; auto_submit?: boolean };
  tokens: number; cost_usd: number; duration_ms: number;
  review_verdict?: string;
  answered_by?: string;
  trace?: string[];
  known_issue_id?: number | null; known_issue?: { id: number; jira_key: string } | null;
  ki_match?: string; // how it joined its known issue ("same error", "similar wording 0.94", "same error in shared code …")
  ki_suggest?: { ki_id: number; score: number; why: string } | null; // possibly the same problem – L2 decides
}

export interface TicketRequest {
  id: number; source: "user" | "auto"; urgency: string; comments: string;
  status: "pending" | "raised" | "linked" | "handled" | "rejected" | "failed";
  jira_key: string; submitted_at: string; handled_by: string; note: string;
  jira_attempts: number; jira_error: string; jira_url: string; jira_enabled: boolean; jira_create_mode: "auto" | "approve";
  jira: { status: string; status_category: string; assignee: string; resolution: string; occurrences: number; synced_at: string | null } | null;
}

export interface NotificationItem {
  id: number; kind: string; incident_id: number | null; ref: string; targets: string[]; recipients: string[];
  redirected: number; subject: string; status: string; attempts: number; error: string; created_at: string;
  sent_at: string | null; body_html?: string;
}

export interface Outcome { result: "success" | "failed" | "not_rerun" | "clean_run"; rerun_run_id: string | null; trigger: string;
                           exit_code: number | null; at: string }

export interface QueueItem extends IncidentSummary {
  ticket_request: TicketRequest | null; outcome: Outcome | null; review_verdict: string;
}

export interface IncidentDetail extends IncidentSummary {
  outcome: Outcome | null;
  review: { by: string; at: string | null; verdict: string; corrected_category: string; note: string };
  closed_reason: string;
  ticket_request: TicketRequest | null;
  runs?: { id: number; run_id: string; state: string; result: string; duration: string; first_seen: string; ended_at: string | null;
    incident_id: number | null; rerun_of: number | null; is_long: boolean; simulated: boolean; last_step: string }[];
  long_run?: { id: number; state: string; minutes_running: number; silent_minutes: number; last_step: string; progress: string; reports: number; first_seen: string } | null;
  jira?: { key: string; status: string; status_category: string; assignee: string; via_known_issue: boolean; known_issue_status: string; previous_keys: string[] } | null;
  error_message: string;
  status_written: boolean;
  verified_answer: VerifiedAnswerInfo | null;
  closed_at?: string | null;
  decision: { title: string; message: string; user_steps: string[]; owner: string; ai_generated: boolean;
              dependency_incident: { id: number; dependency: string; status: string } | null;
              l2_suggestion?: L2Suggestion; l2_suggestion_error?: string;
              partial?: { completed: boolean; failed_items: number; error_kinds: number };
              category?: string; technical_summary?: string; notes?: string[];
              user_view?: { what: string; who: string; steps: string[]; next: string } };
  evidence: { masking_counts: Record<string, number>; groups: IncidentGroup[]; breadcrumbs: string[];
              data_warnings?: { count: number; items: { message: string; count: number }[]; user_hint: string } | null;
              error_text: string; log_excerpt: { line: number; ts: string; level: string; text: string }[];
              similar: { jira_key: string; score: number; band: string; summary: string; tier?: string; fix?: string }[];
              notes: string[]; technical_summary: string;
              outcome?: { kind: string; completed: boolean; partial: boolean; errors: number; warnings: number } };
  run: { parent_run_id: string | null; bot_version: string; machine: string; exit_code: number | null;
         last_step: string; write_step_reached: boolean; started_at: string; ended_at: string;
         utc_offset_min?: number | null; tz_source?: string | null } | null;
}

export type Role = "viewer" | "admin" | "manager";
export interface Me { user_id: string; display_name: string; role: Role; auth_mode: "dev" | "trusted_header" | "login";
                      expires_at: string | null; env: Meta["env"] }
export interface AuthInfo { env: Meta["env"]; version: string; auth_mode: Me["auth_mode"] }

export interface BotTask {
  id: number; bot: string; task: string; enabled: boolean; write_step_markers: string[] | null; notes: string;
  first_seen: string; last_seen: string; runs: number; incidents: number;
}
export interface BotList {
  items: BotTask[]; days: number; default_write_step_markers: string[]; log_prefix: string; log_key_pattern: string;
}

export type KnownIssueStatus = "proposed" | "confirmed" | "fix_released" | "resolved" | "closed_not_fixed" | "regression" | "dismissed"
  | "in_testing" | "testing_failed" | "ready_to_close" | "l1_resolved" | "reruns_ok";
export interface KiTesting {
  active: boolean; round: number; started_at: string | null; users: number; passed: number; failed: number; waiting: number;
  clean_reruns: number; tasks: number; reminded_at: string | null; ready_at: string | null; overdue_at: string | null;
  rows: { user_id: string; state: "passed" | "failed" | "waiting"; tasks: string[]; passed_at: string | null; failed_at: string | null }[];
}
export interface KiTestingSettings { testing_statuses: string[]; reminder_business_days: number; team_notice_business_days: number }
export interface KnownIssue {
  id: number; bot: string; title: string; category: Category; status: KnownIssueStatus; match_kind: "rule" | "error" | "similar";
  exception_type: string; error_message: string; jira_key: string; workaround: string; l2_note: string; regression: boolean;
  first_seen: string; last_seen: string; confirmed_by: string; confirmed_at: string | null; resolved_at: string | null;
  runs: number; users: number; tasks: string[];
  fix_text: string; jira_resolution: string; previous_keys: string[]; fix_closed_at: string | null;
  jira_status?: string; jira_done?: boolean;
  l1_check?: L1Check | null;
  rerun_check?: { from: string; at: string; users: number; runs: number; tasks: number; intermittent?: boolean;
    l2?: string; l2_by?: string; l2_at?: string; kept_open_at?: string } | null;
  confidence?: "high" | "medium" | ""; needs_check?: boolean; auto?: boolean; other_bots?: string[]; shared_frame?: string;
}
export interface KiGroupingSettings {
  similar: number; suggest: number; auto_ticket: boolean; auto_ticket_users: number; auto_ticket_runs: number;
  cross_bot: boolean; shared_code: string[];
}
export interface L1Check {
  verdict: "correct" | "wrong" | "partial"; corrected_category: string; steps: string[]; note: string; by: string; at: string;
  approved?: string[]; answer_checked?: { category: string; title: string; source: string };
}
export interface L1Answer {
  category: Category; source: string; title: string; message: string; user_steps: string[]; rerun_safe: boolean;
  runs: number; incident_id: number; signatures: string[]; reviewed: { correct: number; wrong: number };
}
export interface KnownIssueDetail extends KnownIssue {
  conditions?: import("../pages/MatchEditor").Match[];
  incidents: { id: number; created_at: string; task: string; state: string; source: string; title: string; user: string; log_available?: boolean; bot?: string; how?: string }[];
  affected_users: { user: string; runs: number; last_seen: string; tasks: string[] }[];
  by_task?: { bot: string; task: string; runs: number; user_count: number; users: string[]; first: string; last: string }[];
  user_ids_shown: boolean;
  fix_check: { waiting: number; rerun_ok: number; rerun_failed: number; no_rerun: number };
  jira: { status: string; assignee: boolean; resolution: string } | null;
  testing?: KiTesting;
  l1_answers?: L1Answer[];
  reruns?: { pairs: number; ok: number; failed: number; pending: number; runs: number; users: number; tasks: number; all_ok: boolean };
  recovered?: number; suggest_rerun_workaround?: boolean;
  grouping?: { kind: string; reason: string; common_error: string; rule_id: string; extra_conditions: number; tasks: number;
               variants: { exception_type: string; message: string; runs: number }[]; categories: Record<string, number> };
}
export interface KnownIssueList {
  enabled: boolean; jira_enabled: boolean;
  rules: { defect_min_runs: number; user_side_min_users: number; user_side_min_runs: number; window_days: number; digest_hours: number };
  items: KnownIssue[];
}

export interface VerifiedAnswerInfo {
  approved_by: string; approved_at: string; enabled: boolean; hits: number; proven: number; failed: number;
  answer: { category: Category; title: string; message: string; user_steps: string[]; rerun_safe: boolean };
}
export type StatusBucket = "open" | "waiting" | "resolved" | "closed" | "all";

export interface ConsoleSummary {
  kpis: { open: number; needs_triage: number; in_progress: number; resolved_24h: number; avg_hours_to_resolve: number | null };
  counts: { incidents_open: number; known_to_confirm: number; tickets_pending: number; ai_suggestions?: number; my_work?: number };
  health: { name: string; state: "ok" | "warn" | "down" | "off"; detail: string }[];
  bell: { label: string; count: number; to: string; min: Role }[];
  pilot_mode: string; env: string;
}

export interface L2Suggestion {
  likely_root_cause: string; workaround: string; permanent_fix: string; checks: string[];
  possible_causes?: { cause: string; confidence: number; evidence: string[]; how_to_confirm: string }[];
  confidence: number; based_on: string[]; model: string; at: string; tokens: number; cost_usd: number;
}

export interface CodeFinding {
  id: number; kind: "code" | "data"; bot: string; message: string; status: "new" | "acknowledged" | "fixed" | "ignored"; occurrences: number;
  runs: number; users: number; tasks: string[]; first_seen: string; last_seen: string; jira_key: string; fixed_in: string;
  has_fix: boolean; in_kb: boolean;
}
/** AI change suggestion for pasted C# code – the code itself is never stored, only this answer + a fingerprint. */
export interface CodeFix {
  likely_cause_in_code: string; proposed_change: string; diff: string; risk: string; tests: string[]; confidence: number;
  model: string; at: string; by: string; tokens: number; cost_usd: number; file_name: string; lines_sent: number;
  from_line: number; to_line: number; code_sha256: string; redacted: number;
  accepted_by?: string; accepted_at?: string; // L2 accepted it: only then is it explained in Jira and the KB
}
/** What "Raise Jira ticket" would send for a code finding. */
export interface FindingJiraPreview { summary: string; description: string; labels: string[]; code_fix_left_out: boolean; jira_key: string }
/** Same rule as the backend: a paragraph with code or a diff in it. Code never goes to Jira. */
export function looksLikeCode(text: string): boolean {
  const strong = /^\s*@@|^(\+\+\+|---)\s|[;{}]\s*$|=>|^\s*(public|private|protected|internal|static|var|using|namespace|return|if|else|foreach|for|while|try|catch|finally|throw|new)\b.*[;({]|^(\t| {4,})\S/;
  return (text || "").split(/\n\s*\n/).some((p) => {
    const lines = p.split("\n").filter((l) => l.trim());
    if (lines.some((l) => strong.test(l))) return true;
    return lines.filter((l) => /^[+-](?![+-])/.test(l)).length >= 2 && lines.some((l) => l.startsWith("+"));
  });
}
export interface CodeCheck {
  ok: boolean; blocked: { line: number; kind: string }[]; lines_sent: number; window: string; from_line: number; to_line: number;
  redacted: number; masked: number; tokens: number; cost_usd: number; enabled: boolean; file_name: string;
}
export interface CodeFixSettings { enabled: boolean; note: string; changed_by: string; max_lines: number }
export interface CodeFindingDetail extends CodeFinding {
  ai_suggestion: L2Suggestion | null; ai_available: boolean; ai_estimate: { tokens: number; cost_usd: number };
  code_fix?: CodeFix | null;
  sample: string; l2_cause: string; l2_fix: string; updated_by: string; updated_at: string | null; signature: string;
  recent_runs: { run_id: string; task: string; count: number; seen_at: string; incident_id: number | null; user: string }[];
}
