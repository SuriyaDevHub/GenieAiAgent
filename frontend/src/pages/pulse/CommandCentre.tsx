import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Badge, Button } from "@fluentui/react-components";
import {
  ArrowDownloadRegular, BotRegular, CheckmarkCircleRegular, ClockRegular, PeopleTeamRegular, SearchRegular, TargetArrowRegular,
} from "@fluentui/react-icons";
import { api } from "../../api/client";
import { useCan } from "../../api/auth";
import { CATEGORY, STATE } from "../catalog";
import { ErrorBar } from "../common";

interface Kpi { key: string; label: string; value: number | null; unit: string; trend: number | null; trend_unit?: string; good: "up" | "down"; to: string; hint: string }
interface Node { key: string; label: string; sub: string; status: string }
interface CC {
  kpis: Kpi[];
  trend: ({ day: string; total: number; resolved: number } & Record<string, number | string>)[];
  categories: { category: string; count: number }[];
  active: { id: number; bot: string; task: string; category: string; state: string; title: string; created_at: string; known_issue_id: number | null }[];
  actions: { prio: number; tone: string; text: string; to: string; button: string }[];
  opportunities: { kind: string; ref: string; title: string; count: number; idea: string; to: string }[];
  learnings: { at: string; text: string; by: string }[];
  sla: { total: number; open: number; at_risk: number; breached: number; pickup_met_pct: number | null; update_met_pct: number | null; awaiting_pickup: number };
  ai: { calls: number; avg_latency_ms: number; tokens: number; failed: number; cost_usd: number };
  pipeline: Node[]; outputs: Node[]; service: string; dependencies: string;
}

/** Who answered each failure – fixed order, validated categorical palette (slots 1–6). */
const SERIES: { key: string; label: string; color: string }[] = [
  { key: "outage", label: "Outage", color: "#257de0" },
  { key: "known", label: "Known issue", color: "#f47230" },
  { key: "rule", label: "Rule / approved answer", color: "#00b894" },
  { key: "kb", label: "Knowledge base", color: "#f2a600" },
  { key: "ai", label: "AI", color: "#ee7fac" },
  { key: "none", label: "No answer", color: "#6a4ce2" },
];
const KPI_ICON: Record<string, [JSX.Element, string]> = {
  intake: [<ArrowDownloadRegular key="i" />, "#e8f1fc"], auto: [<CheckmarkCircleRegular key="a" />, "#dff6dd"],
  triage: [<SearchRegular key="t" />, "#fff4ce"], l2: [<PeopleTeamRegular key="l" />, "#fde7e9"],
  mttr: [<ClockRegular key="m" />, "#efe8f8"], rate: [<TargetArrowRegular key="r" />, "#e0f5f1"],
};
const STATUS_LABEL: Record<string, string> = { ok: "Healthy", warn: "Degraded", down: "Down", off: "Switched off", unknown: "Not checked", planned: "Planned" };
const day = (d: string) => new Date(d + "T00:00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric" });
const ago = (t: string) => {
  const m = Math.round((Date.now() - new Date(t).getTime()) / 60000);
  return m < 60 ? `${m}m ago` : m < 1440 ? `${Math.round(m / 60)}h ago` : `${Math.round(m / 1440)}d ago`;
};

/** Command Centre: the state of L1 support at a glance – real data only, no AI calls. */
export default function CommandCentre() {
  const isL2 = useCan("admin");
  const q = useQuery({ queryKey: ["command-centre"], queryFn: () => api.get<CC>("/pulse/command-centre"), refetchInterval: 30000 });
  const d = q.data;
  return (
    <>
      <div className="cc-head">
        {d && <><Badge appearance="tint" color={d.service === "ok" ? "success" : d.service === "down" ? "danger" : "warning"}>Service: {STATUS_LABEL[d.service] ?? d.service}</Badge>
          <Badge appearance="tint" color={d.dependencies === "ok" ? "success" : d.dependencies === "down" ? "danger" : "warning"}>Connections: {STATUS_LABEL[d.dependencies] ?? d.dependencies}</Badge></>}
        <span className="grow" />
        <span className="muted small">Last 7 days · refreshes every 30 s</span>
      </div>
      <ErrorBar error={q.error} />
      <div className="cc-kpis">
        {(d?.kpis ?? []).map((k) => <KpiTile key={k.key} k={k} />)}
      </div>

      <div className="card" style={{ marginBottom: 16 }}>
        <div className="card-head"><h2>Genie workflow pipeline</h2><span className="live">LIVE</span></div>
        {d && <Pipeline d={d} />}
      </div>

      <div className="cc-grid g-2-1">
        <div className="card">
          <div className="card-head"><h2>Active incidents</h2><Link to="/incidents?status=open" className="muted">All open →</Link></div>
          {d && (d.active.length === 0 ? <p className="muted">Nothing open – all clear.</p> : (
            <ul className="inc-mini">{d.active.map((i) => (
              <li key={i.id}>
                <Link to={`/incidents/${i.id}`} className="mono">INC-{i.id}</Link>
                <div style={{ minWidth: 0 }}>
                  <div className="tt">{i.title || "–"}</div>
                  <div className="muted small">{i.bot}{i.task ? ` · ${i.task}` : ""}{i.known_issue_id ? ` · KI-${i.known_issue_id}` : ""} · {ago(i.created_at)}</div>
                </div>
                <div style={{ display: "flex", gap: 4, flexWrap: "wrap", justifyContent: "flex-end" }}>
                  <Badge size="small" color={CATEGORY[i.category as keyof typeof CATEGORY]?.color ?? "subtle"}>{CATEGORY[i.category as keyof typeof CATEGORY]?.label ?? i.category}</Badge>
                  <Badge size="small" appearance="tint" color={STATE[i.state]?.color ?? "subtle"}>{STATE[i.state]?.label ?? i.state}</Badge>
                </div>
              </li>))}</ul>))}
        </div>
        <div className="card">
          <div className="card-head"><h2>Recommended actions</h2><span className="muted small">rule-based · no AI cost</span></div>
          {d && (d.actions.length === 0 ? <p className="muted">Nothing needs a decision right now.</p> : (
            <ul className="act-list">{d.actions.map((a, x) => (
              <li key={x}><i className={a.tone} /><span>{a.text}</span>
                {isL2 ? <Link to={a.to}><Button size="small" appearance={a.prio === 1 ? "primary" : "secondary"}>{a.button}</Button></Link> : <span />}
              </li>))}</ul>))}
          <p className="muted small" style={{ marginBottom: 0 }}>Each button opens the page where L2 decides – nothing is done automatically.</p>
        </div>
      </div>

      <div className="cc-grid g-2-1">
        <div className="card">
          <div className="card-head"><h2>Incident trend (7 days)</h2><span className="muted small">by who answered</span></div>
          {d && <TrendChart rows={d.trend} />}
        </div>
        <div className="card">
          <div className="card-head"><h2>Failure categories</h2><span className="muted small">7 days</span></div>
          {d && <Categories rows={d.categories} />}
        </div>
      </div>

      <div className="cc-grid g-3">
        <div className="card">
          <div className="card-head"><h2>Automation opportunities</h2><span className="muted small">30 days</span></div>
          {d && (d.opportunities.length === 0 ? <p className="muted">No repeating problems yet.</p> : (
            <ul className="learn">{d.opportunities.map((o) => (
              <li key={o.ref}>
                <div className="row" style={{ gap: 6 }}><Badge size="small" appearance="outline">{o.kind}</Badge>
                  {isL2 ? <Link to={o.to} className="mono">{o.ref}</Link> : <span className="mono">{o.ref}</span>}<b style={{ marginLeft: "auto" }}>{o.count}×</b></div>
                <div className="tt" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{o.title}</div>
                <div className="muted small">{o.idea}</div>
              </li>))}</ul>))}
        </div>
        <div className="card">
          <div className="card-head"><h2>AI usage (24 h)</h2>{isL2 && <Link to="/admin/usage" className="muted">Cost →</Link>}</div>
          {d && <div className="stat-grid">
            <div><b>{d.ai.calls}</b><span>AI calls</span></div>
            <div><b>{d.ai.avg_latency_ms ? `${(d.ai.avg_latency_ms / 1000).toFixed(1)} s` : "–"}</b><span>average response time</span></div>
            <div><b>{d.ai.tokens.toLocaleString()}</b><span>tokens</span></div>
            <div><b>${d.ai.cost_usd.toFixed(3)}</b><span>cost{d.ai.failed ? ` · ${d.ai.failed} failed call(s)` : ""}</span></div>
          </div>}
          <p className="muted small" style={{ marginBottom: 0 }}>Rules, known issues and approved answers cost nothing – the AI is only asked when they don't match.</p>
        </div>
        <div className="card">
          <div className="card-head"><h2>Ticket &amp; SLA summary</h2>{isL2 && <Link to="/tickets/sla" className="muted">SLA board →</Link>}</div>
          {d && <div className="stat-grid">
            <div><b>{d.sla.open}</b><span>open tickets ({d.sla.total} in 30 days)</span></div>
            <div><b className={d.sla.breached ? "bad" : ""}>{d.sla.breached}</b><span>SLA breached · {d.sla.at_risk} at risk</span></div>
            <div><b>{d.sla.pickup_met_pct == null ? "–" : `${d.sla.pickup_met_pct}%`}</b><span>picked up within 2 h</span></div>
            <div><b>{d.sla.update_met_pct == null ? "–" : `${d.sla.update_met_pct}%`}</b><span>updated within 1 business day</span></div>
          </div>}
        </div>
      </div>

      <div className="cc-grid g-1-1">
        <div className="card">
          <div className="card-head"><h2>Service &amp; dependency health</h2><Link to="/health/dependencies" className="muted">Details →</Link></div>
          {d && <div className="hgrid">{[...d.pipeline.slice(2), ...d.outputs].map((n) => (
            <div key={n.key} title={`${n.label}: ${STATUS_LABEL[n.status] ?? n.status}`}><i className={`sdot ${n.status}`} /><span><b>{n.label}</b> · {STATUS_LABEL[n.status] ?? n.status}</span></div>))}</div>}
        </div>
        <div className="card">
          <div className="card-head"><h2>Recent learnings</h2>{isL2 && <Link to="/admin/audit" className="muted">Audit log →</Link>}</div>
          {d && (d.learnings.length === 0 ? <p className="muted">Nothing learned yet – approved answers, rules and KB fixes appear here.</p> : (
            <ul className="learn">{d.learnings.map((l, x) => <li key={x}>{l.text}<div className="muted small">{ago(l.at)} · {l.by}</div></li>)}</ul>))}
        </div>
      </div>
    </>
  );
}

function KpiTile({ k }: { k: Kpi }) {
  const [icon, bg] = KPI_ICON[k.key] ?? [<BotRegular key="b" />, "#f1f2f6"];
  const t = k.trend;
  const better = t == null || t === 0 ? null : (t > 0) === (k.good === "up");
  return (
    <Link to={k.to} className="cc-kpi" title={k.hint}>
      <span className="l"><span className="ic" style={{ background: bg }}>{icon}</span>{k.label}</span>
      <span className="v">{k.value == null ? "–" : k.value}{k.value != null && k.unit && <small>{k.unit}</small>}</span>
      <span className={`t ${better == null ? "flat" : better ? "good" : "bad"}`}>
        {t == null ? "now" : t === 0 ? "no change vs last week" : `${t > 0 ? "▲" : "▼"} ${Math.abs(t)}${k.trend_unit === "pt" ? " pts" : "%"} vs last week`}
      </span>
    </Link>
  );
}

function Pipeline({ d }: { d: CC }) {
  const node = (n: Node) => (
    <div key={n.key} className={`pipe-node ${n.status === "planned" ? "planned" : ""}`} title={`${n.label}: ${STATUS_LABEL[n.status] ?? n.status}`}>
      <b><i className={`sdot ${n.status}`} />{n.label}</b><span>{n.sub}</span>
    </div>);
  return (
    <>
      <div className="pipe">
        {d.pipeline.flatMap((n, x) => [node(n), <span key={`a${x}`} className="pipe-arrow" aria-hidden>→</span>])}
        <div className="pipe-outs">{d.outputs.map(node)}</div>
      </div>
      <div className="pipe-legend">
        {(["ok", "warn", "down", "off", "planned"] as const).map((s) => <span key={s}><i className={`sdot ${s}`} />{STATUS_LABEL[s]}</span>)}
      </div>
    </>
  );
}

function TrendChart({ rows }: { rows: CC["trend"] }) {
  const [table, setTable] = useState(false);
  const [hover, setHover] = useState<number | null>(null);
  const W = 720, H = 240, L = 28, B = 22, T = 18;
  const max = Math.max(1, ...rows.map((r) => r.total));
  const step = Math.ceil(max / 4);
  const top = step * 4;
  const bw = (W - L) / rows.length;
  const y = (v: number) => T + (H - T - B) * (1 - v / top);
  const val = (r: CC["trend"][number], k: string) => Number(r[k] ?? 0);
  if (rows.every((r) => r.total === 0)) return <p className="muted">No failures in the last 7 days.</p>;
  return (
    <>
      <div className="chart-legend">{SERIES.map((s) => <span key={s.key}><i style={{ background: s.color }} />{s.label}</span>)}
        <Button size="small" appearance="transparent" onClick={() => setTable(!table)} style={{ marginLeft: "auto" }}>{table ? "Show chart" : "Show as table"}</Button></div>
      {table ? (
        <table className="t"><thead><tr><th>Day</th>{SERIES.map((s) => <th key={s.key} className="n">{s.label}</th>)}<th className="n">Total</th><th className="n">Resolved</th></tr></thead>
          <tbody>{rows.map((r) => <tr key={r.day}><td>{day(r.day)}</td>{SERIES.map((s) => <td key={s.key} className="n">{val(r, s.key)}</td>)}
            <td className="n"><b>{r.total}</b></td><td className="n">{r.resolved}</td></tr>)}</tbody></table>
      ) : (
        <div style={{ position: "relative" }}>
          <svg className="cc-chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Failures per day by who answered">
            {[0, 1, 2, 3, 4].map((i) => <g key={i}><line x1={L} x2={W} y1={y(step * i)} y2={y(step * i)} stroke="#eceef3" />
              <text x={L - 6} y={y(step * i) + 4} textAnchor="end">{step * i}</text></g>)}
            {rows.map((r, x) => {
              let acc = 0;
              const cx = L + x * bw + bw * 0.2, w = bw * 0.6;
              const segs = SERIES.map((s) => ({ s, v: val(r, s.key) })).filter((p) => p.v > 0);
              return (
                <g key={r.day} onMouseEnter={() => setHover(x)} onMouseLeave={() => setHover(null)}>
                  <rect x={L + x * bw} y={T} width={bw} height={H - T - B} fill="transparent" />
                  {segs.map(({ s, v }, i) => {
                    const y0 = y(acc), y1 = y(acc + v);
                    acc += v;
                    const last = i === segs.length - 1;
                    return <rect key={s.key} className="bar" x={cx} y={y1} width={w} height={Math.max(0, y0 - y1 - (last ? 0 : 2))} fill={s.color} rx={last ? 3 : 0} />;
                  })}
                  {r.total > 0 && <text x={cx + w / 2} y={y(r.total) - 4} textAnchor="middle" style={{ fill: "#1f1f24", fontWeight: 600 }}>{r.total}</text>}
                  <text x={cx + w / 2} y={H - 6} textAnchor="middle">{day(r.day)}</text>
                </g>);
            })}
          </svg>
          {hover != null && (
            <div className="chart-tip" style={{ position: "absolute", top: 4, left: `${Math.min(70, ((L + hover * bw) / W) * 100)}%`, background: "#fff",
              border: "1px solid #e3e3e8", borderRadius: 8, padding: "6px 10px", fontSize: 12, boxShadow: "0 4px 14px rgba(0,0,0,.08)", pointerEvents: "none" }}>
              <b>{day(rows[hover].day)}</b> · {rows[hover].total} failure(s) · {rows[hover].resolved} resolved
              {SERIES.filter((s) => val(rows[hover], s.key) > 0).map((s) => (
                <div key={s.key}><i style={{ display: "inline-block", width: 8, height: 8, borderRadius: 2, background: s.color, marginRight: 6 }} />{s.label}: {val(rows[hover], s.key)}</div>))}
            </div>)}
        </div>
      )}
    </>
  );
}

function Categories({ rows }: { rows: CC["categories"] }) {
  const total = rows.reduce((a, b) => a + b.count, 0);
  if (!total) return <p className="muted">No failures in the last 7 days.</p>;
  const max = Math.max(...rows.map((r) => r.count));
  return (
    <div className="cbars">{rows.map((r) => (
      <div key={r.category} className="cbar" title={`${r.count} of ${total} (${Math.round((r.count / total) * 100)}%)`}>
        <span>{CATEGORY[r.category as keyof typeof CATEGORY]?.label ?? r.category}</span>
        <span className="track"><span className="fill" style={{ width: `${(r.count / max) * 100}%` }} /></span>
        <span className="n">{r.count}</span>
      </div>))}
      <p className="muted small" style={{ margin: 0 }}>{total} failure(s) in total</p>
    </div>
  );
}
