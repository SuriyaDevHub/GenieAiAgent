import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Dropdown, Field, Input, MessageBar, MessageBarBody, Option, Textarea } from "@fluentui/react-components";
import { api, CodeFinding, CodeFindingDetail, L2Suggestion } from "../api/client";
import { Empty, ErrorBar, JiraLink, Kpi, Masked } from "./common";

const ST: Record<CodeFinding["status"], { label: string; color: "warning" | "danger" | "success" | "subtle" | "informative" }> = {
  new: { label: "New", color: "warning" }, acknowledged: { label: "Acknowledged", color: "informative" },
  fixed: { label: "Fixed", color: "success" }, ignored: { label: "Ignored", color: "subtle" },
};
const when = (t: string) => new Date(t).toLocaleString();

type Kind = "code" | "data";
const KIND: Record<Kind, { title: string; base: string; prefix: string; badge: JSX.Element }> = {
  code: { title: "Code findings", base: "/incidents/code-findings", prefix: "CF",
    badge: <Badge appearance="tint" color="informative">For developers</Badge> },
  data: { title: "Data warnings", base: "/incidents/data-warnings", prefix: "DW",
    badge: <Badge appearance="tint" color="warning">Input data – bot continued</Badge> },
};

/** [WARNING] lines that did not stop the run. code = for developers; data = [WARNING] [DATA] input problems. L2 only. */
export default function CodeFindings({ kind = "code" }: { kind?: Kind }) {
  const { id } = useParams();
  return id ? <FindingPage id={Number(id)} kind={kind} /> : <FindingList kind={kind} />;
}

function FindingList({ kind }: { kind: Kind }) {
  const [status, setStatus] = useState("open");
  const K = KIND[kind];
  const q = useQuery({ queryKey: ["code-findings", kind, status], refetchInterval: 30000,
    queryFn: () => api.get<{ items: CodeFinding[]; counts: Record<string, number> }>(`/code-findings?status=${status}&kind=${kind}`) });
  const items = q.data?.items ?? [];
  const c = q.data?.counts ?? {};
  const label = { open: "Open (new + acknowledged)", new: "New", acknowledged: "Acknowledged", fixed: "Fixed", ignored: "Ignored", all: "All" } as Record<string, string>;
  return (
    <>
    <div className="card">
      <div className="row"><h2 style={{ margin: 0 }}>{K.title}</h2>{K.badge}</div>
      {kind === "code" ? (
        <p className="muted">
          Lines logged as <span className="mono">[WARN]</span> / <span className="mono">[WARNING]</span>: code issues that did not
          stop the bot run. They are never shown to users and never raise an incident. Each warning type per bot is one finding –
          note the cause and fix, raise one Jira ticket for the bot team, or ignore it. A cause and fix you save is used as an
          approved knowledge-base answer for users from the next index build.
        </p>
      ) : (
        <p className="muted">
          Lines logged as <span className="mono">[WARNING] [DATA]</span> (e.g. duplicate ISINs): problems in the user's input that
          the bot carried on with. The run is not an incident and the user is not emailed – if they come back about the output,
          you can tell them from here. If the run later failed, the incident shows these warnings as a likely cause. Guidance you
          save (e.g. "remove the duplicate ISINs and rerun") becomes an approved knowledge-base answer. Values such as ISINs are
          masked; only counts are kept.
        </p>
      )}
      <ErrorBar error={q.error} />
      <div className="row" style={{ margin: "12px 0" }}>
        <Kpi label="New" value={c.new ?? 0} /><Kpi label="Acknowledged" value={c.acknowledged ?? 0} />
        <Kpi label="Fixed" value={c.fixed ?? 0} /><Kpi label="Ignored" value={c.ignored ?? 0} />
        <Field label="Show">
          <Dropdown value={label[status]} selectedOptions={[status]} onOptionSelect={(_, d) => setStatus(d.optionValue ?? "open")}>
            {Object.entries(label).map(([v, l]) => <Option key={v} value={v}>{l}</Option>)}
          </Dropdown>
        </Field>
      </div>
      <table className="t">
        <thead><tr><th>#</th><th>Status</th><th>Bot / tasks</th><th>Warning</th><th>Times</th><th>Runs</th><th>Users</th>{kind === "code" && <th>Jira</th>}<th>Last seen</th></tr></thead>
        <tbody>{items.map((f) => (
          <tr key={f.id}>
            <td><Link to={`${K.base}/${f.id}`}>{K.prefix}-{f.id}</Link></td>
            <td><Badge color={ST[f.status].color}>{ST[f.status].label}</Badge>{f.in_kb && <div><Badge appearance="outline" color="success">in KB</Badge></div>}</td>
            <td>{f.bot}<div className="muted">{f.tasks.join(", ") || "–"}</div></td>
            <td className="mono"><Link to={`${K.base}/${f.id}`}><Masked text={f.message} /></Link></td>
            <td>{f.occurrences}</td><td>{f.runs}</td><td>{f.users}</td>
            {kind === "code" && <td><JiraLink k={f.jira_key} /></td>}<td>{when(f.last_seen)}</td>
          </tr>))}
        </tbody>
      </table>
      {!items.length && q.data && <Empty title={`No ${K.title.toLowerCase()} here`}>
        {kind === "code" ? "Runs that log [WARN] lines appear here automatically." : "Runs that log [WARNING] [DATA] lines appear here automatically."}
      </Empty>}
    </div>
    {kind === "data" && <Keywords />}
    </>
  );
}

function Keywords() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["dw-keywords"], queryFn: () => api.get<{ keywords: string[]; defaults: string[] }>("/data-warnings/keywords") });
  const [text, setText] = useState<string | null>(null);
  const save = useMutation({ mutationFn: (k: string[]) => api.post("/data-warnings/keywords", { keywords: k }),
    onSuccess: () => { setText(null); qc.invalidateQueries({ queryKey: ["dw-keywords"] }); } });
  const v = text ?? (q.data?.keywords ?? []).join("\n");
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>Keywords for older logs</h3>
      <p className="muted small">Logs written before the Genie team added the <span className="mono">[DATA]</span> tag: a <span className="mono">[WARNING]</span> line
        containing one of these words is treated as a data warning, not a code finding. One per line; applies to logs processed from now on.</p>
      <ErrorBar error={q.error ?? save.error} />
      <Field label="Keywords"><Textarea rows={6} value={v} onChange={(_, d) => setText(d.value)} /></Field>
      <div className="row" style={{ marginTop: 8 }}>
        <Button appearance="primary" disabled={text === null || save.isPending} onClick={() => save.mutate(v.split("\n").map((x) => x.trim()).filter(Boolean))}>Save keywords</Button>
        <Button onClick={() => setText((q.data?.defaults ?? []).join("\n"))}>Reset to defaults</Button>
      </div>
    </div>
  );
}

function FindingPage({ id, kind }: { id: number; kind: Kind }) {
  const K = KIND[kind];
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["code-finding", id], queryFn: () => api.get<CodeFindingDetail>(`/code-findings/${id}`) });
  const [draft, setDraft] = useState<{ l2_cause: string; l2_fix: string; fixed_in: string; jira_key: string } | null>(null);
  const done = () => { setDraft(null); qc.invalidateQueries({ queryKey: ["code-finding", id] }); qc.invalidateQueries({ queryKey: ["code-findings"] }); };
  const save = useMutation({ mutationFn: (b: object) => api.post<CodeFindingDetail>(`/code-findings/${id}`, b), onSuccess: done });
  const jira = useMutation({ mutationFn: () => api.post<CodeFindingDetail>(`/code-findings/${id}/jira`), onSuccess: done });
  const ask = useMutation({ mutationFn: (force: boolean) => api.post<L2Suggestion>(`/code-findings/${id}/ai-suggestion${force ? "?force=true" : ""}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["code-finding", id] }) });
  const f = q.data;
  if (q.error) return <ErrorBar error={q.error} />;
  if (!f) return null;
  const v = draft ?? { l2_cause: f.l2_cause, l2_fix: f.l2_fix, fixed_in: f.fixed_in, jira_key: f.jira_key };
  return (
    <>
      <div className="row" style={{ marginBottom: 8 }}><Link to={K.base}>← {K.title}</Link></div>
      <div className="card">
        <div className="row">
          <h2 style={{ margin: 0 }}>{K.prefix}-{f.id} · {f.bot}</h2>{K.badge}
          <Badge color={ST[f.status].color}>{ST[f.status].label}</Badge>
          {f.in_kb && <Badge appearance="outline" color="success">approved KB answer</Badge>}
        </div>
        <p className="mono"><Masked text={f.message} /></p>
        <div className="row">
          <Kpi label="Times logged" value={f.occurrences} /><Kpi label="Runs" value={f.runs} /><Kpi label="Users" value={f.users} />
          <Kpi label="Tasks" value={f.tasks.length} />{kind === "code" && <Kpi label="Jira" value={<JiraLink k={f.jira_key} className="" />} />}
        </div>
        <p className="muted">First seen {when(f.first_seen)} · last seen {when(f.last_seen)}{f.tasks.length ? ` · tasks: ${f.tasks.join(", ")}` : ""}</p>
        <h4 style={{ marginBottom: 4 }}>Sample (masked)</h4>
        <div className="logview mono"><Masked text={f.sample} /></div>
      </div>
      <div className="card">
        <h3 style={{ marginTop: 0 }}>L2 notes</h3>
        <p className="muted small">Saved text is masked. A fix saved here becomes an approved knowledge-base answer (in the next index build), so users hitting a matching error get it.</p>
        <ErrorBar error={save.error ?? jira.error} />
        <Field label="Cause"><Textarea value={v.l2_cause} onChange={(_, d) => setDraft({ ...v, l2_cause: d.value })} /></Field>
        <Field label={kind === "data" ? "Guidance for the user (what to correct in the input)" : "Fix / workaround"}><Textarea value={v.l2_fix} onChange={(_, d) => setDraft({ ...v, l2_fix: d.value })} /></Field>
        {kind === "code" && <div className="row">
          <Field label="Fixed in bot version"><Input value={v.fixed_in} onChange={(_, d) => setDraft({ ...v, fixed_in: d.value })} /></Field>
          <Field label="Jira key (raised by hand)"><Input value={v.jira_key} onChange={(_, d) => setDraft({ ...v, jira_key: d.value })} /></Field>
        </div>}
        <div className="row" style={{ marginTop: 8 }}>
          <Button appearance="primary" disabled={!draft || save.isPending} onClick={() => save.mutate(v)}>Save notes</Button>
          {f.status !== "acknowledged" && <Button onClick={() => save.mutate({ status: "acknowledged" })}>Acknowledge</Button>}
          {f.status !== "fixed" && <Button onClick={() => save.mutate({ status: "fixed" })}>{kind === "data" ? "Mark handled" : "Mark fixed"}</Button>}
          {f.status !== "ignored" && <Button onClick={() => save.mutate({ status: "ignored" })}>Ignore (noise)</Button>}
          {kind === "code" && !f.jira_key && <Button disabled={jira.isPending} onClick={() => jira.mutate()}>{jira.isPending ? "Raising…" : "Raise Jira ticket for the bot team"}</Button>}
        </div>
        {f.updated_by && <p className="muted small">Last changed by {f.updated_by}{f.updated_at ? ` · ${when(f.updated_at)}` : ""}</p>}
        {jira.data?.jira_key && <MessageBar intent="success"><MessageBarBody>Raised <JiraLink k={jira.data.jira_key} /> (counts only, no user IDs).</MessageBarBody></MessageBar>}
      </div>
      <div className="card">
        <div className="card-head"><h3 style={{ margin: 0 }}>AI suggestion</h3><Badge appearance="tint" color="warning">advice only – not verified</Badge></div>
        <p className="muted small">
          {kind === "data" ? "Ask the AI how to explain this input problem to the user, what they should correct, and an input check the bot team could add."
            : "Ask the AI for the likely cause, a workaround Prod Support can use now, and a fix for the bot team."}
          {" "}Only the masked warning, sample lines, counts and approved past fixes are sent – no user IDs. Nothing is kept until you save it in L2 notes.
        </p>
        <ErrorBar error={ask.error} />
        {f.ai_suggestion ? (
          <>
            <dl className="sugg">
              <dt>Likely cause</dt><dd><Masked text={f.ai_suggestion.likely_root_cause} /></dd>
              <dt>{kind === "data" ? "Guidance for the user" : "Workaround (Prod Support, now)"}</dt><dd><Masked text={f.ai_suggestion.workaround || "–"} /></dd>
              <dt>{kind === "data" ? "Input check the bot could add" : "Permanent fix (bot team)"}</dt><dd><Masked text={f.ai_suggestion.permanent_fix || "–"} /></dd>
              {f.ai_suggestion.checks.length > 0 && <><dt>Check first</dt><dd><ul style={{ margin: 0, paddingLeft: 18 }}>{f.ai_suggestion.checks.map((c, x) => <li key={x}><Masked text={c} /></li>)}</ul></dd></>}
            </dl>
            <p className="muted small">Confidence {Math.round(f.ai_suggestion.confidence * 100)}% · {f.ai_suggestion.model} · {f.ai_suggestion.tokens} tokens · ${f.ai_suggestion.cost_usd.toFixed(4)} · {when(f.ai_suggestion.at)}</p>
            <div className="row">
              <Button appearance="primary" onClick={() => setDraft({ ...v, l2_cause: f.ai_suggestion!.likely_root_cause,
                l2_fix: kind === "data" ? f.ai_suggestion!.workaround : [f.ai_suggestion!.workaround, f.ai_suggestion!.permanent_fix].filter(Boolean).join("\n\nPermanent fix: ") })}>
                Use as draft in L2 notes</Button>
              <Button disabled={ask.isPending} onClick={() => ask.mutate(true)}>{ask.isPending ? "Asking…" : "Ask again"}</Button>
            </div>
          </>
        ) : (
          <div className="row">
            <Button appearance="primary" disabled={!f.ai_available || ask.isPending} onClick={() => ask.mutate(false)}>
              {ask.isPending ? "Asking the AI…" : "Ask AI for a suggestion"}</Button>
            <span className="muted small">{f.ai_available ? `About ${f.ai_estimate.tokens.toLocaleString()} tokens ≈ $${f.ai_estimate.cost_usd.toFixed(4)}` : "The AI is switched off in this environment"}</span>
          </div>
        )}
      </div>
      <div className="card">
        <h3 style={{ marginTop: 0 }}>Recent runs ({f.recent_runs.length})</h3>
        <table className="t"><thead><tr><th>When</th><th>Task</th><th>User</th><th>Times</th><th>Incident</th></tr></thead>
          <tbody>{f.recent_runs.map((r) => (
            <tr key={r.run_id}><td>{when(r.seen_at)}</td><td>{r.task || "–"}</td><td className="mono">{r.user}</td><td>{r.count}</td>
              <td>{r.incident_id ? <Link to={`/incidents/${r.incident_id}`}>#{r.incident_id}</Link> : <span className="muted">run worked</span>}</td></tr>))}
          </tbody></table>
      </div>
    </>
  );
}
