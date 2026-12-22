import { activeZone, fmtDay } from "../../time";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button, Select } from "@fluentui/react-components";
import { api } from "../../api/client";
import { ErrorBar } from "../common";

interface M { days: number; cost: { date: string; tokens: number; cost_usd: number; by_purpose: Record<string, number> }[];
  top_tasks: { bot: string; task: string; count: number }[] }
const BAR = "#257de0";

/** AI cost per day (one series, one axis) and the tasks that fail most. */
export default function CostDaily() {
  const [days, setDays] = useState(14);
  const [table, setTable] = useState(false);
  const [hover, setHover] = useState<number | null>(null);
  const q = useQuery({ queryKey: ["pulse-metrics", days], queryFn: () => api.get<M>(`/pulse/metrics?days=${days}`) });
  const pts = fill(q.data?.cost ?? [], days);
  const W = 900, H = 200, L = 52, B = 22, T = 8;
  const max = Math.max(0.0001, ...pts.map((p) => p.cost_usd));
  const slot = (W - L) / pts.length, bw = Math.min(24, slot * 0.6);
  const y = (v: number) => T + (H - T - B) * (1 - v / max);
  const lbl = (d: string) => fmtDay(d);
  const every = Math.ceil(pts.length / 10);
  const total = pts.reduce((a, p) => a + p.cost_usd, 0);
  return (
    <>
      <ErrorBar error={q.error} />
      <div className="card">
        <div className="card-head"><h2>AI cost per day</h2>
          <div className="row"><span className="muted">${total.toFixed(4)} in {days} days</span>
            <Select value={String(days)} onChange={(_, d) => setDays(Number(d.value))}>{[7, 14, 30, 90].map((d) => <option key={d} value={d}>{d} days</option>)}</Select>
            <Button size="small" onClick={() => setTable(!table)}>{table ? "Show chart" : "Show as table"}</Button></div></div>
        {table ? (
          <table className="t"><thead><tr><th>Day</th><th className="n">Tokens</th><th className="n">Cost (USD)</th></tr></thead>
            <tbody>{pts.map((p) => <tr key={p.date}><td>{lbl(p.date)}</td><td className="n">{p.tokens.toLocaleString()}</td><td className="n">{p.cost_usd.toFixed(4)}</td></tr>)}</tbody></table>
        ) : (
          <div style={{ position: "relative" }}>
            <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label="AI cost per day" onMouseLeave={() => setHover(null)}>
              {[0, 0.5, 1].map((f) => <g key={f}><line x1={L} x2={W} y1={y(max * f)} y2={y(max * f)} stroke="#ececec" />
                <text x={L - 6} y={y(max * f) + 4} textAnchor="end" fontSize="11" fill="#666">${(max * f).toFixed(max < 0.1 ? 4 : 2)}</text></g>)}
              {pts.map((p, i) => {
                const x = L + i * slot + (slot - bw) / 2, h = Math.max(0, y(0) - y(p.cost_usd));
                return <g key={p.date}>
                  <rect x={L + i * slot} y={T} width={slot} height={H - T - B} fill={hover === i ? "var(--colorNeutralBackground3, #f5f5f5)" : "transparent"} onMouseEnter={() => setHover(i)} />
                  {h > 0 && <path d={`M${x},${y(0)} V${y(0) - h + Math.min(4, h)} Q${x},${y(0) - h} ${x + Math.min(4, h)},${y(0) - h} H${x + bw - Math.min(4, h)} Q${x + bw},${y(0) - h} ${x + bw},${y(0) - h + Math.min(4, h)} V${y(0)} Z`} fill={BAR} pointerEvents="none" />}
                  {i % every === 0 && <text x={x + bw / 2} y={H - 6} textAnchor="middle" fontSize="11" fill="#666">{lbl(p.date)}</text>}
                </g>;
              })}
              <line x1={L} x2={W} y1={y(0)} y2={y(0)} stroke="#c8c8c8" />
            </svg>
            {hover !== null && <div className="tip" style={{ left: `${((L + hover * slot + slot / 2) / W) * 100}%` }}>
              <strong>{lbl(pts[hover].date)} · ${pts[hover].cost_usd.toFixed(4)}</strong><div>{pts[hover].tokens.toLocaleString()} tokens</div>
              {Object.entries(pts[hover].by_purpose).map(([k, v]) => <div key={k}>{k}: ${v.toFixed(4)}</div>)}</div>}
          </div>)}
      </div>
      <div className="card"><div className="card-head"><h2>Tasks that fail most ({days} days)</h2></div>
        <table className="t"><thead><tr><th>Bot</th><th>Task</th><th className="n">Failures</th></tr></thead>
          <tbody>{(q.data?.top_tasks ?? []).map((t) => <tr key={t.bot + t.task}><td>{t.bot}</td><td>{t.task || "–"}</td><td className="n">{t.count}</td></tr>)}</tbody></table></div>
    </>
  );
}

function fill(rows: M["cost"], days: number): M["cost"] {
  const by = new Map(rows.map((r) => [r.date, r]));
  const out: M["cost"] = [];
  for (let i = days - 1; i >= 0; i--) {
    const d = new Intl.DateTimeFormat("en-CA", { timeZone: activeZone() }).format(new Date(Date.now() - i * 86400000)); // YYYY-MM-DD in the chosen zone
    out.push(by.get(d) ?? { date: d, tokens: 0, cost_usd: 0, by_purpose: {} });
  }
  return out;
}
