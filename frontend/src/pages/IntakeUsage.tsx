import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button } from "@fluentui/react-components";
import { api } from "../api/client";
import { CATEGORY, SOURCE } from "./catalog";
import { ErrorBar, Kpi } from "./common";

interface Intake { enabled: boolean; backend: string; bucket: string; prefix: string; interval_s: number; log_fallback: boolean;
                   running: boolean; last_poll: string | null; last_result: unknown; last_error: string | null; polls: number;
                   counts: Record<string, number>; recent_failures: { key: string; attempts: number; error: string; at: string }[] }
interface Usage { fix_verification: Record<string, { success: number; failed: number }>;
                 review: { correct: number; wrong: number; accuracy: number | null };
                 llm_enabled: boolean; llm_model: string; daily_cap: number; used_last_24h: number;
                  price_in_per_1m: number; price_out_per_1m: number;
                  by_purpose: { purpose: string; model: string; calls: number; tokens_in: number; tokens_out: number; cost_usd: number }[];
                  incidents_by_source: Record<string, number>; incidents_by_category: Record<string, number> }
interface Rules { rules: { id: string; category: keyof typeof CATEGORY; title: string; description: string; rerun_safe: boolean; dependency: string }[] }

export default function IntakeUsage() {
  const qc = useQueryClient();
  const intake = useQuery({ queryKey: ["intake"], queryFn: () => api.get<Intake>("/intake/status"), refetchInterval: 10000 });
  const usage = useQuery({ queryKey: ["usage"], queryFn: () => api.get<Usage>("/usage/summary?days=7") });
  const rules = useQuery({ queryKey: ["rules"], queryFn: () => api.get<Rules>("/triage/rules") });
  const poll = useMutation({ mutationFn: () => api.post("/intake/poll"), onSuccess: () => qc.invalidateQueries() });
  const reload = useMutation({ mutationFn: () => api.post("/triage/reload"), onSuccess: () => qc.invalidateQueries({ queryKey: ["rules"] }) });
  const i = intake.data, u = usage.data;
  const total = Object.values(u?.incidents_by_source ?? {}).reduce((a, b) => a + b, 0);
  const free = total - (u?.incidents_by_source.ai ?? 0) - (u?.incidents_by_source.none ?? 0);
  const totalCost = (u?.by_purpose ?? []).reduce((a, p) => a + p.cost_usd, 0);

  return (
    <>
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Intake</h2>
        {i && (
          <>
            <div className="row">
              <Badge color={i.running ? "success" : "subtle"}>{i.running ? `polling every ${i.interval_s}s` : "background polling off"}</Badge>
              <span className="muted">{i.backend === "s3" ? `s3://${i.bucket}/${i.prefix}` : "local folder (dev)"}{i.log_fallback ? " · log-folder fallback on" : ""}</span>
              <Button size="small" onClick={() => poll.mutate()} disabled={poll.isPending}>Poll now</Button>
            </div>
            <p className="muted">Last poll: {i.last_poll ? new Date(i.last_poll).toLocaleString() : "never"} · handled: {JSON.stringify(i.counts)}</p>
            {i.last_error && <ErrorBar error={i.last_error} />}
            {i.recent_failures.length > 0 && (
              <table className="t"><thead><tr><th>Item</th><th>Attempts</th><th>Error</th></tr></thead>
                <tbody>{i.recent_failures.map((f) => <tr key={f.key}><td className="mono">{f.key}</td><td>{f.attempts}</td><td>{f.error}</td></tr>)}</tbody></table>
            )}
          </>
        )}
        <ErrorBar error={intake.error || poll.error} />
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>AI usage &amp; cost (7 days, live runs)</h2>
        {u && (
          <>
            <div className="kpis">
              <Kpi label="Incidents" value={total} />
              <Kpi label="Answered with 0 AI tokens" value={total ? `${Math.round((100 * free) / total)}%` : "–"} />
              <Kpi label="AI tokens last 24h" value={`${u.used_last_24h.toLocaleString()} / ${u.daily_cap.toLocaleString()}`} />
              <Kpi label="Cost (7 days)" value={`$${totalCost.toFixed(4)}`} />
              <Kpi label="LLM" value={u.llm_enabled ? u.llm_model : "off"} />
              <Kpi label="Diagnosis accuracy (reviewed)" value={u.review.accuracy == null ? "–" : `${Math.round(100 * u.review.accuracy)}% of ${u.review.correct + u.review.wrong}`} />
              <Kpi label="Fixes verified by rerun" value={(() => {
                const v = Object.values(u.fix_verification); const ok = v.reduce((a, b) => a + b.success, 0); const n = ok + v.reduce((a, b) => a + b.failed, 0);
                return n ? `${ok} / ${n}` : "–";
              })()} />
            </div>
            <div className="grid2" style={{ marginTop: 12 }}>
              <table className="t"><thead><tr><th>Answer source</th><th>Incidents</th></tr></thead>
                <tbody>{Object.entries(u.incidents_by_source).map(([k, v]) => <tr key={k}><td>{SOURCE[k] ?? k}</td><td>{v}</td></tr>)}</tbody></table>
              <table className="t"><thead><tr><th>Category</th><th>Incidents</th></tr></thead>
                <tbody>{Object.entries(u.incidents_by_category).map(([k, v]) => <tr key={k}><td>{CATEGORY[k as keyof typeof CATEGORY]?.label ?? k}</td><td>{v}</td></tr>)}</tbody></table>
            </div>
            <table className="t" style={{ marginTop: 12 }}>
              <thead><tr><th>Purpose</th><th>Model</th><th>Calls</th><th>Tokens in</th><th>Tokens out</th><th>Cost</th></tr></thead>
              <tbody>{u.by_purpose.map((p) => <tr key={p.purpose + p.model}><td>{p.purpose}</td><td>{p.model}</td><td>{p.calls}</td>
                <td>{p.tokens_in.toLocaleString()}</td><td>{p.tokens_out.toLocaleString()}</td><td>${p.cost_usd.toFixed(4)}</td></tr>)}</tbody>
            </table>
            <p className="muted">Price: ${u.price_in_per_1m} / 1M input tokens, ${u.price_out_per_1m} / 1M output tokens.</p>
          </>
        )}
      </div>

      <div className="card">
        <div className="row"><h2 style={{ margin: 0 }}>Known-error rules</h2>
          <Button size="small" onClick={() => reload.mutate()}>Reload rules.yaml</Button></div>
        <ErrorBar error={reload.error} />
        <table className="t" style={{ marginTop: 8 }}>
          <thead><tr><th>Rule</th><th>Category</th><th>Title</th><th>Auto-rerun safe</th><th>Outage of</th></tr></thead>
          <tbody>{rules.data?.rules.map((r) => (
            <tr key={r.id}><td className="mono">{r.id}<div className="muted">{r.description}</div></td>
              <td><Badge color={CATEGORY[r.category].color}>{CATEGORY[r.category].label}</Badge></td>
              <td>{r.title}</td><td>{r.rerun_safe ? "yes" : "no"}</td><td>{r.dependency || "–"}</td></tr>
          ))}</tbody>
        </table>
      </div>
    </>
  );
}
