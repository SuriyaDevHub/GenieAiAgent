import { fmt } from "../time";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Input, Tab, TabList } from "@fluentui/react-components";
import { api } from "../api/client";
import { useCan } from "../api/auth";
import { Empty, ErrorBar, Hint, Kpi } from "./common";

interface Lr {
  id: number; run_id: string; bot: string; task: string; user_id: string; machine: string; mode: string; state: string;
  started_at: string; minutes_running: number; silent_minutes: number; busy: boolean; last_step: string; progress: string;
  processes: string[]; incident_id: number | null; simulated: boolean; alerts: string[]; first_seen: string; last_seen: string;
  ended_at: string | null; duration: string; result: string; is_long: boolean; parent_run_id: string;
}
interface Point { at: string; min: number; silent: number; busy: boolean; cpu: number; lines: number; phase: string; progress: string }
interface LrDetail extends Lr { points: Point[]; limits: Limits }
interface Limits { long_after_min: number; hang_idle_min: number; report_every_min: number; hard_limit_min: number; lost_after_min: number }
interface LimitsDoc { default: Limits; tasks: Record<string, Partial<Limits>>; usual: { bot: string; task: string; runs: number; median: string; longest: string }[] }

const dur = (m: number) => { const x = Math.round(m); return x >= 60 ? `${Math.floor(x / 60)} h ${String(x % 60).padStart(2, "0")} min` : `${x} min`; };
const STATE: Record<string, { label: string; color: "brand" | "warning" | "danger" | "success" | "informative" }> = {
  RUNNING: { label: "Running", color: "brand" },
  WATCHING: { label: "Busy – running", color: "brand" },
  QUIET: { label: "Quiet – may be stuck", color: "warning" },
  LOST: { label: "Lost contact", color: "danger" },
  FINISHED: { label: "Finished", color: "success" },
  FAILED: { label: "Ended in an error", color: "danger" },
};
const StateBadge = ({ s }: { s: string }) => <Badge appearance="tint" color={STATE[s]?.color ?? "informative"}>{STATE[s]?.label ?? s}</Badge>;

/** What L2 can say when a user calls "my bot seems stuck". */
function sayToUser(r: Lr): string {
  if (r.state === "RUNNING") return `It is running – ${dur(r.minutes_running)} so far, a normal run so far. Last step: ${r.last_step || "–"}.`;
  if (r.state === "WATCHING") return `It is working – leave it running. Busy for ${dur(r.minutes_running)}, still using the PC (CPU). Last step: ${r.last_step || "–"}.`;
  if (r.state === "QUIET") return `It may be stuck – no log line for ${dur(r.silent_minutes)} and no activity. If it stays quiet, GenieGuard closes it and the user gets the usual answer.`;
  if (r.state === "LOST") return "We have lost contact – the PC may be off or GenieGuard closed. Ask the user whether the bot window is still open.";
  if (r.state === "FINISHED") return `It finished after ${dur(r.minutes_running)}. Ask the user to check the output.`;
  return "It ended in an error – open the incident for the answer the user got.";
}

export function LongRuns() {
  const { id } = useParams();
  if (id) return <LongRunDetail id={Number(id)} fromMonitor={location.pathname.startsWith("/monitor/")} />;
  return <LongRunList />;
}

function LongRunList() {
  const [state, setState] = useState("active");
  const [q, setQ] = useState(new URLSearchParams(location.search).get("q") ?? "");
  const nav = useNavigate();
  const list = useQuery({ queryKey: ["long-runs", state, q], refetchInterval: 30000,
    queryFn: () => api.get<{ items: Lr[]; active: Record<string, number> }>(`/long-runs?state=${state}&q=${encodeURIComponent(q)}`) });
  const a = list.data?.active ?? {};
  return (
    <div className="page">
      <Hint text="Bots busy for a long time without writing to their log – for example a large input that takes 1–2 hours. GenieGuard does not stop them; it reports every few minutes. Not an error: the user gets no answer or e-mail and no ticket is raised. If the run then fails, the normal incident is created and linked here." />
      <div className="kpis">
        <Kpi label="Busy now" value={a.WATCHING ?? 0} />
        <Kpi label="Quiet – may be stuck" value={a.QUIET ?? 0} />
        <Kpi label="Lost contact" value={a.LOST ?? 0} />
      </div>
      <div className="row filters">
        <TabList selectedValue={state} onTabSelect={(_, t) => setState(String(t.value))}>
          <Tab value="active">Running now</Tab><Tab value="FINISHED">Finished</Tab><Tab value="FAILED">Ended in an error</Tab><Tab value="all">All</Tab>
          <Tab value="limits">Limits &amp; usual times</Tab>
        </TabList>
        {state !== "limits" && <Input placeholder="Employee number, bot, task or LR-n" value={q} onChange={(_, d) => setQ(d.value)} style={{ minWidth: 280 }} />}
      </div>
      {state === "limits" ? <LimitsPanel /> : (<>
        <ErrorBar error={list.error} />
        {list.data && list.data.items.length === 0 && <Empty title={state === "active" ? "No long runs right now" : "Nothing here"} />}
        {list.data && list.data.items.length > 0 && (
          <div className="table-scroll"><table className="t">
            <thead><tr><th>Long run</th><th>Status</th><th>User</th><th>Bot · task</th><th>Running for</th><th>Log silent</th><th>Last step</th><th>Last report</th></tr></thead>
            <tbody>{list.data.items.map((r) => (
              <tr key={r.id} className="lr-row" onClick={() => nav(`/incidents/long-runs/${r.id}`)}>
                <td><Link to={`/incidents/long-runs/${r.id}`}>LR-{r.id}</Link>{r.simulated && <Badge size="small" appearance="outline"> simulated</Badge>}</td>
                <td><StateBadge s={r.state} />{r.incident_id && <> <Link to={`/incidents/${r.incident_id}`} onClick={(e) => e.stopPropagation()}>#{r.incident_id}</Link></>}</td>
                <td className="mono">{r.user_id}</td>
                <td>{r.bot}{r.task && <span className="muted"> · {r.task}</span>}</td>
                <td>{r.duration}{r.progress && <div className="muted small">{r.progress}</div>}</td>
                <td>{dur(r.silent_minutes)}</td>
                <td className="small">{r.last_step || "–"}</td>
                <td className="small">{fmt(r.last_seen)}</td>
              </tr>))}</tbody>
          </table></div>)}
      </>)}
    </div>
  );
}

function LongRunDetail({ id, fromMonitor }: { id: number; fromMonitor: boolean }) {
  const d = useQuery({ queryKey: ["long-run", id], refetchInterval: 30000, queryFn: () => api.get<LrDetail>(`/long-runs/${id}`) });
  const r = d.data;
  return (
    <div className="page">
      <p>{fromMonitor ? <Link to="/monitor/history">← Run monitor · History</Link> : <Link to="/incidents/long-runs">← Long runs</Link>}</p>
      <ErrorBar error={d.error} />
      {r && (<>
        <h2 className="lr-title">{r.is_long ? `LR-${r.id}` : `Run ${r.id}`} · {r.bot}{r.task && ` · ${r.task}`} <StateBadge s={r.state} />{r.simulated && <Badge appearance="outline">simulated</Badge>}</h2>
        <div className={`lr-say ${r.state === "WATCHING" || r.state === "FINISHED" ? "" : "warn"}`}><b>What to tell the user:</b> {sayToUser(r)}</div>
        {r.incident_id && <div className="note warn">This run then ended in an error – incident <Link to={`/incidents/${r.incident_id}`}>#{r.incident_id}</Link> has the diagnosis and the answer the user got. Same run ID, so this history stays with it.</div>}
        <div className="kpis">
          <Kpi label="Running for" value={r.duration} />
          <Kpi label="Log silent for" value={dur(r.silent_minutes)} />
          <Kpi label="Activity" value={r.busy ? "Busy (CPU)" : "Quiet"} />
          <Kpi label="Progress" value={r.progress || "not logged"} />
        </div>
        <ActivityChart points={r.points} hangAfter={r.limits.hang_idle_min} />
        <div className="detail-grid">
          <dl className="sugg">
            <dt>User</dt><dd className="mono">{r.user_id}</dd>
            <dt>PC</dt><dd>{r.machine || "–"}</dd>
            <dt>Mode</dt><dd>{r.mode}</dd>
            <dt>Started (user's PC)</dt><dd>{r.started_at || "–"}</dd>
            <dt>Last step</dt><dd>{r.last_step || "–"}</dd>
            <dt>Processes watched</dt><dd>{r.processes.join(", ") || "–"}</dd>
            <dt>Run ID</dt><dd className="mono small">{r.run_id}</dd>
          </dl>
          <dl className="sugg">
            <dt>Counts as long after</dt><dd>{dur(r.limits.long_after_min)} silent while busy</dd>
            <dt>Treated as hung after</dt><dd>{dur(r.limits.hang_idle_min)} silent and idle</dd>
            <dt>Team alert at</dt><dd>{dur(r.limits.hard_limit_min)} running</dd>
            <dt>Lost contact after</dt><dd>{dur(r.limits.lost_after_min)} without a report</dd>
            <dt>Team e-mails sent</dt><dd>{r.alerts.length ? r.alerts.map((x) => ({ limit: "past the limit", quiet: "gone quiet", lost: "lost contact" } as Record<string, string>)[x] ?? x).join(", ") : "none"}</dd>
          </dl>
        </div>
        <h3>Reports from GenieGuard</h3>
        <div className="table-scroll"><table className="t">
          <thead><tr><th>Time</th><th>Running</th><th>Log silent</th><th>Activity</th><th>CPU (last period)</th><th>Log lines</th><th>Progress</th></tr></thead>
          <tbody>{[...r.points].reverse().map((p, i) => (
            <tr key={i}><td>{fmt(p.at)}</td><td>{dur(p.min)}</td><td>{dur(p.silent)}</td>
              <td>{({ started: "Started", completed: "Completed", partial: "Partially completed", failed: "Ended in an error", hung: "Stopped – not responding" } as Record<string, string>)[p.phase] ?? (p.busy ? "Busy" : "Quiet")}</td>
              <td>{p.cpu} s</td><td>{p.lines}</td><td>{p.progress || "–"}</td></tr>))}</tbody>
        </table></div>
      </>)}
    </div>
  );
}

/** One bar per report: height = minutes the log has been silent; colour = busy or quiet. */
function ActivityChart({ points, hangAfter }: { points: Point[]; hangAfter: number }) {
  if (points.length < 2) return null;
  const max = Math.max(hangAfter, ...points.map((p) => p.silent), 1);
  return (
    <figure className="lr-chart" aria-label="Log silence per report">
      <figcaption className="muted small">Minutes since the last log line, per report · <span className="lr-key busy" /> busy <span className="lr-key quiet" /> quiet · dashed line: treated as hung if quiet this long</figcaption>
      <div className="lr-bars">
        <div className="lr-hang" style={{ bottom: `${(hangAfter / max) * 100}%` }} />
        {points.map((p, i) => (
          <div key={i} className={`lr-bar ${p.busy ? "busy" : "quiet"}`} style={{ height: `${Math.max(2, (p.silent / max) * 100)}%` }}
            title={`${fmt(p.at)} · running ${dur(p.min)} · silent ${dur(p.silent)} · ${p.busy ? "busy" : "quiet"} · CPU ${p.cpu} s`} />))}
      </div>
    </figure>
  );
}

function LimitsPanel() {
  const qc = useQueryClient();
  const canEdit = useCan("manager");
  const q = useQuery({ queryKey: ["long-run-limits"], queryFn: () => api.get<LimitsDoc>("/long-runs/limits") });
  const [def, setDef] = useState<Limits | null>(null);
  useEffect(() => { if (q.data && !def) setDef(q.data.default); }, [q.data, def]);
  const save = useMutation({ mutationFn: () => api.put("/long-runs/limits", { default: def }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["long-run-limits"] }) });
  const FIELDS: [keyof Limits, string][] = [["long_after_min", "Counts as a long run after (min silent, busy)"],
    ["hang_idle_min", "Treated as hung after (min silent and idle)"], ["report_every_min", "GenieGuard reports every (min)"],
    ["hard_limit_min", "Team e-mail when running longer than (min)"], ["lost_after_min", "Lost contact after (min without a report)"]];
  return (<>
    <ErrorBar error={q.error ?? save.error} />
    {def && (
      <div className="card">
        <h3>Limits for every task</h3>
        <p className="muted small">GenieGuard reads these from Genie Pulse before each start, so changing them needs no new GenieGuard. A busy bot is never stopped.</p>
        <div className="row">{FIELDS.map(([k, label]) => (
          <label key={k} className="lr-field">{label}
            <Input type="number" value={String(def[k])} disabled={!canEdit} onChange={(_, d) => setDef({ ...def, [k]: Number(d.value) })} style={{ width: 90 }} /></label>))}
        </div>
        {canEdit && <Button appearance="primary" onClick={() => save.mutate()} disabled={save.isPending}>Save limits</Button>}
        {save.isSuccess && <span className="muted small"> Saved – GenieGuards pick it up at their next start.</span>}
      </div>)}
    {q.data && (
      <div className="card">
        <h3>How long long runs usually take</h3>
        {q.data.usual.length === 0 ? <p className="muted">No finished long runs in the last 60 days yet.</p> : (
          <table className="t"><thead><tr><th>Bot</th><th>Task</th><th>Long runs</th><th>Usual (median)</th><th>Longest</th></tr></thead>
            <tbody>{q.data.usual.map((u) => <tr key={`${u.bot}|${u.task}`}><td>{u.bot}</td><td>{u.task}</td><td>{u.runs}</td><td>{u.median}</td><td>{u.longest}</td></tr>)}</tbody></table>)}
        {Object.keys(q.data.tasks).length > 0 && <p className="muted small">Task-specific limits: {Object.entries(q.data.tasks).map(([k, v]) => `${k.replace("|", " · ")} (${Object.entries(v).map(([a, b]) => `${a.replace(/_min$/, "").replace(/_/g, " ")} ${b}`).join(", ")})`).join("; ")}</p>}
      </div>)}
  </>);
}
