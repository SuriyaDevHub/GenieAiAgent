import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Badge, Button } from "@fluentui/react-components";
import {
  ArrowDownloadRegular, BotRegular, CheckmarkCircleRegular, ClockRegular, PeopleTeamRegular, SearchRegular, SparkleRegular, TargetArrowRegular,
  TaskListLtrRegular,
} from "@fluentui/react-icons";
import { api, L2Suggestion } from "../../api/client";
import { useCan } from "../../api/auth";
import { CATEGORY } from "../catalog";
import { ErrorBar, Masked } from "../common";

interface Kpi { key: string; label: string; value: number | null; unit: string; trend: number | null; trend_unit?: string; good: "up" | "down"; to: string; hint: string }
interface Node { key: string; label: string; sub: string; status: string }
interface CC {
  kpis: Kpi[];
  trend: ({ day: string; total: number; resolved: number; rate: number | null } & Record<string, number | string | null>)[];
  categories: { category: string; count: number }[];
  active: { id: number; bot: string; task: string; category: string; state: string; title: string; created_at: string; known_issue_id: number | null }[];
  actions: { prio: number; tone: string; text: string; to: string; button: string }[];
  opportunities: { kind: string; ref: string; title: string; count: number; idea: string; to: string }[];
  learnings: { at: string; text: string; by: string }[];
  sla: { total: number; open: number; at_risk: number; breached: number; pickup_met_pct: number | null; update_met_pct: number | null; awaiting_pickup: number };
  ai: { calls: number; avg_latency_ms: number; tokens: number; failed: number; cost_usd: number };
  pipeline: Node[]; outputs: Node[]; service: string; dependencies: string; period: string;
  stages: { key: string; label: string; detail: string; rate: number | null; status: string }[];
}

const KPI_ICON: Record<string, JSX.Element> = {
  intake: <ArrowDownloadRegular />, auto: <CheckmarkCircleRegular />, triage: <SearchRegular />, l2: <PeopleTeamRegular />,
  mttr: <ClockRegular />, rate: <TargetArrowRegular />,
};
const PREV: Record<string, string> = { "24h": "previous 24 h", "7d": "previous 7 days", "30d": "previous 30 days" };
const STATUS_LABEL: Record<string, string> = { ok: "Healthy", warn: "Degraded", down: "Down", off: "Switched off", unknown: "Not checked", planned: "Planned" };
const day = (d: string) => new Date(d + "T00:00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric" });
const ago = (t: string) => {
  const m = Math.round((Date.now() - new Date(t).getTime()) / 60000);
  return m < 60 ? `${m}m ago` : m < 1440 ? `${Math.round(m / 60)}h ago` : `${Math.round(m / 1440)}d ago`;
};

const PERIODS: [Period, string][] = [["24h", "Last 24 hours"], ["7d", "Last 7 days"], ["30d", "Last 30 days"]];
type Period = "24h" | "7d" | "30d";
const keepPeriod = (): Period => { try { const v = localStorage.getItem("cc-period"); return v === "24h" || v === "30d" ? v : "7d"; } catch { return "7d"; } };

/** Command Centre: the state of L1 support at a glance – real data only. The AI is asked only from "Ask Genie". */
export default function CommandCentre() {
  const isL2 = useCan("admin");
  const [period, setPeriod] = useState<Period>(keepPeriod);
  const q = useQuery({ queryKey: ["command-centre", period], queryFn: () => api.get<CC>(`/pulse/command-centre?period=${period}`), refetchInterval: 30000 });
  const d = q.data;
  const label = PERIODS.find((p) => p[0] === period)![1].toLowerCase();
  return (
    <div className="cc">
      <div className="cc-head">
        {d && <><span className={`cc-status ${d.service}`}><i className={`sdot ${d.service}`} />Service: {STATUS_LABEL[d.service] ?? d.service}</span>
          <span className={`cc-status ${d.dependencies}`}><i className={`sdot ${d.dependencies}`} />Connections: {STATUS_LABEL[d.dependencies] ?? d.dependencies}</span></>}
        <span className="grow" />
        <div className="seg" role="radiogroup" aria-label="Period">
          {PERIODS.map(([p, l]) => <button key={p} role="radio" aria-checked={period === p} className={period === p ? "on" : ""}
            onClick={() => { setPeriod(p); try { localStorage.setItem("cc-period", p); } catch { /* ignore */ } }}>{l}</button>)}
        </div>
      </div>
      <ErrorBar error={q.error} />
      <div className="cc-kpis">{(d?.kpis ?? []).map((k) => <KpiTile key={k.key} k={k} period={period} />)}</div>

      <div className="cc-main">
        <div className="cc-left">
          <div className="card">
            <div className="card-head"><h2>Genie workflow pipeline</h2><span className="live">LIVE</span></div>
            {d && <Pipeline d={d} />}
          </div>
          <div className="cc-grid g-3 cc-row">
            <div className="card">
              <div className="card-head"><h2>Incident trend ({d?.trend.length ?? 7} days)</h2>{d && <RateChip rows={d.trend} />}</div>
              {d && <TrendChart rows={d.trend} />}
            </div>
            <div className="card">
              <div className="card-head"><h2>Failure categories</h2><span className="muted small">{label}</span></div>
              {d && <Donut rows={d.categories} />}
            </div>
            <div className="card">
              <div className="card-head"><h2>Automation opportunities</h2><span className="muted small">30 days</span></div>
              {d && (d.opportunities.length === 0 ? <p className="muted">No repeating problems yet.</p> : <>
                <ul className="opp">{d.opportunities.slice(0, 3).map((o) => (
                  <li key={o.ref} title={`${o.title} – ${o.idea}`}>
                    {isL2 ? <Link to={o.to}><b>{o.title}</b></Link> : <b>{o.title}</b>}
                    <span className="muted small">{o.count}× · {o.ref} · {o.idea}</span>
                  </li>))}</ul>
                {isL2 && <div className="opp-more">
                  {d.opportunities.length > 3 && <span className="muted small">+{d.opportunities.length - 3} more · </span>}
                  <Link to="/incidents/known">Known issues →</Link><Link to="/findings">Findings →</Link></div>}
              </>)}
            </div>
          </div>
          <div className="cc-grid g-4">
            <div className="card">
              <div className="card-head"><h2>Genie Pulse stages</h2><span className="muted small">{label}</span></div>
              {d && <ul className="stages">{d.stages.map((x) => (
                <li key={x.key} title={x.detail}><i className={`sdot ${x.status}`} /><span><b>{x.label}</b><span className="muted small">{x.detail}</span></span>
                  <b className="pct">{x.rate == null ? "–" : `${x.rate}%`}</b></li>))}</ul>}
              {d && <p className="muted small" style={{ margin: "6px 0 0" }}>AI today: {d.ai.calls} call(s) · ${d.ai.cost_usd.toFixed(3)}</p>}
            </div>
            <div className="card">
              <div className="card-head"><h2>Service &amp; dependency health</h2><Link to="/health" className="muted">Details →</Link></div>
              {d && <div className="hgrid">{[...d.pipeline.slice(2), ...d.outputs].map((n) => (
                <div key={n.key} title={`${n.label}: ${STATUS_LABEL[n.status] ?? n.status}`}><i className={`sdot ${n.status}`} /><span><b>{n.label}</b><span className="muted small">{STATUS_LABEL[n.status] ?? n.status}</span></span></div>))}</div>}
            </div>
            <div className="card">
              <div className="card-head"><h2>Ticket &amp; SLA summary</h2>{isL2 && <Link to="/tickets/sla" className="muted">View all →</Link>}</div>
              {d && <div className="stat-grid">
                <div><b>{d.sla.open}</b><span>open tickets</span></div>
                <div><b className={d.sla.at_risk ? "warn-t" : ""}>{d.sla.at_risk}</b><span>SLA at risk</span></div>
                <div><b className={d.sla.breached ? "bad" : ""}>{d.sla.breached}</b><span>SLA breached</span></div>
                <div><b>{d.sla.pickup_met_pct == null ? "–" : `${d.sla.pickup_met_pct}%`}</b><span>picked up in 2 h</span></div>
              </div>}
            </div>
            <div className="card">
              <div className="card-head"><h2>Recent learnings</h2>{isL2 && <Link to="/kb/review" className="muted">View all →</Link>}</div>
              {d && (d.learnings.length === 0 ? <p className="muted">Nothing learned yet – approved answers, rules and KB fixes appear here.</p> : (
                <ul className="learn">{d.learnings.map((l, x) => <li key={x}>{l.text}<div className="muted small">{ago(l.at)} · {l.by}</div></li>)}</ul>))}
            </div>
          </div>
        </div>
        <Assistant d={d} isL2={isL2} />
      </div>

    </div>
  );
}

/** Genie Assistant: rule-based recommendations (free) + "Ask Genie" about one incident (AI, only on click, cost shown first). */
function Assistant({ d, isL2 }: { d?: CC; isL2: boolean }) {
  const [tab, setTab] = useState<"recommend" | "analyze">("recommend");
  return (
    <div className="card cc-assist">
      <div className="card-head"><h2><SparkleRegular /> Genie Assistant</h2></div>
      <div className="seg small" role="tablist">
        <button role="tab" aria-selected={tab === "recommend"} className={tab === "recommend" ? "on" : ""} onClick={() => setTab("recommend")}>Recommend</button>
        {isL2 && <button role="tab" aria-selected={tab === "analyze"} className={tab === "analyze" ? "on" : ""} onClick={() => setTab("analyze")}>Ask Genie</button>}
      </div>
      <div className="assist-body">{tab === "recommend" ? <>
        <p className="muted small">From the rules – no AI cost.</p>
        {d && (d.actions.length === 0 ? <p className="muted">Nothing needs a decision right now.</p> : (
          <ul className="act-list">{d.actions.slice(0, 4).map((a, x) => (
            <li key={x}><i className={a.tone} /><span>{a.text}</span>
              {isL2 ? <Link to={a.to} className="act-go" aria-label={a.button}>{a.button} →</Link> : <span />}
            </li>))}</ul>))}
        {d && d.actions.length > 4 && <p className="muted small" style={{ margin: "6px 0 0" }}>+{d.actions.length - 4} more in My Work</p>}
      </> : <AskGenie active={d?.active ?? []} />}</div>
      {tab === "recommend" && <div className="assist-foot">
        {isL2 && <Link to="/work" className="exec-btn"><TaskListLtrRegular /> Open My Work to approve</Link>}
        <p className="muted small" style={{ margin: 0 }}>Nothing runs by itself – every action is approved by L2 on its page.</p>
      </div>}
    </div>
  );
}

interface Est { incident_id: number; saved: boolean; tokens: number; cost_usd: number; ai_enabled: boolean }
function AskGenie({ active }: { active: CC["active"] }) {
  const [text, setText] = useState("");
  const [id, setId] = useState<number | null>(null);
  const est = useQuery({ enabled: id != null, queryKey: ["ask-est", id], queryFn: () => api.get<Est>(`/incidents/${id}/l2-suggestion/estimate`), retry: false });
  const ask = useMutation({ mutationFn: (force: boolean) => api.post<L2Suggestion>(`/incidents/${id}/l2-suggestion${force ? "?force=true" : ""}`) });
  const pick = (v: number | null) => { setId(v); ask.reset(); };
  const s = ask.data;
  return (
    <div className="ask">
      <form className="row" onSubmit={(e) => { e.preventDefault(); const n = Number(text.replace(/\D/g, "")); if (n) pick(n); }}>
        <input className="ask-in" placeholder="Incident #, e.g. 123" value={text} onChange={(e) => setText(e.target.value)} aria-label="Incident number" />
        <Button type="submit" size="small">Choose</Button>
      </form>
      {!id && active.length > 0 && <div className="ask-pick"><span className="muted small">Or pick an open incident:</span>
        {active.slice(0, 5).map((i) => <button key={i.id} onClick={() => { setText(String(i.id)); pick(i.id); }}>#{i.id} · {i.title.slice(0, 48) || i.bot}</button>)}</div>}
      {id != null && <div className="ask-q">Why did <Link to={`/incidents/${id}`}>#{id}</Link> fail, and what should L2 do?</div>}
      <ErrorBar error={est.error ?? ask.error} />
      {id != null && est.data && !s && (
        est.data.ai_enabled ? (
          <Button appearance="primary" disabled={ask.isPending} onClick={() => ask.mutate(false)}>
            {ask.isPending ? "Asking…" : est.data.saved ? "Show saved answer (no cost)" : `Ask Genie · ~${est.data.tokens.toLocaleString()} tokens · $${est.data.cost_usd.toFixed(4)}`}
          </Button>) : <p className="muted">The AI is switched off on this instance.</p>)}
      {s && (
        <div className="ask-a">
          <Badge appearance="tint" color="warning">AI suggestion – not verified</Badge>
          <p><b>Likely cause:</b> <Masked text={s.likely_root_cause} /></p>
          {s.workaround && <p><b>Workaround now:</b> <Masked text={s.workaround} /></p>}
          {s.permanent_fix && <p><b>Permanent fix:</b> <Masked text={s.permanent_fix} /></p>}
          {s.checks.length > 0 && <><b>Checks</b><ul>{s.checks.map((c, x) => <li key={x}><Masked text={c} /></li>)}</ul></>}
          <p className="muted small">Confidence {Math.round(s.confidence * 100)}% · {s.tokens ? `${s.tokens} tokens · $${s.cost_usd.toFixed(4)}` : "saved answer"}</p>
          <div className="row"><Link to={`/incidents/${id}`}><Button appearance="primary" size="small">Open #{id} to decide</Button></Link>
            <Button size="small" appearance="subtle" onClick={() => ask.mutate(true)} disabled={ask.isPending}>Ask again</Button></div>
        </div>)}
      <p className="muted small" style={{ marginBottom: 0 }}>The AI sees the masked incident only and never acts – L2 decides on the incident page.</p>
    </div>
  );
}

function RateChip({ rows }: { rows: CC["trend"] }) {
  const tot = rows.reduce((a, r) => a + r.total, 0);
  const done = rows.reduce((a, r) => a + (r.rate == null ? 0 : Math.round((r.rate / 100) * r.total)), 0);
  if (!tot) return null;
  return <span className="rate-chip" title="Share of these days' incidents that are resolved or closed now">Resolution rate {Math.round((done / tot) * 100)}%</span>;
}

function KpiTile({ k, period }: { k: Kpi; period: string }) {
  const t = k.trend;
  const better = t == null || t === 0 ? null : (t > 0) === (k.good === "up");
  return (
    <Link to={k.to} className={`cc-kpi k-${k.key}`} title={k.hint}>
      <span className="ic" aria-hidden>{KPI_ICON[k.key] ?? <BotRegular />}</span>
      <span className="body">
        <span className="v">{k.value == null ? "–" : k.value}{k.value != null && k.unit && <small>{k.unit}</small>}</span>
        <span className="l">{k.label}</span>
      </span>
      <span className={`t ${better == null ? "flat" : better ? "good" : "bad"}`} title={`vs the ${PREV[period]}`}>
        {t == null ? (k.key === "triage" || k.key === "l2" ? "now" : "") : t === 0 ? "=" : `${t > 0 ? "▲" : "▼"} ${Math.abs(t)}${k.trend_unit === "pt" ? " pts" : "%"}`}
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

/** Received vs resolved per day: two series, one axis. The resolution rate is the chip above (not a second axis). */
const TREND = [{ key: "total", label: "Received", v: "--c1" }, { key: "resolved", label: "Resolved", v: "--c3" }] as const;
function TrendChart({ rows }: { rows: CC["trend"] }) {
  const [table, setTable] = useState(false);
  const [hover, setHover] = useState<number | null>(null);
  // Drawn at the box's real size (no scaling), so the chart fills its card whatever the row height is.
  const box = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 380, h: 190 });
  useEffect(() => {
    const el = box.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([e]) => {
      const w = Math.round(e.contentRect.width), h = Math.round(e.contentRect.height);
      if (w > 0 && h > 0) setSize((o) => (o.w === w && o.h === h ? o : { w, h }));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [table]);
  const W = size.w, H = size.h, L = 26, B = 20, T = 12;
  const max = Math.max(1, ...rows.map((r) => Math.max(r.total, r.resolved)));
  const step = Math.ceil(max / 4);
  const top = step * 4;
  const bw = (W - L) / rows.length;
  const y = (v: number) => T + (H - T - B) * (1 - v / top);
  const every = rows.length > 10 ? 5 : 1;
  if (rows.every((r) => r.total === 0 && r.resolved === 0)) return <p className="muted">No failures in this period.</p>;
  return (
    <>
      <div className="chart-legend">{TREND.map((s) => <span key={s.key}><i style={{ background: `var(${s.v})` }} />{s.label}</span>)}
        <Button size="small" appearance="transparent" onClick={() => setTable(!table)} style={{ marginLeft: "auto" }}>{table ? "Chart" : "Table"}</Button></div>
      {table ? (
        <table className="t"><thead><tr><th>Day</th><th className="n">Received</th><th className="n">Resolved</th><th className="n">Rate</th></tr></thead>
          <tbody>{rows.map((r) => <tr key={r.day}><td>{day(r.day)}</td><td className="n">{r.total}</td><td className="n">{r.resolved}</td>
            <td className="n">{r.rate == null ? "–" : `${r.rate}%`}</td></tr>)}</tbody></table>
      ) : (
        <div className="cc-chart-box" ref={box}>
          <svg className="cc-chart" width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Failures received and resolved per day">
            {[0, 1, 2, 3, 4].map((i) => <g key={i}><line x1={L} x2={W} y1={y(step * i)} y2={y(step * i)} className="grid" />
              <text x={L - 6} y={y(step * i) + 4} textAnchor="end">{step * i}</text></g>)}
            {rows.map((r, x) => {
              const w = Math.max(2, (bw * 0.7 - 2) / 2), x0 = L + x * bw + bw * 0.15;
              return (
                <g key={r.day} onMouseEnter={() => setHover(x)} onMouseLeave={() => setHover(null)}>
                  <rect x={L + x * bw} y={T} width={bw} height={H - T - B} fill="transparent" />
                  {TREND.map((s, n) => {
                    const v = Number(r[s.key] ?? 0);
                    return v > 0 ? <rect key={s.key} className="bar" x={x0 + n * (w + 2)} y={y(v)} width={w} height={Math.max(0, y(0) - y(v))} rx={Math.min(3, w / 2)} style={{ fill: `var(${s.v})` }} /> : null;
                  })}
                  {x % every === 0 && <text x={L + x * bw + bw / 2} y={H - 6} textAnchor="middle">{day(r.day)}</text>}
                </g>);
            })}
          </svg>
          {hover != null && (
            <div className="chart-tip" style={{ left: `${Math.min(62, ((L + hover * bw) / W) * 100)}%` }}>
              <b>{day(rows[hover].day)}</b>
              <div>Received: {rows[hover].total}</div><div>Resolved: {rows[hover].resolved}</div>
              <div>Rate: {rows[hover].rate == null ? "–" : `${rows[hover].rate}%`}</div>
            </div>)}
        </div>
      )}
    </>
  );
}

/** Failure categories as a donut with the legend (and %) beside it – fixed colour per category. */
const CAT_ORDER = ["EXTERNAL_DEPENDENCY", "ENVIRONMENT", "ACCESS", "DATA", "BOT_DEFECT", "UNKNOWN"];
function Donut({ rows }: { rows: CC["categories"] }) {
  const [hover, setHover] = useState<string | null>(null);
  const total = rows.reduce((a, b) => a + b.count, 0);
  if (!total) return <p className="muted">No failures in this period.</p>;
  const sorted = CAT_ORDER.map((c) => rows.find((r) => r.category === c)).filter((r): r is CC["categories"][number] => !!r && r.count > 0);
  const R = 52, r0 = 34, C = 64;
  let a0 = -Math.PI / 2;
  const arc = (a1: number, a2: number) => {
    const p = (a: number, rad: number) => `${C + rad * Math.cos(a)} ${C + rad * Math.sin(a)}`;
    const big = a2 - a1 > Math.PI ? 1 : 0;
    return `M ${p(a1, R)} A ${R} ${R} 0 ${big} 1 ${p(a2, R)} L ${p(a2, r0)} A ${r0} ${r0} 0 ${big} 0 ${p(a1, r0)} Z`;
  };
  const shown = hover ? sorted.find((x) => x.category === hover) : null;
  return (
    <div className="donut">
      <svg viewBox="0 0 128 128" role="img" aria-label={`Failure categories, ${total} in total`}>
        {sorted.length === 1 ? <circle cx={C} cy={C} r={(R + r0) / 2} fill="none" strokeWidth={R - r0} style={{ stroke: `var(--c${CAT_ORDER.indexOf(sorted[0].category) + 1})` }} />
          : sorted.map((x) => {
            const a1 = a0, a2 = a0 + (x.count / total) * Math.PI * 2 - 0.02;
            a0 += (x.count / total) * Math.PI * 2;
            return <path key={x.category} d={arc(a1, a2)} style={{ fill: `var(--c${CAT_ORDER.indexOf(x.category) + 1})` }}
              onMouseEnter={() => setHover(x.category)} onMouseLeave={() => setHover(null)} />;
          })}
        <text x={C} y={C - 2} textAnchor="middle" className="donut-n">{shown ? shown.count : total}</text>
        <text x={C} y={C + 13} textAnchor="middle" className="donut-l">{shown ? `${Math.round((shown.count / total) * 100)}%` : "incidents"}</text>
      </svg>
      <ul className="donut-legend">{sorted.map((x) => (
        <li key={x.category} onMouseEnter={() => setHover(x.category)} onMouseLeave={() => setHover(null)}>
          <i style={{ background: `var(--c${CAT_ORDER.indexOf(x.category) + 1})` }} />
          <span>{CATEGORY[x.category as keyof typeof CATEGORY]?.label ?? x.category}</span>
          <b>{Math.round((x.count / total) * 100)}%</b></li>))}</ul>
    </div>
  );
}
