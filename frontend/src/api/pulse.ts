// Types for the Genie Pulse endpoints (/pulse/*, /incidents/{id}/journey).
export type HealthStatus = "ok" | "warn" | "down" | "off" | "unknown";
export interface HealthItem { name: string; kind: "component" | "dependency"; label: string; purpose: string; status: HealthStatus;
  detail: string; latency_ms: number | null; checked_at: string | null; uptime_24h: number | null; history: { at: string; status: HealthStatus }[] }
export interface HealthSnap { service: HealthStatus; dependencies: HealthStatus; components: HealthItem[]; connections: HealthItem[]; degraded: string[] }
export interface Overview {
  kpis: { logs_24h: number; incidents_24h: number; awaiting_triage: number; awaiting_rerun: number; l2_escalations: number; outages: number;
    known_issues_open: number; resolved_24h: number; answered_automatically_pct: number | null; sla_at_risk: number; sla_breached: number;
    tokens_24h: number; cost_24h_usd: number; ai_calls_24h: number };
  answered_by_24h: { source: string; label: string; count: number }[];
  open_by_state: Record<string, number>;
  safety: { masked_items_24h: number; injection_blocked_24h: number; leak_blocked_24h: number; awaiting_l2_approval: number };
  health: { service: HealthStatus; dependencies: HealthStatus; degraded: string[] };
}
export interface PipeStep { step: string; label: string; status: string; detail: string; ms?: number }
export interface JourneyEvent { at: string; stage: string; title: string; detail: string; actor: string; jira_key?: string }
export type SlaState = "met" | "breached" | "at_risk" | "on_track";
export interface SlaTicket { key: string; bot: string; task: string; summary: string; status: string; status_category: string; assignee: string;
  created_at: string; picked_at: string | null; updated_at: string | null; done_at: string | null;
  pickup: { due: string; state: SlaState }; update: { due: string; state: SlaState } }
export interface Journey { incident_id: number; run_id: string; state: string; pipeline: PipeStep[]; events: JourneyEvent[];
  next_action: { who: string; text: string; action?: { label: string; to?: string; jira?: string } }; ai_calls: { id: number; at: string; purpose: string; model: string; ok: boolean; tokens: number; cost_usd: number; latency_ms: number }[];
  sla: SlaTicket | null }
export interface SlaTargets { pickup_hours: number; update_business_days: number; at_risk_pct: number }
export interface SlaBoard { targets: SlaTargets; days: number; tickets: SlaTicket[];
  summary: { total: number; open: number; at_risk: number; breached: number; pickup_met_pct: number | null; update_met_pct: number | null; awaiting_pickup: number } }
export interface AiCallRow { id: number; at: string; purpose: string; model: string; run_id: string; incident_id: number | null; ref: string;
  prompt_version: string; ok: boolean; error: string; tokens_in: number; tokens_out: number; cost_usd: number; latency_ms: number }
export interface AiCallFull extends AiCallRow { system_prompt: string; prompt: string; answer: string }

export const HEALTH_LABEL: Record<string, { icon: string; label: string }> = {
  ok: { icon: "✓", label: "Healthy" }, warn: { icon: "!", label: "Degraded" }, down: { icon: "✕", label: "Down" },
  off: { icon: "–", label: "Not used" }, unknown: { icon: "?", label: "Not checked" },
};
export const SLA_LABEL: Record<SlaState, string> = { met: "Met", breached: "Breached", at_risk: "At risk", on_track: "On track" };
export const fmtTime = (iso?: string | null) => iso ? new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "–";
