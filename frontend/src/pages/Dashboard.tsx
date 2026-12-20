import { useState } from "react";
import { Link } from "react-router-dom";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Tab, TabList } from "@fluentui/react-components";
import { KpiStrip } from "./Incidents";
import { api, Category, KnownIssueList, StatusBucket } from "../api/client";
import { useCan } from "../api/auth";
import { CATEGORY } from "./catalog";
import { ErrorBar, Kpi } from "./common";

interface Measure { id: string; label: string; value: number | null; display: string; target: string; n: number;
                    status: "met" | "missed" | "no_data"; detail: string }
interface Day { date: string; known: number; outage: number; history: number; ai: number; none: number }
interface Dash {
  days: number; total: number; measures: Measure[]; daily: Day[];
  categories: { category: Category; count: number }[];
  tickets: { recommended: number; requested: number; raised: number; linked: number; manual: number; rejected: number; waiting: number; kept_out: number };
  fix: { success: number; failed: number };
  outages: { opened: number; affected_runs: number; open_now: number };
  recurring: { bot: string; signature: string; count: number; users: number; exception_type: string; title: string;
               category: Category; verified_answer: boolean; answer_source: string; last_incident_id: number; last_seen: string }[];
}

// Categorical slots 1–5 in fixed order (validated: adjacent CVD ΔE ≥ 11.8). Slots 2–5 are under 3:1 on white,
// so the chart always has a legend, hover values and a table view.
const GROUPS: { key: keyof Omit<Day, "date">; label: string; color: string }[] = [
  { key: "known", label: "Known answer (rule / verified)", color: "#257de0" },
  { key: "outage", label: "System / API outage", color: "#f47230" },
  { key: "history", label: "Similar past ticket", color: "#00b894" },
  { key: "ai", label: "AI suggestion", color: "#f2a600" },
  { key: "none", label: "Not identified", color: "#ee7fac" },
];
const STATUS = {
  met: { icon: "✓", label: "Target met", color: "#0aac23" },
  missed: { icon: "✕", label: "Below target", color: "#dc3c3d" },
  no_data: { icon: "–", label: "No data yet", color: "#8a8a8a" },
};

export default function Dashboard() {
  const [days, setDays] = useState("14");
  const [replays, setReplays] = useState(false);
  const q = useQuery({
    queryKey: ["dashboard", days, replays],
    queryFn: () => api.get<Dash>(`/dashboard?days=${days}&include_replays=${replays}`),
    placeholderData: keepPreviousData, refetchInterval: 60000,
  });
  const d = q.data;
  return (
    <>
      <KpiStrip />
      <ToDo />
      <div className="card">
        <div className="row">
          <h2 style={{ margin: 0 }}>POC dashboard</h2>
          <TabList size="small" selectedValue={days} onTabSelect={(_, v) => setDays(String(v.value))}>
            <Tab value="7">7 days</Tab><Tab value="14">14 days</Tab><Tab value="30">30 days</Tab>
          </TabList>
          <Checkbox checked={replays} onChange={(_, v) => setReplays(!!v.checked)} label="Include replays" />
          {d && <span className="muted">{d.total} failures</span>}
        </div>
        <p className="muted" style={{ marginBottom: 0 }}>The six success measures for the go / no-go on 29 Jan. Replayed historical logs are left out unless included.</p>
        <ErrorBar error={q.error} />
      </div>
      {d && (
        <>
          <div className="measures">{d.measures.map((m) => <MeasureTile key={m.id} m={m} />)}</div>

          <div className="card">
            <h3 style={{ marginTop: 0 }}>Failures per day, by how they were answered</h3>
            <StackedBars days={d.daily} />
          </div>

          <div className="grid2">
            <div className="card">
              <h3 style={{ marginTop: 0 }}>Whose problem was it?</h3>
              <p className="muted">Category after Prod Support review (where reviewed). Only bot defects and unknowns belong in the Genie L2 queue.</p>
              <CategoryBars data={d.categories} />
            </div>
            <div className="card">
              <h3 style={{ marginTop: 0 }}>Tickets and follow-up</h3>
              <div className="kpis">
                <Kpi label="Kept out of the bot queue" value={d.tickets.kept_out} />
                <Kpi label="Ticket recommended" value={d.tickets.recommended} />
                <Kpi label="Requested by users / unattended" value={d.tickets.requested} />
                <Kpi label="New Jira tickets" value={d.tickets.raised + d.tickets.manual} />
                <Kpi label="Added to an open ticket" value={d.tickets.linked} />
                <Kpi label="Waiting / Jira failed" value={d.tickets.waiting} />
                <Kpi label="Fix worked on rerun" value={d.fix.success + d.fix.failed ? `${d.fix.success} / ${d.fix.success + d.fix.failed}` : "–"} />
                <Kpi label="Outages detected" value={d.outages.opened} />
                <Kpi label="Runs hit by outages" value={d.outages.affected_runs} />
              </div>
              {d.outages.open_now > 0 && <p><Badge color="warning">{d.outages.open_now} outage open now</Badge> <Link to="/incidents/outages">Systems &amp; outages</Link></p>}
            </div>
          </div>

          <div className="card">
            <h3 style={{ marginTop: 0 }}>Repeat errors</h3>
            <p className="muted">The same error on the same bot more than once. Candidates for a verified answer now, and a permanent fix in the Genie code later.</p>
            <table className="t">
              <thead><tr><th>Bot</th><th>Error</th><th>Category</th><th style={{ textAlign: "right" }}>Failures</th><th style={{ textAlign: "right" }}>Users</th><th>Answered by</th><th>Last</th></tr></thead>
              <tbody>
                {d.recurring.map((r) => (
                  <tr key={r.bot + r.signature}>
                    <td>{r.bot}</td>
                    <td>{r.title}<div className="muted mono">{r.exception_type} · sig {r.signature.slice(0, 10)}</div></td>
                    <td><Badge color={CATEGORY[r.category].color}>{CATEGORY[r.category].label}</Badge></td>
                    <td style={{ textAlign: "right" }}>{r.count}</td>
                    <td style={{ textAlign: "right" }}>{r.users}</td>
                    <td>{r.verified_answer ? "Verified answer" : r.answer_source === "rule" ? "Rule" : r.answer_source === "dependency" ? "Outage detection"
                      : <><span className="muted">{r.answer_source === "none" ? "Nothing yet" : r.answer_source === "ai" ? "AI (unverified)" : "Past ticket"}</span> · <Link to={`/incidents/${r.last_incident_id}`}>approve an answer</Link></>}</td>
                    <td><Link to={`/incidents/${r.last_incident_id}`}>{new Date(r.last_seen).toLocaleDateString()}</Link></td>
                  </tr>
                ))}
                {d.recurring.length === 0 && <tr><td colSpan={7} className="muted">No error has happened twice in this period.</td></tr>}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  );
}

function MeasureTile({ m }: { m: Measure }) {
  const st = STATUS[m.status];
  return (
    <div className="measure">
      <div className="l">{m.label}</div>
      <div className="v">{m.display}</div>
      <div className="row" style={{ gap: 6 }}>
        <span className="status"><span aria-hidden style={{ color: st.color, fontWeight: 700 }}>{st.icon}</span> {st.label}</span>
        <span className="muted">target {m.target}</span>
      </div>
      <div className="muted" style={{ marginTop: 4 }}>{m.detail}</div>
    </div>
  );
}

function roundTop(x: number, y: number, w: number, h: number, r: number) {
  const rr = Math.min(r, h, w / 2);
  return `M${x},${y + h} V${y + rr} Q${x},${y} ${x + rr},${y} H${x + w - rr} Q${x + w},${y} ${x + w},${y + rr} V${y + h} Z`;
}

function StackedBars({ days }: { days: Day[] }) {
  const [table, setTable] = useState(false);
  const [hover, setHover] = useState<number | null>(null);
  const W = 900, H = 220, L = 32, B = 22, T = 8;
  const totals = days.map((d) => GROUPS.reduce((a, g) => a + d[g.key], 0));
  const max = Math.max(1, ...totals);
  const step = Math.max(1, Math.ceil(max / 4));
  const ticks = Array.from({ length: Math.floor(max / step) + 1 }, (_, i) => i * step);
  const top = Math.max(max, ticks[ticks.length - 1]);
  const slot = (W - L) / Math.max(1, days.length);
  const bw = Math.min(28, slot * 0.6);
  const y = (v: number) => T + (H - T - B) * (1 - v / top);
  const label = (iso: string) => new Date(iso + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" });
  const every = Math.ceil(days.length / 10);
  return (
    <>
      <div className="row" style={{ marginBottom: 6 }}>
        {GROUPS.map((g) => <span key={g.key} className="legend"><span className="sw" style={{ background: g.color }} />{g.label}</span>)}
        <span style={{ flex: 1 }} />
        <Button size="small" onClick={() => setTable(!table)}>{table ? "Show chart" : "Show as table"}</Button>
      </div>
      {table ? (
        <table className="t">
          <thead><tr><th>Day</th>{GROUPS.map((g) => <th key={g.key} style={{ textAlign: "right" }}>{g.label}</th>)}<th style={{ textAlign: "right" }}>Total</th></tr></thead>
          <tbody>{days.map((d, i) => <tr key={d.date}><td>{label(d.date)}</td>{GROUPS.map((g) => <td key={g.key} style={{ textAlign: "right" }}>{d[g.key]}</td>)}<td style={{ textAlign: "right" }}>{totals[i]}</td></tr>)}</tbody>
        </table>
      ) : (
        <div style={{ position: "relative" }}>
          <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label="Failures per day by answer source" onMouseLeave={() => setHover(null)}>
            {ticks.map((t) => (
              <g key={t}>
                <line x1={L} x2={W} y1={y(t)} y2={y(t)} stroke="#ececec" />
                <text x={L - 6} y={y(t) + 4} textAnchor="end" fontSize="11" fill="#666">{t}</text>
              </g>
            ))}
            {days.map((d, i) => {
              const x = L + i * slot + (slot - bw) / 2;
              let acc = 0;
              const segs = GROUPS.filter((g) => d[g.key] > 0).map((g) => {
                const y0 = y(acc), y1 = y(acc + d[g.key]);
                acc += d[g.key];
                return { g, y: y1, h: Math.max(0, y0 - y1 - 2) };  // 2px surface gap between segments
              });
              return (
                <g key={d.date}>
                  <rect x={L + i * slot} y={T} width={slot} height={H - T - B} fill={hover === i ? "var(--colorNeutralBackground3, #f5f5f5)" : "transparent"}
                        onMouseEnter={() => setHover(i)} />
                  {segs.map((sg, k) => k === segs.length - 1
                    ? <path key={sg.g.key} d={roundTop(x, sg.y, bw, sg.h, 4)} fill={sg.g.color} pointerEvents="none" />
                    : <rect key={sg.g.key} x={x} y={sg.y} width={bw} height={sg.h} fill={sg.g.color} pointerEvents="none" />)}
                  {i % every === 0 && <text x={x + bw / 2} y={H - 6} textAnchor="middle" fontSize="11" fill="#666">{label(d.date)}</text>}
                </g>
              );
            })}
            <line x1={L} x2={W} y1={y(0)} y2={y(0)} stroke="#c8c8c8" />
          </svg>
          {hover !== null && (
            <div className="tip" style={{ left: `${((L + hover * slot + slot / 2) / W) * 100}%` }}>
              <strong>{label(days[hover].date)} · {totals[hover]} failures</strong>
              {GROUPS.map((g) => days[hover][g.key] > 0 && (
                <div key={g.key}><span className="sw" style={{ background: g.color }} />{g.label}: {days[hover][g.key]}</div>))}
            </div>
          )}
        </div>
      )}
    </>
  );
}

function CategoryBars({ data }: { data: { category: Category; count: number }[] }) {
  const max = Math.max(1, ...data.map((d) => d.count));
  const total = data.reduce((a, d) => a + d.count, 0);
  if (!data.length) return <p className="muted">No failures in this period.</p>;
  return (
    <div className="hbars">
      {data.map((d) => (
        <div key={d.category} className="hbar" title={`${CATEGORY[d.category].label}: ${d.count} (${Math.round((100 * d.count) / total)}%)`}>
          <span className="name">{CATEGORY[d.category].label}</span>
          <span className="track"><span className="fill" style={{ width: `${(100 * d.count) / max}%` }} /></span>
          <span className="num">{d.count} <span className="muted">({Math.round((100 * d.count) / total)}%)</span></span>
        </div>
      ))}
    </div>
  );
}

/** L2's to-do: each card opens the filtered list. Only for the L2 / bot team (admin) and managers. */
function ToDo() {
  const canAct = useCan("admin");
  const queues = useQuery({ queryKey: ["review", "todo"], enabled: canAct, refetchInterval: 30000,
                            queryFn: () => api.get<{ queues: { kind: string; count: number }[] }>("/review/queue?kind=tickets&limit=1") });
  const inc = useQuery({ queryKey: ["incidents", "todo"], refetchInterval: 30000,
                         queryFn: () => api.get<{ counts: Record<StatusBucket, number> }>("/incidents?limit=1") });
  const ki = useQuery({ queryKey: ["known-issues", "proposed"], enabled: canAct, refetchInterval: 30000,
                        queryFn: () => api.get<KnownIssueList>("/known-issues?status=proposed") });
  const n = (k: string) => queues.data?.queues.find((x) => x.kind === k)?.count ?? 0;
  const c = inc.data?.counts;
  const cards = canAct ? [
    { v: n("ai") + n("unknown"), l: "Answers to check", d: "AI suggestions and unidentified errors – one click each", to: "/incidents/review?kind=ai", tone: "warm" },
    { v: n("fix_failed"), l: "Advice did not fix it", d: "The user's rerun failed – correct the answer or raise a ticket", to: "/incidents/review?kind=fix_failed", tone: "hot" },
    { v: n("tickets"), l: "Tickets to raise", d: "Users asked for L2 help", to: "/incidents/review?kind=tickets", tone: "hot" },
    { v: ki.data?.items.length ?? 0, l: "Known issues to confirm", d: "Same root cause seen several times – one ticket for all", to: "/incidents/known", tone: "warm" },
    { v: c?.waiting ?? 0, l: "Waiting for rerun", d: "Nothing to do – the user's next run confirms the fix", to: "/incidents?status=waiting", tone: "calm" },
  ] : [
    { v: c?.open ?? 0, l: "Being handled", d: "Failures L2 is looking at", to: "/incidents?status=open", tone: "warm" },
    { v: c?.waiting ?? 0, l: "Waiting for rerun", d: "Advice given, waiting for the user's next run", to: "/incidents?status=waiting", tone: "calm" },
    { v: c?.resolved ?? 0, l: "Resolved", d: "The rerun succeeded", to: "/incidents?status=resolved", tone: "calm" },
  ];
  const total = canAct ? cards.slice(0, 4).reduce((a, x) => a + x.v, 0) : null;
  return (
    <div className="card">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2 style={{ margin: 0 }}>{canAct ? "Your to-do" : "Today at a glance"}</h2>
        {total !== null && <span className="muted">{total ? `${total} item${total > 1 ? "s" : ""} need L2` : "All clear – nothing needs L2 right now"}</span>}
      </div>
      <div className="todo" style={{ marginTop: 12, marginBottom: 0 }}>
        {cards.map((x) => (
          <Link key={x.l} to={x.to} className={x.v && x.tone !== "calm" ? x.tone : "calm"}>
            <div className="v">{x.v}</div><div className="l">{x.l}</div><div className="d">{x.d}</div>
          </Link>
        ))}
      </div>
    </div>
  );
}
