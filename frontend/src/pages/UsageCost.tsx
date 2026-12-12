import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { CATEGORY, SOURCE } from "./catalog";
import { Kpi } from "./common";

interface Usage { fix_verification: Record<string, { success: number; failed: number }>;
                 review: { correct: number; wrong: number; accuracy: number | null };
                 llm_enabled: boolean; llm_model: string; daily_cap: number; used_last_24h: number;
                  price_in_per_1m: number; price_out_per_1m: number;
                  by_purpose: { purpose: string; model: string; calls: number; tokens_in: number; tokens_out: number; cost_usd: number }[];
                  incidents_by_source: Record<string, number>; incidents_by_category: Record<string, number> }

export default function UsageCost() {
  const usage = useQuery({ queryKey: ["usage"], queryFn: () => api.get<Usage>("/usage/summary?days=7") });
  const u = usage.data;
  const total = Object.values(u?.incidents_by_source ?? {}).reduce((a, b) => a + b, 0);
  const free = total - (u?.incidents_by_source.ai ?? 0) - (u?.incidents_by_source.none ?? 0);
  const totalCost = (u?.by_purpose ?? []).reduce((a, p) => a + p.cost_usd, 0);
  return (
    <>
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

    </>
  );
}
