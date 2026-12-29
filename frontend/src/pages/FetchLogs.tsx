import { fmt } from "../time";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Field, Input, Radio, RadioGroup, MessageBar, MessageBarBody, ProgressBar, Tooltip } from "@fluentui/react-components";
import { useCan } from "../api/auth";
import { api } from "../api/client";
import { CATEGORY, SOURCE } from "./catalog";
import { BotTaskPicker, ErrorBar, Kpi } from "./common";

interface TaskScan { bot: string; task: string; found: number; new: number; processed: number; no_error: number; data_warnings?: number; failed: number; enabled: boolean }
interface Scan {
  date_from: string; date_to: string; mode: "range" | "recent"; folders: number; unmatched: number; tasks: TaskScan[];
  totals: { found: number; new: number; processed: number; no_error: number; data_warnings?: number; failed: number };
  diagnostics?: { prefix: string; folders_checked: string[]; folders_total: number; files_listed: number; outside_dates: number;
                 unmatched_examples: string[]; top_level_folders: string[]; flat_listing?: boolean; raw_key_examples?: string[];
                 store?: { type: string; bucket: string; key_prefix: string; endpoint: string } };
  estimate: { new_logs: number; max_ai_calls: number; max_tokens: number; max_cost_usd: number; note: string }; limit: number;
}
interface JobTask { bot: string; task: string; queued: number; processed: number; no_error: number; failed: number;
                    categories: Record<string, number>; sources: Record<string, number>; tokens: number; cost_usd: number; incident_ids: number[] }
interface Job { state: "idle" | "running" | "finished" | "failed"; started_at?: string; finished_at?: string | null; actor?: string;
                date_from?: string; date_to?: string; total?: number; done?: number; remaining_after?: number; error?: string | null;
                tasks: JobTask[]; totals: { processed?: number; no_error?: number; failed?: number; tokens?: number; cost_usd: number } }
interface FetchConfig { env: string; mode: "range" | "recent"; date_from: string; date_to: string; days: number; auto_process: boolean;
                        limit: number; log_bucket_set: boolean; prefix: string; pattern: string; job: Job;
                        sim_allowed?: boolean; sim_prefix?: string; wrapper_prefix?: string; wrapper_sim_prefix?: string }
type Source = "real" | "sim" | "wrapper" | "wrapper_sim";
interface Intake { enabled: boolean; backend: string; bucket: string; prefix: string; interval_s: number; running: boolean;
                   last_poll: string | null; last_error: string | null; counts: Record<string, number>;
                   recent_failures: { key: string; attempts: number; error: string; at: string }[] }

const incidentsLink = (bot: string, task: string) =>
  `/incidents?${new URLSearchParams({ bot, task, origin: "log_fallback" })}`;

export default function FetchLogs() {
  const qc = useQueryClient();
  const cfg = useQuery({ queryKey: ["fetch-config"], queryFn: () => api.get<FetchConfig>("/intake/fetch/config") });
  const [from, setFrom] = useState(""), [to, setTo] = useState("");
  const [bot, setBot] = useState(""), [task, setTask] = useState("");
  const [source, setSource] = useState<Source>("real");
  const canManage = useCan("manager");
  const [wp, setWp] = useState("");
  useEffect(() => { if (cfg.data?.wrapper_prefix && !wp) setWp(cfg.data.wrapper_prefix); }, [cfg.data, wp]);
  const savePrefix = useMutation({ mutationFn: () => api.put<{ wrapper_prefix: string }>("/intake/fetch/wrapper-prefix", { prefix: wp }),
                                   onSuccess: () => qc.invalidateQueries({ queryKey: ["fetch-config"] }) });
  const wrapper = source === "wrapper" || source === "wrapper_sim";
  useEffect(() => { if (cfg.data && !from) { setFrom(cfg.data.date_from); setTo(cfg.data.date_to); } }, [cfg.data, from]);
  const body = (b = bot, t = task, limit = 0, recheck = false) =>
    ({ date_from: from || null, date_to: to || null, bot: b || null, task: t || null, limit, recheck_no_error: recheck, source });

  const scan = useMutation({ mutationFn: () => api.post<Scan>("/intake/fetch/scan", body()) });
  const job = useQuery({
    queryKey: ["fetch-job"], queryFn: () => api.get<Job>("/intake/fetch/job"),
    refetchInterval: (q) => (q.state.data?.state === "running" ? 1500 : false),
  });
  const process = useMutation({
    mutationFn: (a: { bot: string; task: string; recheck?: boolean }) =>
      api.post<Job>("/intake/fetch/process", body(a.bot, a.task, cfg.data?.limit ?? 0, a.recheck)),
    onSuccess: (j) => qc.setQueryData(["fetch-job"], j),
  });
  const running = job.data?.state === "running";
  useEffect(() => { // refresh the counts when a run ends
    if (job.data?.state === "finished" && scan.data) scan.mutate();
    qc.invalidateQueries({ queryKey: ["incidents"] });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job.data?.state]);

  const c = cfg.data, s = scan.data, j = job.data;
  return (
    <>
      <div className="card">
        <div className="card-head">
          <h2>1 · Find logs</h2>
          {c && <Badge appearance="tint" color={c.mode === "range" ? "brand" : "informative"}>
            {c.mode === "range" ? `${c.env.toUpperCase()} · test logs by date range` : `${c.env.toUpperCase()} · last ${c.days} day(s)`}</Badge>}
        </div>
        <p className="muted">
          Reads the file names under <span className="mono">{
            { real: c?.prefix, sim: c?.sim_prefix, wrapper: c?.wrapper_prefix, wrapper_sim: c?.wrapper_sim_prefix }[source]}</span> only – no log content and no AI.
          {c?.mode === "range"
            ? " Pick the dates the Genie team ran the error scenarios."
            : " Pilot / production looks at the most recent logs; older logs are not re-processed."}
          {c?.auto_process ? " New logs are also processed automatically by the poller." : " Logs are processed only when you click Process."}
        </p>
        <Field label="Which logs">
          <RadioGroup layout="horizontal" value={source}
                      onChange={(_, d) => { setSource(d.value as Source); scan.reset(); }}>
            <Radio value="real" label="Bot logs" />
            <Radio value="wrapper" label={`Genie wrapper logs (${c?.wrapper_prefix ?? "Wrapper_logs/"})`} />
            {c?.sim_allowed && <Radio value="sim" label={`Simulator bot logs (${c.sim_prefix ?? "BOT_LOG/IM_SIM/"})`} />}
            {c?.sim_allowed && <Radio value="wrapper_sim" label={`Simulator wrapper logs (${c.wrapper_sim_prefix ?? "Wrapper_logs_SIM/"})`} />}
          </RadioGroup>
        </Field>
        {wrapper && <MessageBar intent="info"><MessageBarBody>
          The Genie wrapper's own logs (one per bot launch, no task folder). File names are not reliable, so files are picked
          by their <b>last updated</b> time in S3 and the user is read from the log. Only logs with an <span className="mono">[ERROR]</span> become
          incidents (e.g. the bot download refused); a failure GenieGuard already reported is not counted twice.
        </MessageBarBody></MessageBar>}
        {source === "wrapper" && canManage && (
          <div className="row filters">
            <Field label="Wrapper log folder in the log bucket"><Input value={wp} onChange={(_, d) => setWp(d.value)} /></Field>
            <Button onClick={() => savePrefix.mutate()} disabled={savePrefix.isPending || !wp || wp === c?.wrapper_prefix}>Save folder</Button>
            {savePrefix.error && <ErrorBar error={savePrefix.error} />}
          </div>)}
        {(source === "sim" || source === "wrapper_sim") && <MessageBar intent="info"><MessageBarBody>
          Logs written by the GenieGuard simulator with <span className="mono">--mode botlog</span>. Incidents made from them are marked <b>Simulated</b>.
          Runs the simulator sends through the GenieGuard mailbox are picked up by <b>Poll now</b> below, not by this scan.
        </MessageBarBody></MessageBar>}
        <div className="row filters">
          {c?.mode === "range" ? (
            <>
              <Field label="From"><Input type="date" value={from} max={to || undefined} onChange={(_, d) => setFrom(d.value)} /></Field>
              <Field label="To"><Input type="date" value={to} min={from || undefined} onChange={(_, d) => setTo(d.value)} /></Field>
            </>
          ) : c && <Field label="Dates"><Input readOnly value={`${c.date_from} → ${c.date_to}`} /></Field>}
          <BotTaskPicker bot={bot} task={task} onChange={(b, t) => { setBot(b); setTask(t); }} />
          <Button appearance="primary" onClick={() => scan.mutate()} disabled={scan.isPending || !c}>
            {scan.isPending ? "Scanning…" : "Scan"}</Button>
        </div>
        {c && !c.log_bucket_set && <MessageBar intent="warning"><MessageBarBody>No log bucket is set (GENIE_S3_LOG_BUCKET or its passkey).</MessageBarBody></MessageBar>}
        <ErrorBar error={cfg.error || scan.error} />
      </div>

      {s && (
        <div className="card">
          <div className="card-head">
            <h2>2 · Logs found per task <span className="muted">({s.date_from} → {s.date_to})</span></h2>
            <Button appearance="primary" disabled={running || process.isPending || s.estimate.new_logs === 0}
                    onClick={() => process.mutate({ bot, task })}>
              Process {Math.min(s.estimate.new_logs, s.limit)} new log{s.estimate.new_logs === 1 ? "" : "s"}</Button>
          </div>
          <div className="kpis">
            <Kpi label="Logs found" value={s.totals.found} />
            <Kpi label="New – not processed yet" value={s.totals.new} />
            <Kpi label="Processed (incident created)" value={s.totals.processed} />
            <Kpi label="No error in the log" value={s.totals.no_error} />
            <Kpi label="…of which with data warnings" value={s.totals.data_warnings ?? 0} />
            <Kpi label="Failed to process" value={s.totals.failed} />
            <Kpi label="File name not recognised" value={s.unmatched} />
          </div>
          {s.estimate.new_logs > 0 && (
            <MessageBar intent="info" style={{ marginTop: 12 }}><MessageBarBody>
              Cost before you process: at most <b>{s.estimate.max_ai_calls}</b> AI call(s), about <b>{s.estimate.max_tokens.toLocaleString()}</b> tokens
              ≈ <b>${s.estimate.max_cost_usd.toFixed(3)}</b> – {s.estimate.note}. One click processes up to {s.limit} logs; the daily token cap still applies.
            </MessageBarBody></MessageBar>)}
          {s.tasks.length === 0 ? <NoLogs s={s} pattern={c?.pattern ?? ""} /> : (
            <table className="t" style={{ marginTop: 12 }}>
              <thead><tr><th>Bot</th><th>Task</th><th className="n">Found</th><th className="n">New</th><th className="n">Processed</th>
                <th className="n">No error</th><th className="n">Failed</th><th></th></tr></thead>
              <tbody>{s.tasks.map((t) => (
                <tr key={t.bot + t.task}>
                  <td>{t.bot}</td>
                  <td>{t.task || <i className="muted">{wrapper ? "Genie wrapper" : "no task folder"}</i>}{!t.enabled && <> <Badge size="small" color="subtle">switched off</Badge></>}</td>
                  <td className="n">{t.found}</td><td className="n"><b>{t.new}</b></td><td className="n">{t.processed}</td>
                  <td className="n">{t.no_error}{t.data_warnings ? <> <Link to="/incidents/data-warnings" title="Finished, but the input had problems"><Badge size="small" color="warning">{t.data_warnings} data</Badge></Link></> : null}</td>
                  <td className="n">{t.failed ? <span className="bad">{t.failed}</span> : 0}</td>
                  <td className="actions">
                    <Tooltip content={t.enabled ? "Process this task's new logs" : "Switched off in Bots & tasks"} relationship="label">
                      <Button size="small" disabled={!t.enabled || !t.new || running || process.isPending}
                              onClick={() => process.mutate({ bot: t.bot, task: t.task })}>Process</Button></Tooltip>
                    {t.no_error > 0 && (
                      <Tooltip content="Read the logs marked 'no error' again and diagnose any that do contain an error" relationship="label">
                        <Button size="small" appearance="subtle" disabled={!t.enabled || running || process.isPending}
                                onClick={() => process.mutate({ bot: t.bot, task: t.task, recheck: true })}>Re-check</Button></Tooltip>)}
                    {t.processed > 0 && <Link to={incidentsLink(t.bot, t.task)}>Incidents →</Link>}
                  </td>
                </tr>))}</tbody>
            </table>)}
          <ErrorBar error={process.error} />
        </div>
      )}

      {j && j.state !== "idle" && (
        <div className="card">
          <div className="card-head">
            <h2>3 · Results</h2>
            <Badge color={j.state === "running" ? "brand" : j.state === "finished" ? "success" : "danger"}>
              {j.state === "running" ? `processing ${j.done} / ${j.total}` : j.state === "finished" ? `finished – ${j.total} log(s)` : "stopped"}</Badge>
          </div>
          {j.state === "running" && <ProgressBar value={j.total ? (j.done ?? 0) / j.total : 0} />}
          <p className="muted">{j.date_from} → {j.date_to} · started {j.started_at ? fmt(j.started_at) : ""} by {j.actor}
            {j.remaining_after ? ` · ${j.remaining_after} more new log(s) left – click Process again` : ""}</p>
          {j.error && <ErrorBar error={j.error} />}
          <table className="t">
            <thead><tr><th>Bot / task</th><th className="n">Processed</th><th className="n">No error</th><th className="n">Failed</th>
              <th>Diagnosis</th><th>Answered by</th><th className="n">Tokens</th><th className="n">Cost</th><th></th></tr></thead>
            <tbody>{j.tasks.map((t) => (
              <tr key={t.bot + t.task}>
                <td>{t.bot}<div className="muted">{t.task || (wrapper ? "Genie wrapper" : "no task folder")}</div></td>
                <td className="n">{t.processed}{j.state === "running" && ` / ${t.queued}`}</td><td className="n">{t.no_error}</td>
                <td className="n">{t.failed ? <span className="bad">{t.failed}</span> : 0}</td>
                <td>{Object.entries(t.categories).map(([k, v]) => (
                  <Badge key={k} size="small" appearance="tint" color={CATEGORY[k as keyof typeof CATEGORY]?.color ?? "informative"} style={{ marginRight: 4 }}>
                    {CATEGORY[k as keyof typeof CATEGORY]?.label ?? k} ×{v}</Badge>))}</td>
                <td className="small">{Object.entries(t.sources).map(([k, v]) => `${SOURCE[k] ?? k} ×${v}`).join(" · ") || "–"}</td>
                <td className="n">{t.tokens.toLocaleString()}</td><td className="n">${t.cost_usd.toFixed(4)}</td>
                <td className="actions">{t.incident_ids.length > 0 && <Link to={incidentsLink(t.bot, t.task)}>Review →</Link>}</td>
              </tr>))}</tbody>
            <tfoot><tr><th>Total</th><th className="n">{j.totals.processed ?? 0}</th><th className="n">{j.totals.no_error ?? 0}</th>
              <th className="n">{j.totals.failed ?? 0}</th><th></th><th></th><th className="n">{(j.totals.tokens ?? 0).toLocaleString()}</th>
              <th className="n">${j.totals.cost_usd.toFixed(4)}</th><th></th></tr></tfoot>
          </table>
        </div>
      )}

      <Mailbox />
    </>
  );
}

/** GenieGuard uploads (incidents/incoming) – used once GenieGuard is on the user machines. */
function Mailbox() {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const intake = useQuery({ queryKey: ["intake"], queryFn: () => api.get<Intake>("/intake/status"), refetchInterval: open ? 10000 : false, enabled: open });
  const poll = useMutation({ mutationFn: () => api.post("/intake/poll"), onSuccess: () => qc.invalidateQueries() });
  const i = intake.data;
  return (
    <div className="card">
      <div className="card-head">
        <h2>GenieGuard mailbox <span className="muted">(not needed until GenieGuard is installed)</span></h2>
        <Button size="small" appearance="subtle" onClick={() => setOpen(!open)}>{open ? "Hide" : "Show"}</Button>
      </div>
      {open && i && (
        <>
          <div className="row">
            <Badge color={i.running ? "success" : "subtle"}>{i.running ? `polling every ${i.interval_s}s` : "background polling off"}</Badge>
            <span className="muted">{i.backend === "s3" ? (i.bucket ? "service bucket incidents/" : "no service bucket – skipped") : "local folder (dev)"}</span>
            <Button size="small" onClick={() => poll.mutate()} disabled={poll.isPending}>Poll now</Button>
          </div>
          <p className="muted">Last poll: {i.last_poll ? fmt(i.last_poll) : "never"}</p>
          {i.last_error && <ErrorBar error={i.last_error} />}
          {i.recent_failures.length > 0 && (
            <table className="t"><thead><tr><th>Item</th><th>Attempts</th><th>Error</th></tr></thead>
              <tbody>{i.recent_failures.map((f) => <tr key={f.key}><td className="mono">{f.key}</td><td>{f.attempts}</td><td>{f.error}</td></tr>)}</tbody></table>)}
        </>
      )}
      <ErrorBar error={intake.error || poll.error} />
    </div>
  );
}

/** Explains an empty scan: which folders were read, and why their files were not counted. */
function NoLogs({ s, pattern }: { s: Scan; pattern: string }) {
  const d = s.diagnostics;
  return (
    <MessageBar intent="warning" style={{ marginTop: 12 }}><MessageBarBody>
      <b>No logs counted for these dates.</b>
      {d && <ul style={{ margin: "6px 0 0 16px" }}>
        {d.store && <li>Listed in: {d.store.type} · bucket <span className="mono">{d.store.bucket || "(not set)"}</span>
          {d.store.key_prefix ? <> · extra key prefix <span className="mono">{d.store.key_prefix}</span> (logs are read from <span className="mono">{d.store.key_prefix}{d.prefix}</span> – the log bucket normally needs none)</> : ""}
          {d.store.endpoint ? <> · endpoint <span className="mono">{d.store.endpoint}</span></> : ""}</li>}
        <li>Folder read: <span className="mono">{d.prefix}</span> – sub-folders there: {d.top_level_folders.length
          ? <span className="mono">{d.top_level_folders.join(", ")}</span> : "none (check GENIE_INTAKE_LOG_PREFIX and the bucket)"}</li>
        {d.flat_listing && <li>This S3 endpoint returned no folder list, so every file under the folder was listed instead.</li>}
        <li>Month folders checked ({d.folders_total}): {d.folders_checked.length
          ? <span className="mono">{d.folders_checked.join(" · ")}</span> : "none matched the pattern"}</li>
        {d.raw_key_examples?.some((k) => k.includes("//")) && <li>Some keys have an empty folder (<span className="mono">//</span>) where the
          task name normally is – those logs are counted as "no task folder". If your S3 browser shows a task name there,
          <span className="mono"> list()</span> in connectors/storage.py is dropping it (docs/CONNECTORS.md).</li>}
        {!!d.raw_key_examples?.length && <li>Keys as S3 returned them: <span className="mono">{d.raw_key_examples.join(" · ")}</span></li>}
        <li>Log files in them: {d.files_listed}{d.outside_dates ? ` – ${d.outside_dates} dated outside ${s.date_from} → ${s.date_to}, widen the dates` : ""}</li>
        {s.unmatched > 0 && <li>{s.unmatched} file name(s) do not follow <span className="mono">{pattern}</span>, e.g. <span className="mono">{d.unmatched_examples.join(" · ")}</span></li>}
      </ul>}
    </MessageBarBody></MessageBar>
  );
}
