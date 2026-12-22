import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Dropdown, Field, Input, Option, Switch, Tab, TabList } from "@fluentui/react-components";
import { api } from "../api/client";
import { useCan } from "../api/auth";
import { Empty, ErrorBar, Hint, JiraLink, Kpi } from "./common";

interface Ki { id: number; bot: string; title: string; status: string; jira_key: string; other_bots: string[]; created: string | null; resolved: string | null }
interface Err { signature: string; label: string; category: string; bots: { bot: string; tasks: string[] }[]; bot_count: number; task_count: number;
  users: number; runs: number; first: string; last: string; outage_runs: number; known_issues: Ki[]; incidents: number[] }
interface Heat { bot: string; task: string; runs: number; users: number; known_issues: number }
interface Shared { frame: string; bots: string[]; task_count: number; runs: number; users: number; errors: string[]; known_issues: Ki[] }
interface Burst { signature: string; label: string; bots: string[]; users: number; runs: number; from: string; to: string; rule_id: string; incidents: number[] }
interface Sug { a: Ki; b: Ki; why: string; strength: string; decision: string; decided_by: string; note: string }
interface Data { days: number; runs: number; errors: Err[]; heat: Heat[]; shared_code: Shared[]; bursts: Burst[]; suggestions: Sug[];
  timeline: Ki[]; legacy_cross_bot: Ki[]; bots: string[] }

const when = (s: string | null) => (s ? new Date(s).toLocaleString(undefined, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "–");
const KiRef = ({ k }: { k: Ki }) => (
  <span className="ki-ref"><Link to={`/incidents/known/${k.id}`}>KI-{k.id}</Link> <span className="muted small">{k.bot}</span>
    {k.jira_key && <> · <JiraLink k={k.jira_key} /></>}</span>);

export function Correlation() {
  const [days, setDays] = useState(30);
  const [bot, setBot] = useState("");
  const [sim, setSim] = useState(false);
  const [tab, setTab] = useState("errors");
  const q = useQuery({ queryKey: ["correlation", days, bot, sim],
    queryFn: () => api.get<Data>(`/correlation?days=${days}&bot=${encodeURIComponent(bot)}&simulated=${sim}`) });
  const d = q.data;
  return (
    <div className="page">
      <Hint text="How failures relate across bots and tasks. A known issue and its Jira ticket are for one bot; when the same problem shows up in other bots, it appears here so L2 can decide. Nothing on this page changes Jira." />
      <div className="row filters">
        <Field label="Period"><Dropdown style={{ minWidth: 150 }} value={`Last ${days} days`} selectedOptions={[String(days)]} onOptionSelect={(_, o) => setDays(Number(o.optionValue))}>
          {[7, 30, 90, 180].map((n) => <Option key={n} value={String(n)}>{`Last ${n} days`}</Option>)}</Dropdown></Field>
        <Field label="Bot"><Dropdown style={{ minWidth: 160 }} value={bot || "All bots"} selectedOptions={[bot]} onOptionSelect={(_, o) => setBot(o.optionValue ?? "")}>
          <Option value="">All bots</Option>{(d?.bots ?? []).map((b) => <Option key={b} value={b}>{b}</Option>)}</Dropdown></Field>
        <Field label="Simulated runs"><Switch checked={sim} onChange={(_, x) => setSim(x.checked)} label={sim ? "included" : "left out"} /></Field>
      </div>
      <ErrorBar error={q.error} />
      {d && (<>
        <div className="kpis">
          <Kpi label="Failed runs in period" value={d.runs} />
          <Kpi label="Errors in 2+ bots or tasks" value={d.errors.length} />
          <Kpi label="Shared code hot spots" value={d.shared_code.length} />
          <Kpi label="Possible silent outages" value={d.bursts.length} />
          <Kpi label="Links to decide" value={d.suggestions.filter((s) => !s.decision).length} />
        </div>
        {d.legacy_cross_bot.length > 0 && (
          <div className="note warn">
            {d.legacy_cross_bot.length} known issue(s) still hold runs of more than one bot (grouped before Dec 2026):{" "}
            {d.legacy_cross_bot.map((k) => <span key={k.id}><KiRef k={k} /> (+{k.other_bots.join(", ")}) </span>)}.
            Open each and use <b>Remove from group</b> on the other bots' runs; they then get their own known issue.
          </div>)}
        <TabList selectedValue={tab} onTabSelect={(_, t) => setTab(String(t.value))} className="section-tabs">
          <Tab value="errors">Same error, many places</Tab><Tab value="heat">Bot × task</Tab><Tab value="code">Shared code</Tab>
          <Tab value="bursts">Same time, same system</Tab><Tab value="links">Suggested links</Tab><Tab value="timeline">Timeline</Tab>
        </TabList>
        {tab === "errors" && <Errors rows={d.errors} />}
        {tab === "heat" && <HeatMap rows={d.heat} />}
        {tab === "code" && <SharedCode rows={d.shared_code} />}
        {tab === "bursts" && <Bursts rows={d.bursts} />}
        {tab === "links" && <Links rows={d.suggestions} />}
        {tab === "timeline" && <Timeline rows={d.timeline} />}
      </>)}
    </div>
  );
}

function Errors({ rows }: { rows: Err[] }) {
  if (!rows.length) return <Empty title="No error was seen in more than one bot or task in this period." />;
  return (
    <div className="table-wrap"><table className="t">
      <thead><tr><th>Error</th><th>Bots and tasks</th><th>Users</th><th>Runs</th><th>First / last seen</th><th>Known issues</th></tr></thead>
      <tbody>{rows.map((e) => (
        <tr key={e.signature}>
          <td><div className="mono small">{e.label}</div><Badge appearance="outline" size="small">{e.category}</Badge>
            {e.outage_runs > 0 && <Badge appearance="tint" color="warning" size="small"> {e.outage_runs} in an outage</Badge>}</td>
          <td><b>{e.bot_count} bot(s) · {e.task_count} task(s)</b>
            {e.bots.map((b) => <div key={b.bot} className="small">{b.bot}: {b.tasks.join(", ")}</div>)}</td>
          <td>{e.users}</td><td>{e.runs}</td>
          <td className="small">{when(e.first)}<br />{when(e.last)}</td>
          <td>{e.known_issues.length ? e.known_issues.map((k) => <div key={k.id}><KiRef k={k} /></div>) : <span className="muted">none yet</span>}</td>
        </tr>))}</tbody>
    </table></div>);
}

function HeatMap({ rows }: { rows: Heat[] }) {
  if (!rows.length) return <Empty title="No failed runs in this period." />;
  const bots = [...new Set(rows.map((r) => r.bot))];
  const tasks = [...new Set(rows.map((r) => r.task))].sort();
  const max = Math.max(...rows.map((r) => r.runs), 1);
  const cell = (b: string, t: string) => rows.find((r) => r.bot === b && r.task === t);
  return (<>
    <p className="muted small">Failed runs per bot and task. Darker = more runs. Hover a cell for users and known issues; click it to see the incidents.</p>
    <div className="table-wrap"><table className="t heat">
      <thead><tr><th>Bot \ Task</th>{tasks.map((t) => <th key={t} className="small">{t}</th>)}</tr></thead>
      <tbody>{bots.map((b) => (
        <tr key={b}><th>{b}</th>{tasks.map((t) => {
          const c = cell(b, t);
          if (!c) return <td key={t} className="heat-empty" />;
          const pct = Math.round(15 + 70 * (c.runs / max));
          return (
            <td key={t} className="heat-cell" style={{ ["--heat" as string]: `${pct}%` }}
                title={`${b} · ${t}: ${c.runs} run(s), ${c.users} user(s), ${c.known_issues} known issue(s)`}>
              <Link to={`/incidents?q=${encodeURIComponent(`${b} ${t}`)}`}>{c.runs}</Link></td>);
        })}</tr>))}</tbody>
    </table></div>
  </>);
}

function SharedCode({ rows }: { rows: Shared[] }) {
  if (!rows.length) return <Empty title="No failure went through the same shared Genie code in several bots or tasks.">
    Shared code namespaces are set under Grouped by known issue → Grouping settings.</Empty>;
  return (
    <div className="table-wrap"><table className="t">
      <thead><tr><th>Shared method</th><th>Bots</th><th>Tasks</th><th>Runs</th><th>Users</th><th>Errors</th><th>Known issues</th></tr></thead>
      <tbody>{rows.map((s) => (
        <tr key={s.frame}><td className="mono small">{s.frame}</td><td>{s.bots.join(", ")}</td><td>{s.task_count}</td><td>{s.runs}</td>
          <td>{s.users}</td><td className="small">{s.errors.join(", ")}</td>
          <td>{s.known_issues.map((k) => <div key={k.id}><KiRef k={k} /></div>)}</td></tr>))}</tbody>
    </table>
    <p className="muted small">One fix in this shared method may fix every bot listed. Tell the Genie developers once.</p></div>);
}

function Bursts({ rows }: { rows: Burst[] }) {
  if (!rows.length) return <Empty title="No burst of external failures outside a declared outage." />;
  return (<>
    <p className="muted small">External-system failures of several bots (or 3+ users) within {30} minutes that are not in a declared outage. If a system was down, declare the outage – later runs then get "system down" and no ticket.</p>
    <div className="table-wrap"><table className="t">
      <thead><tr><th>Error</th><th>Bots</th><th>Users</th><th>Runs</th><th>From – to</th><th /></tr></thead>
      <tbody>{rows.map((b) => (
        <tr key={b.signature + b.from}><td className="mono small">{b.label}</td><td>{b.bots.join(", ")}</td><td>{b.users}</td><td>{b.runs}</td>
          <td className="small">{when(b.from)} – {when(b.to)}</td>
          <td><Link to="/incidents/outages">Declare outage…</Link></td></tr>))}</tbody>
    </table></div>
  </>);
}

function Links({ rows }: { rows: Sug[] }) {
  const canEdit = useCan("admin");
  const qc = useQueryClient();
  const [note, setNote] = useState<Record<string, string>>({});
  const m = useMutation({ mutationFn: (v: { a: number; b: number; state: string; note: string }) => api.post("/correlation/links", v),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["correlation"] }) });
  if (!rows.length) return <Empty title="No known issues of different bots look related." />;
  return (<>
    <p className="muted small">Known issues of different bots with the same error or the same shared code. Your decision is a console note only: both tickets stay separate and nothing is written to Jira. Related issues are listed on each known issue page.</p>
    <ErrorBar error={m.error} />
    <div className="table-wrap"><table className="t">
      <thead><tr><th>Known issue</th><th>Known issue</th><th>Why</th><th>Decision</th></tr></thead>
      <tbody>{rows.map((s) => {
        const key = `${s.a.id}-${s.b.id}`;
        return (
          <tr key={key}><td><KiRef k={s.a} /><div className="small">{s.a.title}</div></td><td><KiRef k={s.b} /><div className="small">{s.b.title}</div></td>
            <td><Badge appearance="tint" color={s.strength === "high" ? "brand" : "informative"} size="small">{s.strength}</Badge> <span className="small">{s.why}</span></td>
            <td>{s.decision ? (<><Badge appearance="filled" color={s.decision === "related" ? "success" : "subtle"}>{s.decision === "related" ? "Same root cause" : "Not related"}</Badge>
                <div className="muted small">{s.decided_by}{s.note ? ` – ${s.note}` : ""}</div>
                {canEdit && <Button size="small" appearance="subtle" onClick={() => m.mutate({ a: s.a.id, b: s.b.id, state: "clear", note: "" })}>Undo</Button>}</>)
              : canEdit ? (<div className="row">
                <Input size="small" placeholder="Note (optional)" value={note[key] ?? ""} onChange={(_, x) => setNote({ ...note, [key]: x.value })} />
                <Button size="small" appearance="primary" onClick={() => m.mutate({ a: s.a.id, b: s.b.id, state: "related", note: note[key] ?? "" })}>Same root cause</Button>
                <Button size="small" onClick={() => m.mutate({ a: s.a.id, b: s.b.id, state: "unrelated", note: note[key] ?? "" })}>Not related</Button></div>)
              : <span className="muted">waiting for L2</span>}</td></tr>);
      })}</tbody>
    </table></div>
  </>);
}

function Timeline({ rows }: { rows: Ki[] }) {
  if (!rows.length) return <Empty title="No known issues behind errors seen in several places." />;
  return (
    <ol className="timeline">{rows.map((k) => (
      <li key={k.id}><span className="small muted">{when(k.created)}</span> <KiRef k={k} /> {k.title}
        {" "}<Badge appearance="outline" size="small">{k.status}</Badge>{k.resolved && <span className="small muted"> · fixed {when(k.resolved)}</span>}</li>))}</ol>);
}
