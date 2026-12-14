import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { Badge, Button, Dropdown, Field, Input, Option, Tab, TabList } from "@fluentui/react-components";
import { api, IncidentSummary, StatusBucket } from "../api/client";
import { answeredColor, CATEGORY, RERUN, SOURCE, STATE } from "./catalog";
import { BotTaskPicker, Empty, ErrorBar, JiraLink } from "./common";

const PAGE = 25;

const BUCKETS: { k: StatusBucket; label: string; help: string }[] = [
  { k: "all", label: "All", help: "Every incident, whatever its status." },
  { k: "open", label: "Needs someone", help: "Answer not checked by L2 yet, advice that did not work, or a ticket to raise / being worked on." },
  { k: "waiting", label: "Waiting for rerun", help: "L2 has decided; the user's next run of the task will confirm the fix (up to 2 days)." },
  { k: "resolved", label: "Resolved", help: "The rerun succeeded – the advice worked." },
  { k: "closed", label: "Closed", help: "No rerun within 2 days, or closed by hand (duplicates, test runs)." },
];
const EMPTY: Record<StatusBucket, { title: string; text: string }> = {
  all: { title: "No incidents yet", text: "Process bot logs under Log intake → Fetch logs, or try one under Log intake → Try a log." },
  open: { title: "Nothing needs anyone right now", text: "New failures appear here until L2 has checked the answer." },
  waiting: { title: "No incidents waiting for a rerun", text: "After an L2 decision, incidents wait here for the user's next run." },
  resolved: { title: "Nothing resolved yet", text: "An incident is resolved when the user's rerun succeeds." },
  closed: { title: "Nothing closed", text: "Incidents close after 2 days without a rerun, or when closed by hand." },
};

export default function Incidents() {
  const [sp] = useSearchParams(); // e.g. from Fetch logs → "Incidents →"
  const [category, setCategory] = useState(sp.get("category") ?? "");
  const [origin, setOrigin] = useState(sp.get("origin") ?? "");
  const [bot, setBot] = useState(sp.get("bot") ?? "");
  const [task, setTask] = useState(sp.get("task") ?? "");
  const knownIssue = sp.get("known_issue") ?? "";
  const [status, setStatus] = useState<StatusBucket>((sp.get("status") as StatusBucket) ?? "all");
  const [q, setQ] = useState(sp.get("q") ?? "");
  const spQ = sp.get("q") ?? "";
  useEffect(() => { setQ(spQ); setOffset(0); }, [spQ]); // "all incidents of this user" links
  const [offset, setOffset] = useState(0);
  const params = new URLSearchParams({ q, offset: String(offset), limit: String(PAGE) });
  if (category) params.set("category", category);
  if (origin) params.set("origin", origin);
  if (bot) params.set("bot", bot);
  if (task) params.set("task", task);
  if (knownIssue) params.set("known_issue", knownIssue);
  if (status !== "all") params.set("status", status);
  const list = useQuery({
    queryKey: ["incidents", category, origin, bot, task, knownIssue, status, q, offset],
    queryFn: () => api.get<{ total: number; counts: Record<StatusBucket, number>; items: IncidentSummary[] }>(`/incidents?${params}`),
    placeholderData: keepPreviousData,
    refetchInterval: 15000,
  });
  const total = list.data?.total ?? 0;

  return (
    <>
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Incidents</h2>
        <p className="muted" style={{ marginTop: -8 }}>Every failed run, newest first. Nothing disappears: use the status tabs to see what still needs someone.</p>
        <TabList selectedValue={status} onTabSelect={(_, d) => { setStatus(d.value as StatusBucket); setOffset(0); }}>
          {BUCKETS.map((b) => (
            <Tab key={b.k} value={b.k} title={b.help}>{b.label}{list.data?.counts ? ` (${list.data.counts[b.k] ?? 0})` : ""}</Tab>
          ))}
        </TabList>
        <p className="muted">{BUCKETS.find((b) => b.k === status)?.help}</p>
        <div className="row">
          <Input placeholder="Search run, user ID, exception, rule" value={q} onChange={(_, d) => { setQ(d.value); setOffset(0); }} />
          <Dropdown placeholder="All categories" value={category ? CATEGORY[category as keyof typeof CATEGORY].label : "All categories"}
                    selectedOptions={[category]} onOptionSelect={(_, d) => { setCategory(d.optionValue ?? ""); setOffset(0); }}>
            <Option value="">All categories</Option>
            {Object.entries(CATEGORY).map(([k, v]) => <Option key={k} value={k}>{v.label}</Option>)}
          </Dropdown>
          <Dropdown value={{ "": "All origins", guard: "GenieGuard", log_fallback: "Log folder", replay: "Replay" }[origin]}
                    selectedOptions={[origin]} onOptionSelect={(_, d) => { setOrigin(d.optionValue ?? ""); setOffset(0); }}>
            <Option value="">All origins</Option><Option value="guard">GenieGuard</Option>
            <Option value="log_fallback">Log folder</Option><Option value="replay">Replay</Option>
          </Dropdown>
          <BotTaskPicker bot={bot} task={task} onChange={(b, t) => { setBot(b); setTask(t); setOffset(0); }} />
          {knownIssue && <Badge appearance="outline">only KI-{knownIssue} · <Link to="/incidents">clear</Link></Badge>}
          <span className="muted">{total} incidents</span>
        </div>
        <ErrorBar error={list.error} />
        <table className="t" style={{ marginTop: 12 }}>
          <thead><tr><th>#</th><th>When</th><th>Bot / task</th><th>User</th><th>Status</th><th>Category</th><th>Answered by</th><th>Title</th><th>Known issue</th><th>Ticket</th><th>Tokens</th></tr></thead>
          <tbody>
            {list.data?.items.map((i) => (
              <tr key={i.id}>
                <td><Link to={`/incidents/${i.id}`}>{i.id}</Link></td>
                <td>{new Date(i.created_at).toLocaleString()}<div className="muted">{i.origin}{i.mode ? ` · ${i.mode}` : ""}</div></td>
                <td>{i.bot || "–"}{i.task && <div className="muted">{i.task}</div>}</td>
                <td className="mono" style={{ whiteSpace: "nowrap" }}>{i.user_id === "hidden" ? <span className="muted">hidden</span>
                  : i.user_id ? <Link to={`/incidents?q=${encodeURIComponent(i.user_id)}`} title="All incidents of this user">{i.user_id}</Link> : "–"}</td>
                <td><Badge appearance="tint" color={STATE[i.state]?.color ?? "subtle"}>{STATE[i.state]?.label ?? i.state}</Badge>
                  {i.review_verdict && <div className="muted">L2: {i.review_verdict}</div>}</td>
                <td><Badge color={CATEGORY[i.category].color} style={{ whiteSpace: "nowrap" }}>{CATEGORY[i.category].label}</Badge></td>
                <td><Badge appearance="tint" color={answeredColor(i.answered_by ?? SOURCE[i.source] ?? i.source)}>
                  {i.answered_by ?? SOURCE[i.source] ?? i.source}</Badge>{i.rule_id && <div className="muted mono">{i.rule_id}</div>}</td>
                <td><Link to={`/incidents/${i.id}`}>{i.title}</Link><div className="muted mono">{i.exception_type}</div></td>
                <td>{i.known_issue_id ? <Link to={`/incidents/known/${i.known_issue_id}`}>KI-{i.known_issue_id}</Link> : "–"}
                  {i.known_issue?.jira_key && <div><JiraLink k={i.known_issue.jira_key} /></div>}</td>
                <td>{i.ticket.recommended ? <Badge color="danger" appearance="outline">L2</Badge> : "–"}
                  <div className="muted">rerun: {RERUN[i.rerun.mode ?? "none"] ?? i.rerun.mode}</div></td>
                <td>{i.tokens || "0"}{i.cost_usd ? <div className="muted">${i.cost_usd.toFixed(4)}</div> : null}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {list.data && !list.data.items.length && (
          <Empty title={EMPTY[status].title}>{EMPTY[status].text}</Empty>
        )}
        <div className="row" style={{ marginTop: 8 }}>
          <Button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button>
          <span className="muted">{total ? `${offset + 1}–${Math.min(offset + PAGE, total)} of ${total}` : ""}</span>
          <Button disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
        </div>
      </div>
    </>
  );
}

interface ReplayResult { file: string; incident_id?: number; category?: keyof typeof CATEGORY; source?: string;
                         rule_id?: string; title?: string; tokens?: number; cost_usd?: number; rerun?: string; error?: string }

export function Replay({ onDone }: { onDone: () => void }) {
  const [files, setFiles] = useState<FileList | null>(null);
  const [bot, setBot] = useState("");
  const [task, setTask] = useState("");
  const [mode, setMode] = useState("attended");
  const run = useMutation({
    mutationFn: () => {
      const fd = new FormData();
      Array.from(files ?? []).forEach((f) => fd.append("files", f));
      fd.append("bot", bot);
      fd.append("task", task);
      fd.append("mode", mode);
      return api.post<{ results: ReplayResult[] }>("/incidents/replay", fd);
    },
    onSuccess: onDone,
  });
  const res = run.data?.results ?? [];
  const tokens = res.reduce((a, r) => a + (r.tokens ?? 0), 0);
  const cost = res.reduce((a, r) => a + (r.cost_usd ?? 0), 0);
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>Replay logs</h3>
      <p className="muted">
        Run past or sample bot logs through the full triage to check rules, similar tickets and AI answers before going live.
        Replays never write a status file, open an outage or notify anyone. Up to 50 files at a time.
      </p>
      <div className="row">
        <input type="file" multiple accept=".log,.txt" onChange={(e) => setFiles(e.target.files)} />
        <BotTaskPicker bot={bot} task={task} allLabel="No" onChange={(b, t) => { setBot(b); setTask(t); }} />
        <Field label="Run mode">
          <Dropdown value={mode} selectedOptions={[mode]} onOptionSelect={(_, d) => setMode(d.optionValue ?? "attended")}>
            <Option value="attended">attended</Option><Option value="unattended">unattended</Option>
          </Dropdown>
        </Field>
        <Button appearance="primary" disabled={!files?.length || run.isPending} onClick={() => run.mutate()}>
          {run.isPending ? "Running…" : `Replay ${files?.length ?? 0} file(s)`}
        </Button>
      </div>
      <ErrorBar error={run.error} />
      {res.length > 0 && (
        <>
          <p className="muted">{res.length} logs · {tokens} tokens · ${cost.toFixed(4)}</p>
          <table className="t">
            <thead><tr><th>File</th><th>Category</th><th>Answer</th><th>Title</th><th>Rerun</th><th>Tokens</th></tr></thead>
            <tbody>
              {res.map((r, i) => (
                <tr key={i}>
                  <td>{r.incident_id ? <Link to={`/incidents/${r.incident_id}`}>{r.file}</Link> : r.file}</td>
                  {r.error ? <td colSpan={5} style={{ color: "#b10e1c" }}>{r.error}</td> : (
                    <>
                      <td><Badge color={CATEGORY[r.category!].color}>{CATEGORY[r.category!].label}</Badge></td>
                      <td>{SOURCE[r.source!] ?? r.source} {r.rule_id && <span className="mono muted">{r.rule_id}</span>}</td>
                      <td>{r.title}</td><td>{RERUN[r.rerun ?? "none"]}</td><td>{r.tokens}</td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}
