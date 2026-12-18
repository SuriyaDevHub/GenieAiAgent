import { useEffect, useState } from "react";
import { StageBadge } from "./StageBadge";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { Badge, Button, Dropdown, Field, Input, Option, Tab, TabList } from "@fluentui/react-components";
import { api, ConsoleSummary, IncidentSummary, StatusBucket } from "../api/client";
import IncidentDetail from "./IncidentDetail";
import { SectionHeader } from "./Section";
import { answeredColor, CATEGORY, RERUN, SOURCE } from "./catalog";
import { BotTaskPicker, Empty, ErrorBar } from "./common";

const PAGE = 25;

const BUCKETS: { k: StatusBucket; label: string; help: string }[] = [
  { k: "open", label: "Open", help: "Answer not checked by L2 yet, advice that did not work, or a ticket to raise / being worked on." },
  { k: "waiting", label: "Waiting", help: "L2 has decided; the user's next run of the task will confirm the fix (up to 2 days)." },
  { k: "resolved", label: "Resolved", help: "The rerun succeeded – the advice worked." },
  { k: "closed", label: "Closed", help: "No rerun within 2 days, or closed by hand (duplicates, test runs)." },
  { k: "all", label: "All", help: "Every incident, whatever its status." },
];
const EMPTY: Record<StatusBucket, { title: string; text: string }> = {
  all: { title: "No incidents yet", text: "Process bot logs under Log intake → Fetch logs, or try one under Log intake → Try a log." },
  open: { title: "Nothing needs anyone right now", text: "New failures appear here until L2 has checked the answer." },
  waiting: { title: "No incidents waiting for a rerun", text: "After an L2 decision, incidents wait here for the user's next run." },
  resolved: { title: "Nothing resolved yet", text: "An incident is resolved when the user's rerun succeeds." },
  closed: { title: "Nothing closed", text: "Incidents close after 2 days without a rerun, or when closed by hand." },
};

const SORTS = { newest: "Newest first", oldest: "Oldest first" } as const;
const ago = (iso: string) => {
  const m = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  return m < 60 ? `${Math.max(m, 0)} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} d ago`;
};

/** Incidents workspace: KPI strip, the list on the left and the selected incident on the right (one column on small screens). */
// incident number (123, #123, INC-123), known issue (KI-12) or Jira key: look in every status, not only the selected tab
const EXACT_REF = /^(?:(?:#|INC[-\s]?)?\d+|KI[-\s]?\d+|[A-Z][A-Z0-9_]+-\d+)$/i;

export default function Incidents() {
  const { id } = useParams();
  const [sp] = useSearchParams(); // e.g. from Fetch logs → "Incidents →" or the top-bar search
  const [category, setCategory] = useState(sp.get("category") ?? "");
  const [origin, setOrigin] = useState(sp.get("origin") ?? "");
  const [bot, setBot] = useState(sp.get("bot") ?? "");
  const [task, setTask] = useState(sp.get("task") ?? "");
  const knownIssue = sp.get("known_issue") ?? "";
  const [status, setStatus] = useState<StatusBucket>((sp.get("status") as StatusBucket) ?? "open");
  const [sort, setSort] = useState<keyof typeof SORTS>("newest");
  const [q, setQ] = useState(sp.get("q") ?? "");
  const [moreFilters, setMoreFilters] = useState(!!(category || origin || bot || task));
  const spQ = sp.get("q") ?? "";
  useEffect(() => { setQ(spQ); setOffset(0); if (spQ) setStatus("all"); }, [spQ]);
  const [offset, setOffset] = useState(0);
  const params = new URLSearchParams({ q, offset: String(offset), limit: String(PAGE), sort });
  if (category) params.set("category", category);
  if (origin) params.set("origin", origin);
  if (bot) params.set("bot", bot);
  if (task) params.set("task", task);
  if (knownIssue) params.set("known_issue", knownIssue);
  if (status !== "all") params.set("status", status);
  const list = useQuery({
    queryKey: ["incidents", category, origin, bot, task, knownIssue, status, q, offset, sort],
    queryFn: () => api.get<{ total: number; counts: Record<StatusBucket, number>; items: IncidentSummary[] }>(`/incidents?${params}`),
    placeholderData: keepPreviousData,
    refetchInterval: 15000,
  });
  const total = list.data?.total ?? 0;
  const keep = sp.toString() ? `?${sp.toString()}` : "";

  return (
    <>
      <SectionHeader title="Incidents" purpose="Every failed bot run, its diagnosis and what happened next – one by one, or grouped by known issue."
        tabs={[{ path: "/incidents", label: "All incidents", min: "viewer" }, { path: "/incidents/known", label: "Grouped by known issue", min: "viewer" }]} />
      <KpiStrip />
      <div className={`workspace ${id ? "has-detail" : ""}`}>
        <section className="card list-pane" aria-label="Incident list">
          <TabList size="small" selectedValue={status} onTabSelect={(_, d) => { setStatus(d.value as StatusBucket); setOffset(0); }}>
            {BUCKETS.map((b) => (
              <Tab key={b.k} value={b.k} title={b.help}>{b.label}{list.data?.counts ? ` ${list.data.counts[b.k] ?? 0}` : ""}</Tab>
            ))}
          </TabList>
          <div className="list-tools">
            <Input size="small" placeholder="Incident #, KI-12, Jira key, run, error, rule…" value={q} onChange={(_, d) => { setQ(d.value); setOffset(0); if (EXACT_REF.test(d.value.trim())) setStatus("all"); }} style={{ flex: 1, minWidth: 140 }} />
            <Dropdown size="small" value={SORTS[sort]} selectedOptions={[sort]} onOptionSelect={(_, d) => setSort((d.optionValue as keyof typeof SORTS) ?? "newest")} style={{ minWidth: 130 }}>
              {Object.entries(SORTS).map(([k, v]) => <Option key={k} value={k}>{v}</Option>)}
            </Dropdown>
            <Button size="small" appearance={moreFilters ? "primary" : "secondary"} onClick={() => setMoreFilters(!moreFilters)}>Filters</Button>
          </div>
          {moreFilters && (
            <div className="list-tools wrap">
              <Dropdown size="small" placeholder="All categories" value={category ? CATEGORY[category as keyof typeof CATEGORY].label : "All categories"}
                        selectedOptions={[category]} onOptionSelect={(_, d) => { setCategory(d.optionValue ?? ""); setOffset(0); }}>
                <Option value="">All categories</Option>
                {Object.entries(CATEGORY).map(([k, v]) => <Option key={k} value={k}>{v.label}</Option>)}
              </Dropdown>
              <Dropdown size="small" value={{ "": "All origins", guard: "GenieGuard", log_fallback: "Log folder", replay: "Replay" }[origin]}
                        selectedOptions={[origin]} onOptionSelect={(_, d) => { setOrigin(d.optionValue ?? ""); setOffset(0); }}>
                <Option value="">All origins</Option><Option value="guard">GenieGuard</Option>
                <Option value="log_fallback">Log folder</Option><Option value="replay">Replay</Option>
              </Dropdown>
              <BotTaskPicker bot={bot} task={task} onChange={(b, t) => { setBot(b); setTask(t); setOffset(0); }} />
            </div>
          )}
          <p className="muted small">{BUCKETS.find((b) => b.k === status)?.help}
            {knownIssue && <> · only KI-{knownIssue} (<Link to="/incidents">clear</Link>)</>}</p>
          <ErrorBar error={list.error} />
          <ul className="inc-list">
            {list.data?.items.map((i) => {
              const answer = i.answered_by ?? SOURCE[i.source] ?? i.source;
              return (
                <li key={i.id}>
                  <Link to={`/incidents/${i.id}${keep}`} className={String(i.id) === id ? "sel" : ""} aria-current={String(i.id) === id ? "true" : undefined}>
                    <div className="inc-top"><span className="inc-id">#{i.id}</span>
                      <span className={`sev sev-${CATEGORY[i.category].color}`}>{CATEGORY[i.category].label}</span>
                      <span className="muted small" title={new Date(i.created_at).toLocaleString()}>{ago(i.created_at)}</span></div>
                    <div className="inc-title">{i.title || i.exception_type || "Failed run"}</div>
                    <div className="inc-meta muted small">{i.bot || "–"}{i.task ? ` · ${i.task}` : ""}
                      {i.user_id && i.user_id !== "hidden" ? <> · <span className="mono">{i.user_id}</span></> : ""}</div>
                    <div className="inc-chips">
                      <StageBadge state={i.state} reviewed={!!i.review_verdict} kiJira={i.known_issue?.jira_key} />
                      <Badge size="small" appearance="outline" color={answeredColor(answer)}>{answer}</Badge>
                      {i.simulated ? <Badge size="small" appearance="tint" color="subtle" title="Made by the GenieGuard simulator">Simulated</Badge> : null}
                      {i.known_issue_id ? <Badge size="small" appearance="outline" color="important">KI-{i.known_issue_id}{i.known_issue?.jira_key ? ` · ${i.known_issue.jira_key}` : ""}</Badge> : null}
                    </div>
                  </Link>
                </li>
              );
            })}
          </ul>
          {list.data && !list.data.items.length && (q.trim()
            ? <Empty title={`No incident matches “${q.trim()}”`}>Searched: incident number (123, #123, INC-123), known issue (KI-12), Jira key
                (own ticket, known issue's and earlier tickets), run ID, error, exception type, rule, user ID (L2 and managers) – in the status selected above (try “All”).</Empty>
            : <Empty title={EMPTY[status].title}>{EMPTY[status].text}</Empty>)}
          <div className="row pager">
            <Button size="small" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button>
            <span className="muted small">{total ? `${offset + 1}–${Math.min(offset + PAGE, total)} of ${total}` : ""}</span>
            <Button size="small" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
          </div>
        </section>
        <section className="detail-pane" aria-label="Selected incident">
          {id ? <IncidentDetail id={id} backTo={`/incidents${keep}`} />
            : <div className="card empty-detail"><Empty title="Select an incident">Pick one on the left to see its diagnosis, evidence and what to do next.</Empty></div>}
        </section>
      </div>
    </>
  );
}

/** Open, needs triage, in progress, resolved in 24 h, average time to resolve – one call (/console/summary). */
export function KpiStrip() {
  const q = useQuery({ queryKey: ["console-summary"], queryFn: () => api.get<ConsoleSummary>("/console/summary"), refetchInterval: 30000 });
  const k = q.data?.kpis;
  const items: { l: string; v: string | number; to: string; tone: string; hint: string }[] = [
    { l: "Open incidents", v: k?.open ?? "–", to: "/incidents?status=open", tone: "blue", hint: "Need someone: an answer to check, advice that failed, or a ticket" },
    { l: "Needs triage", v: k?.needs_triage ?? "–", to: "/incidents/review", tone: "amber", hint: "Answers L2 has not checked yet" },
    { l: "In progress", v: k?.in_progress ?? "–", to: "/incidents?status=waiting", tone: "violet", hint: "Waiting for the user's rerun, or a ticket L2 is working on" },
    { l: "Resolved (24 h)", v: k?.resolved_24h ?? "–", to: "/incidents?status=resolved", tone: "green", hint: "The user's rerun succeeded" },
    { l: "Avg time to resolve", v: k?.avg_hours_to_resolve == null ? "–" : k.avg_hours_to_resolve < 1 ? `${Math.round(k.avg_hours_to_resolve * 60)} min` : `${k.avg_hours_to_resolve} h`,
      to: "/home", tone: "grey", hint: "From the failure to a successful rerun, last 30 days" },
  ];
  return (
    <div className="kpi-strip">
      {items.map((x) => (
        <Link key={x.l} to={x.to} className={`kpi-tile ${x.tone}`} title={x.hint}><span className="l">{x.l}</span><span className="v">{x.v}</span></Link>
      ))}
    </div>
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
