import { activeZone, fmt } from "../time";
import { ChartCard, DayRow, DayTimeline, Durations, DurTask, Cell, Failing, GROUPS, Legend as ResultLegend, RunsPerDay, Timeline, WeekGrid, WhereItFails } from "./RunCharts";
import { Fragment, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Input, Select } from "@fluentui/react-components";
import { api } from "../api/client";
import { useCan } from "../api/auth";
import { Empty, ErrorBar, Hint, Kpi } from "./common";

// Run monitor: every bot run GenieGuard reports – at its start, every few minutes and at its end (FR-26). For L2 and
// managers; viewers see the per-bot counts only. Users are never contacted about any of this.

interface MonRun {
  id: number; run_id: string; bot: string; task: string; user_id: string; mode: string; state: string; result: string;
  is_long: boolean; minutes: number; duration: string; silent_minutes: number; busy: boolean; last_step: string;
  progress: string; started_at: string; first_seen: string; last_seen: string; ended_at: string | null;
  incident_id: number | null; simulated: boolean; rerun: boolean; usual_minutes: number | null; longer_than_usual: boolean;
  rerun_of?: number | null; open_incident?: number | null;
}

/** "rerun of #12" / "#12 open for this task": the link between a run and the problem it belongs to. */
function RunLinks({ r }: { r: MonRun }) {
  const stop = (e: React.MouseEvent) => e.stopPropagation();
  return <>
    {r.rerun_of ? <Link to={`/incidents/${r.rerun_of}`} onClick={stop} className="small rm-link"> rerun of #{r.rerun_of}</Link>
      : r.rerun && <Badge size="small" appearance="outline"> rerun</Badge>}
    {r.open_incident && r.open_incident !== r.rerun_of && <Link to={`/incidents/${r.open_incident}`} onClick={stop} className="small rm-link"> #{r.open_incident} open for this task</Link>}
  </>;
}
interface Stats { runs: number; completed: number; partial: number; failed: number; hung: number; lost: number; running: number;
  long: number; success_pct: number | null; usual: string; longest: string; last_run: string | null }
interface BotRow extends Stats { bot: string; tasks: (Stats & { task: string; users: (Stats & { user_id: string })[] })[] }
interface UserRow extends Stats { user_id: string; open_incidents: number; tasks: (Stats & { bot: string; task: string })[] }

const STATE: Record<string, { label: string; color: "brand" | "warning" | "danger" | "success" | "informative" | "subtle" }> = {
  RUNNING: { label: "Running", color: "brand" },
  WAITING: { label: "Waiting for the user", color: "informative" },
  WATCHING: { label: "Long run – busy", color: "informative" },
  QUIET: { label: "Quiet – may be stuck", color: "warning" },
  LOST: { label: "Lost contact", color: "danger" },
};
const RESULT: Record<string, { label: string; color: "success" | "warning" | "danger" | "subtle" }> = {
  completed: { label: "Completed", color: "success" },
  partial: { label: "Partially completed", color: "warning" },
  failed: { label: "Failed", color: "danger" },
  hung: { label: "Stopped – not responding", color: "danger" },
  lost: { label: "Lost contact", color: "subtle" },
  cancelled: { label: "Cancelled by the user", color: "subtle" },
};

export function RunState({ r }: { r: Pick<MonRun, "state" | "result"> }) {
  const x = STATE[r.state] ?? RESULT[r.result] ?? { label: r.state, color: "subtle" as const };
  return <Badge appearance="tint" color={x.color}>{x.label}</Badge>;
}

const runLink = (r: MonRun) => (r.is_long ? `/incidents/long-runs/${r.id}` : r.incident_id ? `/incidents/${r.incident_id}` : `/monitor/runs/${r.id}`);

const DAYS = [["1", "Today"], ["7", "Last 7 days"], ["30", "Last 30 days"], ["90", "Last 90 days"]];
function Days({ v, set }: { v: string; set: (x: string) => void }) {
  return <Select value={v} onChange={(_, d) => set(d.value)} aria-label="Period">{DAYS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>;
}

/** Completed / partly / failed (incl. stopped) / lost as one thin bar; the numbers are in the columns beside it. */
function ResultBar({ s }: { s: Stats }) {
  const parts: [string, number, string][] = [["ok", s.completed, "completed"], ["part", s.partial, "partially completed"],
    ["bad", s.failed + s.hung, "failed or stopped"], ["lost", s.lost, "lost contact"]];
  const total = parts.reduce((a, [, n]) => a + n, 0);
  if (!total) return <span className="muted small">–</span>;
  return (
    <span className="rm-bar" role="img" aria-label={parts.filter(([, n]) => n).map(([, n, l]) => `${n} ${l}`).join(", ")}>
      {parts.filter(([, n]) => n).map(([k, n, l]) => <i key={k} className={`rm-${k}`} style={{ flexGrow: n }} title={`${n} ${l}`} />)}
    </span>
  );
}
const Legend = () => (
  <p className="muted small rm-legend"><i className="rm-ok" /> completed <i className="rm-part" /> partially completed <i className="rm-bad" /> failed or stopped <i className="rm-lost" /> lost contact</p>
);
const pct = (s: Stats) => (s.success_pct == null ? "–" : `${s.success_pct} %`);

export function MonitorLive() {
  const nav = useNavigate();
  const q = useQuery({ queryKey: ["monitor-live"], refetchInterval: 15000, queryFn: () => api.get<{ items: MonRun[]; counts: Record<string, number>; bots_open?: BotsOpen }>("/monitor/live") });
  const c = q.data?.counts ?? {};
  const slow = (q.data?.items ?? []).filter((r) => r.longer_than_usual).length;
  return (
    <div className="page">
      <Hint text="Every bot run going on now, as GenieGuard reports it: at the start, every few minutes and at the end. Users are never contacted about this – it is for L2, e.g. when a user calls to say a run is taking long. Refreshes every 15 seconds." />
      <div className="kpis">
        <Kpi label="Running now" value={(c.RUNNING ?? 0) + (c.WATCHING ?? 0)} />
        <Kpi label="Long runs (busy)" value={c.WATCHING ?? 0} />
        <Kpi label="Quiet – may be stuck" value={c.QUIET ?? 0} />
        <Kpi label="Lost contact" value={c.LOST ?? 0} />
        <Kpi label="Longer than usual" value={slow} />
      </div>
      <ErrorBar error={q.error} />
      {q.data?.bots_open && <BotsOpenStrip b={q.data.bots_open} />}
      {q.data && q.data.items.length === 0 && <Empty title="No task is running right now" />}
      {q.data && q.data.items.length > 0 && (
        <div className="table-scroll"><table className="t">
          <thead><tr><th>Status</th><th>User</th><th>Bot · task</th><th>Started</th><th>Running for</th><th>Usual</th><th>Log silent</th><th>Last step</th><th>Last report</th></tr></thead>
          <tbody>{q.data.items.map((r) => (
            <tr key={r.id} className="lr-row" onClick={() => nav(runLink(r))}>
              <td><RunState r={r} /><RunLinks r={r} />{r.simulated && <Badge size="small" appearance="outline"> simulated</Badge>}</td>
              <td className="mono">{r.user_id}</td>
              <td>{r.bot}{r.task && <span className="muted"> · {r.task}</span>}</td>
              <td className="small">{fmt(r.first_seen)}</td>
              <td>{r.duration}{r.longer_than_usual && <div className="small rm-slow">longer than usual</div>}{r.progress && <div className="muted small">{r.progress}</div>}</td>
              <td className="small">{r.usual_minutes != null ? `${Math.round(r.usual_minutes)} min` : "–"}</td>
              <td className="small">{Math.round(r.silent_minutes)} min</td>
              <td className="small">{r.last_step || "–"}</td>
              <td className="small">{fmt(r.last_seen)}</td>
            </tr>))}</tbody>
        </table></div>)}
    </div>
  );
}

type BotsOpen = {
  per_bot: { bot: string; open: number; idle: number }[];
  windows: { bot: string; task: string; window: number | null; state: string; since: string; user_id: string }[];
};

/** Bot windows open on users' PCs (from GenieGuard): idle at their task list or running a task. */
function BotsOpenStrip({ b }: { b: BotsOpen }) {
  if (!b.per_bot.length) return <div className="muted small" style={{ margin: "4px 0 10px" }}>No bot window is open on any PC.</div>;
  return (
    <div className="card" style={{ marginBottom: 12 }}>
      <div style={{ fontWeight: 600, marginBottom: 4 }}>Bots open</div>
      <div className="muted small" style={{ marginBottom: 8 }}>Bot windows open on users' PCs. A bot at its task list is idle – not a run.</div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        {b.per_bot.map((x) => (
          <Badge key={x.bot} appearance="tint" size="large">{x.bot}: {x.open} open{x.idle ? ` · ${x.idle} idle` : ""}</Badge>))}
      </div>
      {b.windows.length > 0 && (
        <div className="table-scroll" style={{ marginTop: 8 }}><table className="t">
          <thead><tr><th>User</th><th>Bot window</th><th>Doing</th><th>Open since</th></tr></thead>
          <tbody>{b.windows.map((w, i) => (
            <tr key={i}>
              <td className="mono">{w.user_id}</td>
              <td>{w.bot}{w.window ? <span className="muted"> · window {w.window}</span> : null}</td>
              <td>{w.task ? <>{w.task}<span className="muted small"> – {w.state}</span></> : <span className="muted">at its task list</span>}</td>
              <td className="small">{fmt(w.since)}</td>
            </tr>))}</tbody>
        </table></div>)}
    </div>
  );
}

export function MonitorBots() {
  const [days, setDays] = useState("7");
  const [open, setOpen] = useState<string | null>(null);
  const l2 = useCan("admin");
  const q = useQuery({ queryKey: ["monitor-bots", days], refetchInterval: 60000, queryFn: () => api.get<{ items: BotRow[]; users_shown: boolean }>(`/monitor/bots?days=${days}`) });
  const all = (q.data?.items ?? []).reduce((a, b) => ({ runs: a.runs + b.runs, ok: a.ok + b.completed + b.partial, bad: a.bad + b.failed + b.hung }), { runs: 0, ok: 0, bad: 0 });
  return (
    <div className="page">
      <Hint text={`How each bot and task is doing, from every run GenieGuard reported. Open a bot to see its tasks${l2 ? " and, per task, each user" : ""}. Success = completed or partially completed, out of the runs that ended.`} />
      <div className="row filters"><Days v={days} set={setDays} /></div>
      <div className="kpis">
        <Kpi label="Runs" value={all.runs} />
        <Kpi label="Completed (incl. partly)" value={all.ok} />
        <Kpi label="Failed or stopped" value={all.bad} />
        <Kpi label="Bots" value={q.data?.items.length ?? 0} />
      </div>
      <ErrorBar error={q.error} />
      {q.data && q.data.items.length === 0 && <Empty title="No runs reported in this period" />}
      {q.data && q.data.items.length > 0 && (<>
        <Legend />
        <div className="table-scroll"><table className="t rm-table">
          <thead><tr><th>Bot / task{q.data.users_shown ? " / user" : ""}</th><th>Runs</th><th>Results</th><th>Completed</th><th>Partly</th><th>Failed</th><th>Stopped</th><th>Success</th><th>Long runs</th><th>Usual time</th><th>Longest</th><th>Last run</th></tr></thead>
          <tbody>{q.data.items.map((b) => (
            <Fragment key={b.bot}>
              <StatRow s={b} name={<button className="linklike" aria-expanded={open === b.bot} onClick={() => setOpen(open === b.bot ? null : b.bot)}>{open === b.bot ? "▾" : "▸"} <b>{b.bot}</b> <span className="muted small">{b.tasks.length} task{b.tasks.length === 1 ? "" : "s"}</span></button>} />
              {open === b.bot && b.tasks.map((t) => (
                <Fragment key={t.task}>
                  <StatRow s={t} cls="rm-task" name={<span>{t.task || "–"}</span>} />
                  {t.users.map((u) => <StatRow key={u.user_id} s={u} cls="rm-user" name={<Link className="mono" to={`/monitor/history?q=${encodeURIComponent(u.user_id)}`}>{u.user_id}</Link>} />)}
                </Fragment>))}
            </Fragment>))}</tbody>
        </table></div>
      </>)}
    </div>
  );
}

function StatRow({ s, name, cls }: { s: Stats; name: JSX.Element; cls?: string }) {
  return (
    <tr className={cls}>
      <td>{name}</td><td>{s.runs}</td><td><ResultBar s={s} /></td><td>{s.completed}</td><td>{s.partial}</td><td>{s.failed}</td><td>{s.hung}</td>
      <td>{pct(s)}</td><td>{s.long}</td><td>{s.usual}</td><td>{s.longest}</td><td className="small">{s.last_run ? fmt(s.last_run) : "–"}</td>
    </tr>
  );
}

export function MonitorUsers() {
  const [days, setDays] = useState("7");
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const d = useQuery({ queryKey: ["monitor-users", days], refetchInterval: 60000, queryFn: () => api.get<{ items: UserRow[] }>(`/monitor/users?days=${days}`) });
  const rows = (d.data?.items ?? []).filter((u) => !q.trim() || u.user_id.includes(q.trim()));
  return (
    <div className="page">
      <Hint text="Per user: how their runs went, per bot task, and their open incidents – useful when a user says 'it always fails for me' or 'it takes ages for me'. Users never see this." />
      <div className="row filters"><Days v={days} set={setDays} /><Input placeholder="Employee number" value={q} onChange={(_, x) => setQ(x.value)} /></div>
      <ErrorBar error={d.error} />
      {d.data && rows.length === 0 && <Empty title="No runs reported in this period" />}
      {rows.length > 0 && (<>
        <Legend />
        <div className="table-scroll"><table className="t rm-table">
          <thead><tr><th>User / bot task</th><th>Runs</th><th>Results</th><th>Completed</th><th>Partly</th><th>Failed</th><th>Stopped</th><th>Success</th><th>Long runs</th><th>Usual time</th><th>Longest</th><th>Last run</th></tr></thead>
          <tbody>{rows.map((u) => (
            <Fragment key={u.user_id}>
              <StatRow s={u} name={<span><button className="linklike" aria-expanded={open === u.user_id} onClick={() => setOpen(open === u.user_id ? null : u.user_id)}>{open === u.user_id ? "▾" : "▸"} <b className="mono">{u.user_id}</b></button>
                {u.open_incidents > 0 && <> <Link to={`/incidents?q=${encodeURIComponent(u.user_id)}`}><Badge size="small" color="warning" appearance="tint">{u.open_incidents} open incident{u.open_incidents === 1 ? "" : "s"}</Badge></Link></>}
                {" "}<Link className="small" to={`/monitor/history?q=${encodeURIComponent(u.user_id)}`}>runs</Link></span>} />
              {open === u.user_id && u.tasks.map((t) => <StatRow key={`${t.bot}|${t.task}`} s={t} cls="rm-task" name={<span>{t.bot} <span className="muted">· {t.task}</span></span>} />)}
            </Fragment>))}</tbody>
        </table></div>
      </>)}
    </div>
  );
}

const CHART_KEYS = ["bot", "task", "day", "hour", "weekday", "user_id"] as const;

export function MonitorHistory() {
  const nav = useNavigate();
  const url = new URLSearchParams(location.search);
  const [q, setQ] = useState(url.get("q") ?? url.get("user_id") ?? "");
  const [result, setResult] = useState(url.get("result") ?? "");
  const [days, setDays] = useState(url.get("days") ?? "7");
  const [chart, setChart] = useState(() => Object.fromEntries(CHART_KEYS.filter((k) => k !== "user_id" && url.get(k)).map((k) => [k, url.get(k)!])));
  const extra = Object.entries(chart).map(([k, v]) => `&${k}=${encodeURIComponent(v)}`).join("");
  const d = useQuery({ queryKey: ["monitor-runs", q, result, days, extra], refetchInterval: 30000,
    queryFn: () => api.get<{ items: MonRun[] }>(`/monitor/runs?q=${encodeURIComponent(q)}&result=${result}&days=${days}&limit=300&tz=${encodeURIComponent(activeZone())}${extra}`) });
  const WEEK = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const chip = Object.keys(chart).length > 0 && [chart.bot && `${chart.bot}${chart.task ? ` · ${chart.task}` : ""}`, chart.day && chart.day,
    chart.weekday && `${WEEK[Number(chart.weekday)]}`, chart.hour && `${chart.hour.padStart(2, "0")}:00–${chart.hour.padStart(2, "0")}:59`].filter(Boolean).join(", ");
  return (
    <div className="page">
      <Hint text="Every run, newest first. A failed run links to its incident; a long run to its long-run history. Kept for 90 days." />
      <div className="row filters">
        <Input placeholder="Employee number, bot or task" value={q} onChange={(_, x) => setQ(x.value)} style={{ minWidth: 260 }} />
        <Select value={result} onChange={(_, x) => setResult(x.value)} aria-label="Result">
          <option value="">All results</option><option value="running">Running now</option><option value="completed">Completed</option>
          <option value="partial">Partially completed</option><option value="failed">Failed</option><option value="hung">Stopped – not responding</option>
          <option value="lost">Lost contact</option><option value="cancelled">Cancelled by the user</option><option value="long">Long runs</option>
        </Select>
        <Days v={days} set={setDays} />
        {chip && <Button size="small" appearance="outline" onClick={() => { setChart({}); history.replaceState(null, "", "/monitor/history"); }}>From the chart: {chip} ✕</Button>}
      </div>
      <ErrorBar error={d.error} />
      {d.data && d.data.items.length === 0 && <Empty title="No runs match" />}
      {d.data && d.data.items.length > 0 && (
        <div className="table-scroll"><table className="t">
          <thead><tr><th>Started</th><th>Result</th><th>User</th><th>Bot · task</th><th>Took</th><th>Mode</th><th>Last step</th><th>Incident</th></tr></thead>
          <tbody>{d.data.items.map((r) => (
            <tr key={r.id} className="lr-row" onClick={() => nav(runLink(r))}>
              <td className="small">{fmt(r.first_seen)}</td>
              <td><RunState r={r} />{r.is_long && <Badge size="small" appearance="outline"> long run</Badge>}<RunLinks r={r} />{r.simulated && <Badge size="small" appearance="outline"> simulated</Badge>}</td>
              <td className="mono">{r.user_id}</td>
              <td>{r.bot}{r.task && <span className="muted"> · {r.task}</span>}</td>
              <td>{r.duration}{r.longer_than_usual && <div className="small rm-slow">longer than usual</div>}</td>
              <td className="small">{r.mode}</td>
              <td className="small">{r.last_step || "–"}</td>
              <td>{r.incident_id ? <Link to={`/incidents/${r.incident_id}`} onClick={(e) => e.stopPropagation()}>#{r.incident_id}</Link> : "–"}</td>
            </tr>))}</tbody>
        </table></div>)}
    </div>
  );
}


// ── Overview: the run history as charts ─────────────────────────────────────────────────────────────
interface Trends {
  kpi: { runs: number; success_pct: number | null; median: string; long: number; slower: number; cancelled: number };
  per_day: DayRow[]; timeline: Timeline; durations: DurTask[]; grid: Cell[][]; failing: Failing[];
  options: { bots: string[]; tasks: string[]; users?: string[] }; users_shown: boolean;
}

export function MonitorOverview() {
  const nav = useNavigate();
  const l2 = useCan("admin");
  const [days, setDays] = useState("7");
  const [bot, setBot] = useState("");
  const [task, setTask] = useState("");
  const [user, setUser] = useState("");
  const [sim, setSim] = useState(true);
  const [day, setDay] = useState("");
  const tz = activeZone();
  const qs = `days=${days}&bot=${encodeURIComponent(bot)}&task=${encodeURIComponent(task)}&user_id=${encodeURIComponent(user)}&sim=${sim}&tz=${encodeURIComponent(tz)}&day=${day}`;
  const q = useQuery({ queryKey: ["monitor-trends", qs], refetchInterval: 60000, queryFn: () => api.get<Trends>(`/monitor/trends?${qs}`) });
  const t = q.data;
  const toHistory = (p: Record<string, string | number>) => {
    const base: Record<string, string> = { days, ...(bot ? { bot } : {}), ...(task ? { task } : {}), ...(user ? { user_id: user } : {}) };
    nav(`/monitor/history?${new URLSearchParams({ ...base, ...Object.fromEntries(Object.entries(p).map(([k, v]) => [k, String(v)])) })}`);
  };
  const tasks = (t?.options.tasks ?? []).filter((x) => !bot || x.startsWith(`${bot}|`));
  return (
    <div className="page">
      <Hint text="The run history as pictures: how runs went per day, what ran when, how long each task takes, when bots are used and where they fail. Hover for numbers, click to list the runs. Times in the zone chosen at the top." />
      <div className="row filters">
        <Days v={days} set={(v) => { setDays(v); setDay(""); }} />
        <Select value={bot} onChange={(_, d) => { setBot(d.value); setTask(""); }} aria-label="Bot"><option value="">All bots</option>{t?.options.bots.map((b) => <option key={b}>{b}</option>)}</Select>
        <Select value={task} onChange={(_, d) => setTask(d.value)} aria-label="Task"><option value="">All tasks</option>{tasks.map((x) => <option key={x} value={x.split("|")[1]}>{x.replace("|", " · ")}</option>)}</Select>
        {l2 && <Select value={user} onChange={(_, d) => setUser(d.value)} aria-label="User"><option value="">All users</option>{t?.options.users?.map((u) => <option key={u}>{u}</option>)}</Select>}
        <Checkbox label="Include simulated runs" checked={sim} onChange={(_, d) => setSim(!!d.checked)} />
      </div>
      <ErrorBar error={q.error} />
      {t && (<>
        <div className="kpis">
          <Kpi label="Runs" value={t.kpi.runs} />
          <Kpi label="Success" value={t.kpi.success_pct == null ? "–" : `${t.kpi.success_pct} %`} />
          <Kpi label="Usual time (median)" value={t.kpi.median} />
          <Kpi label="Long runs" value={t.kpi.long} />
          <Kpi label="Longer than usual" value={t.kpi.slower} />
          <Kpi label="Cancelled by the user" value={t.kpi.cancelled} />
        </div>
        <div className="rc-grid2">
          <ChartCard title="Runs per day" ask="Are failures going up or down?" table={
            <table className="t"><thead><tr><th>Day</th>{GROUPS.map((g) => <th key={g.k}>{g.label}</th>)}</tr></thead>
              <tbody>{t.per_day.map((r) => <tr key={r.day}><td>{r.day}</td>{GROUPS.map((g) => <td key={g.k}>{r[g.k]}</td>)}</tr>)}</tbody></table>}>
            <ResultLegend />
            <RunsPerDay rows={t.per_day} onDay={(d) => toHistory({ day: d })} />
          </ChartCard>
          <ChartCard title="Where it fails" ask="Which bot task needs attention? Failed or stopped, out of the runs that ended." table={
            <table className="t"><thead><tr><th>Bot · task</th><th>Runs</th><th>Failed or stopped</th><th>Rate</th></tr></thead>
              <tbody>{t.failing.map((r) => <tr key={r.task}><td>{r.task}</td><td>{r.runs}</td><td>{r.failed}</td><td>{r.rate} %</td></tr>)}</tbody></table>}>
            <WhereItFails rows={t.failing} onTask={(x) => { const [b, ...rest] = x.split(" · "); toHistory({ bot: b, task: rest.join(" · ") }); }} />
          </ChartCard>
        </div>
        <ChartCard title="What ran when" ask={t.users_shown ? "One day, one lane per user: which tasks ran, how long, and what overlapped." : "One day, one lane per bot task: how long runs took and what overlapped."} table={
          <table className="t"><thead><tr><th>{t.timeline.lane_kind}</th><th>Start</th><th>Took</th><th>Result</th><th>Bot · task</th></tr></thead>
            <tbody>{t.timeline.lanes.flatMap((l) => l.runs.map((r) => <tr key={r.id}><td>{l.lane}</td><td>{`${String(Math.floor(r.start / 60)).padStart(2, "0")}:${String(Math.floor(r.start % 60)).padStart(2, "0")}`}</td><td>{Math.round(r.minutes)} min</td><td>{r.result}{r.is_long ? " · long run" : ""}</td><td>{r.label || l.lane}</td></tr>))}</tbody></table>}>
          <ResultLegend />
          <DayTimeline tl={t.timeline} onDay={setDay} />
        </ChartCard>
        <div className="rc-grid2">
          <ChartCard title="How long each task takes" ask="Finished runs per task, with the usual time – is a run unusually slow?" table={
            <table className="t"><thead><tr><th>Bot · task</th><th>Finished runs</th><th>Usual</th><th>Slowest 10 % from</th><th>Longest</th></tr></thead>
              <tbody>{t.durations.map((r) => <tr key={r.task}><td>{r.task}</td><td>{r.runs}</td><td>{r.median} min</td><td>{r.p90} min</td><td>{r.max} min</td></tr>)}</tbody></table>}>
            <Durations rows={t.durations} />
          </ChartCard>
          <ChartCard title="When bots run" ask="Busy hours and days – and when failures cluster." table={
            <table className="t"><thead><tr><th>Day</th>{Array.from({ length: 24 }, (_, h) => <th key={h}>{h}</th>)}</tr></thead>
              <tbody>{t.grid.map((row, d) => <tr key={d}><td>{["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][d]}</td>{row.map((c, h) => <td key={h}>{c.runs ? `${c.runs}${c.bad ? ` (${c.bad})` : ""}` : ""}</td>)}</tr>)}</tbody></table>}>
            <WeekGrid grid={t.grid} onCell={(w, h) => toHistory({ weekday: w, hour: h })} />
          </ChartCard>
        </div>
      </>)}
    </div>
  );
}
