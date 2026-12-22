import { fmt } from "../time";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Dropdown, Field, Input, MessageBar, MessageBarBody, Option, Textarea } from "@fluentui/react-components";
import { api, downloadFile, FindingJiraPreview, looksLikeCode, CodeCheck, CodeFinding, CodeFindingDetail, CodeFix, CodeFixSettings, L2Suggestion } from "../api/client";
import { useCan } from "../api/auth";
import { Empty, ErrorBar, JiraLink, Kpi, Masked } from "./common";

const ST: Record<CodeFinding["status"], { label: string; color: "warning" | "danger" | "success" | "subtle" | "informative" }> = {
  new: { label: "New", color: "warning" }, acknowledged: { label: "Acknowledged", color: "informative" },
  fixed: { label: "Fixed", color: "success" }, ignored: { label: "Ignored", color: "subtle" },
};
const when = (t: string) => fmt(t);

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
  const [showPreview, setShowPreview] = useState(false);
  const preview = useQuery({ queryKey: ["code-finding-jira", id], enabled: false, gcTime: 0,
    queryFn: () => api.get<FindingJiraPreview>(`/code-findings/${id}/jira-preview`) });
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
        {kind === "code" && (looksLikeCode(v.l2_cause) || looksLikeCode(v.l2_fix)) && (
          <MessageBar intent="warning" layout="multiline"><MessageBarBody>
            <b>This looks like code.</b> Write the cause and fix in words here. Code is left out of the Jira ticket and the
            knowledge base – keep it in the code fix suggestion below (Accept it, or download the .patch for the bot team).
          </MessageBarBody></MessageBar>)}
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
          {kind === "code" && <Button appearance="subtle" disabled={preview.isFetching} onClick={() => (showPreview ? setShowPreview(false) : (setShowPreview(true), void preview.refetch()))}>
            {showPreview ? "Hide Jira preview" : f.jira_key ? "Show the Jira text" : "Preview Jira ticket"}</Button>}
        </div>
        {kind === "code" && showPreview && preview.data && (
          <div className="jira-preview">
            {draft && <p className="small"><b>Unsaved changes are not in the preview</b> – save the notes first.</p>}
            {preview.data.code_fix_left_out && <p className="small">The code fix suggestion is <b>not accepted</b>, so it is left out. Accept it below to have it explained in the ticket.</p>}
            {f.jira_key && <p className="small muted">{f.jira_key} already exists – its L2 sections are not rewritten. Accepting a code fix adds one comment instead.</p>}
            <p className="small"><b>Summary:</b> {preview.data.summary}</p>
            <pre className="mono">{preview.data.description}</pre>
            <p className="muted small">Jira wiki text, exactly as sent. No code, diff, links or user IDs – the bot team finds the code fix through CF-{f.id}.</p>
          </div>)}
        {f.updated_by && <p className="muted small">Last changed by {f.updated_by}{f.updated_at ? ` · ${when(f.updated_at)}` : ""}</p>}
        {jira.data?.jira_key && <MessageBar intent="success"><MessageBarBody>Raised <JiraLink k={jira.data.jira_key} /> (counts only, no user IDs).</MessageBarBody></MessageBar>}
      </div>
      {kind === "data" ? (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Evidence for L2</h3>
          <p className="muted small">Data warnings are not problems to fix – the run carried on. Keep this as evidence: when a
            user says the output is wrong, the runs below show which input rows the bot skipped or changed, and when. No AI
            suggestion is needed here.</p>
        </div>
      ) : (
      <div className="card">
        <div className="card-head"><h3 style={{ margin: 0 }}>AI suggestion</h3><Badge appearance="tint" color="warning">advice only – not verified</Badge></div>
        <p className="muted small">
          Ask the AI for the likely cause, a workaround Prod Support can use now, and a fix for the bot team.
          {" "}Only the masked warning, sample lines, counts and approved past fixes are sent – no user IDs. Nothing is kept until you save it in L2 notes.
        </p>
        <ErrorBar error={ask.error} />
        {f.ai_suggestion ? (
          <>
            <dl className="sugg">
              <dt>Likely cause</dt><dd><Masked text={f.ai_suggestion.likely_root_cause} /></dd>
              <dt>Workaround (Prod Support, now)</dt><dd><Masked text={f.ai_suggestion.workaround || "–"} /></dd>
              <dt>Permanent fix (bot team)</dt><dd><Masked text={f.ai_suggestion.permanent_fix || "–"} /></dd>
              {f.ai_suggestion.checks.length > 0 && <><dt>Check first</dt><dd><ul style={{ margin: 0, paddingLeft: 18 }}>{f.ai_suggestion.checks.map((c, x) => <li key={x}><Masked text={c} /></li>)}</ul></dd></>}
            </dl>
            <p className="muted small">Confidence {Math.round(f.ai_suggestion.confidence * 100)}% · {f.ai_suggestion.model} · {f.ai_suggestion.tokens} tokens · ${f.ai_suggestion.cost_usd.toFixed(4)} · {when(f.ai_suggestion.at)}</p>
            <div className="row">
              <Button appearance="primary" onClick={() => setDraft({ ...v, l2_cause: f.ai_suggestion!.likely_root_cause,
                l2_fix: [f.ai_suggestion!.workaround, f.ai_suggestion!.permanent_fix].filter(Boolean).join("\n\nPermanent fix: ") })}>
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
      )}
      {kind === "code" && <CodeFixCard id={id} saved={f.code_fix ?? null} aiOn={f.ai_available}
        onDraft={(c) => setDraft({ ...v, l2_cause: c.likely_cause_in_code, l2_fix: c.proposed_change.slice(0, 3900) })} />}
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

/** Phase 1 code fix: L2 pastes the C# code; a free check blocks secrets and shows the cost; the AI suggests a diff.
 *  Off until a manager switches it on after InfoSec agrees. The pasted code is never stored. */
function CodeFixCard({ id, saved, aiOn, onDraft }: { id: number; saved: CodeFix | null; aiOn: boolean; onDraft: (c: CodeFix) => void }) {
  const qc = useQueryClient();
  const isManager = useCan("manager");
  const cfg = useQuery({ queryKey: ["code-fix-settings"], queryFn: () => api.get<CodeFixSettings>("/code-fix/settings") });
  const [code, setCode] = useState("");
  const [file, setFile] = useState("");
  const [line, setLine] = useState("");
  const [note, setNote] = useState("");
  const [copied, setCopied] = useState(false);
  const [dlErr, setDlErr] = useState<unknown>(null);
  const accept = useMutation({ mutationFn: (a: boolean) => api.post<CodeFindingDetail & { jira_note?: string }>(`/code-findings/${id}/code-fix/accept`, { accept: a }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["code-finding", id] }); qc.invalidateQueries({ queryKey: ["code-finding-jira", id] }); } });
  const body = () => ({ code, file_name: file.trim(), line: line.trim() ? Number(line) : null });
  const check = useMutation({ mutationFn: () => api.post<CodeCheck>(`/code-findings/${id}/code-fix/check`, body()) });
  const ask = useMutation({ mutationFn: () => api.post<CodeFix>(`/code-findings/${id}/code-fix`, body()),
    onSuccess: () => { setCode(""); check.reset(); accept.reset(); qc.invalidateQueries({ queryKey: ["code-finding", id] }); } });
  const sw = useMutation({ mutationFn: (enabled: boolean) => api.post<CodeFixSettings>("/code-fix/settings", { enabled, note }),
    onSuccess: () => { setNote(""); qc.invalidateQueries({ queryKey: ["code-fix-settings"] }); } });
  const on = !!cfg.data?.enabled;
  const c = check.data;
  const fix = saved ?? ask.data; // the saved one is refreshed after asking and after accepting
  const edited = () => { check.reset(); ask.reset(); };
  return (
    <div className="card">
      <div className="card-head"><h3 style={{ margin: 0 }}>Suggest a code fix</h3>
        <Badge appearance="tint" color="warning">AI suggestion – not verified</Badge></div>
      <p className="muted small">Paste the C# method you think causes this warning. A free check runs first: config files are
        refused, and anything that looks like a password, key, token or connection string <b>blocks</b> the request.
        E-mail addresses, web addresses, server names and file shares are replaced, personal data is masked, and at most
        {" "}{cfg.data?.max_lines ?? 300} lines are sent. The pasted code is <b>not stored</b> – only the AI answer and a fingerprint.
        Genie Pulse never changes code: the Genie developers review the suggestion and make the change themselves.</p>
      {cfg.data && !on && (
        <MessageBar intent="warning" layout="multiline"><MessageBarBody>
          <b>Switched off.</b> Sending source code to the AI needs InfoSec approval first.
          {isManager ? " Once InfoSec agrees, switch it on below with the approval reference." : " A manager can switch it on once InfoSec agrees."}
        </MessageBarBody></MessageBar>)}
      {isManager && cfg.data && (
        <div className="row" style={{ margin: "8px 0", alignItems: "flex-end" }}>
          {!on && <Field label="InfoSec approval reference" style={{ flex: 1, minWidth: 220 }}>
            <Input value={note} onChange={(_, d) => setNote(d.value)} placeholder="e.g. SEC-1234, approved 10 Jan" /></Field>}
          <Button disabled={sw.isPending || (!on && note.trim().length < 5)} onClick={() => sw.mutate(!on)}>
            {on ? "Switch off" : "Switch on"}</Button>
          {on && <span className="muted small">On · {cfg.data.note} · by {cfg.data.changed_by}</span>}
        </div>)}
      <ErrorBar error={sw.error ?? check.error ?? ask.error ?? accept.error ?? dlErr} />
      {on && <>
        <div className="row" style={{ alignItems: "flex-end" }}>
          <Field label="File name (optional)"><Input value={file} placeholder="Export.cs" onChange={(_, d) => { setFile(d.value); edited(); }} /></Field>
          <Field label="Line of the problem (optional)"><Input value={line} type="number" placeholder="e.g. 123"
            onChange={(_, d) => { setLine(d.value.replace(/\D/g, "")); edited(); }} /></Field>
        </div>
        <Field label="C# code" hint="Paste only the method involved, or give the line number for a longer file.">
          <Textarea className="code-in" value={code} resize="vertical" rows={10} spellCheck={false}
            onChange={(_, d) => { setCode(d.value); edited(); }} placeholder="public void Save(Workbook wb) { … }" /></Field>
        <div className="row" style={{ marginTop: 8 }}>
          <Button disabled={!code.trim() || check.isPending} onClick={() => check.mutate()}>{check.isPending ? "Checking…" : "Check (free)"}</Button>
          {c && c.ok && <Button appearance="primary" disabled={!aiOn || ask.isPending} onClick={() => ask.mutate()}>
            {ask.isPending ? "Asking the AI…" : `Suggest a code fix · ~${c.tokens.toLocaleString()} tokens · $${c.cost_usd.toFixed(4)}`}</Button>}
          {!aiOn && <span className="muted small">The AI is switched off in this environment</span>}
        </div>
        {c && (c.ok ? (
          <p className="muted small">Ready: {c.lines_sent} line(s){c.window ? ` (${c.window})` : ""} · {c.redacted} value(s) replaced ·
            {" "}{c.masked} personal value(s) masked · nothing has been sent yet.</p>
        ) : (
          <MessageBar intent="error" layout="multiline"><MessageBarBody>
            <b>Blocked – nothing will be sent.</b> Remove the value on {c.blocked.map((b) => `line ${b.line} (${b.kind})`).join(", ")}, then check again.
          </MessageBarBody></MessageBar>))}
      </>}
      {fix && (
        <div className="code-fix">
          <dl className="sugg">
            <dt>Likely cause in the code</dt><dd><Masked text={fix.likely_cause_in_code} /></dd>
            <dt>Proposed change</dt><dd><Masked text={fix.proposed_change} /></dd>
            {fix.risk && <><dt>Risk</dt><dd><Masked text={fix.risk} /></dd></>}
            {fix.tests.length > 0 && <><dt>Test before release</dt><dd><ul style={{ margin: 0, paddingLeft: 18 }}>{fix.tests.map((t, x) => <li key={x}><Masked text={t} /></li>)}</ul></dd></>}
          </dl>
          {fix.diff ? <>
            <div className="row" style={{ justifyContent: "space-between" }}><b>Diff</b>
              <Button size="small" onClick={() => { try { void navigator.clipboard.writeText(fix.diff); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* ignore */ } }}>
                {copied ? "Copied" : "Copy diff"}</Button></div>
            <pre className="diff"><span className="diff-lines">{fix.diff.replace(/\n$/, "").split("\n").map((l, x) => (
              <span key={x} className={l.startsWith("+") && !l.startsWith("+++") ? "add" : l.startsWith("-") && !l.startsWith("---") ? "del" : l.startsWith("@@") ? "hunk" : ""}>{l}</span>))}</span></pre>
          </> : <p className="muted small">No diff – the excerpt did not show the cause; see the proposed change for where to look.</p>}
          <p className="muted small">Confidence {Math.round(fix.confidence * 100)}% · {fix.file_name || "file not named"} lines {fix.from_line}–{fix.to_line} ·
            {" "}{fix.model} · {fix.tokens} tokens · ${fix.cost_usd.toFixed(4)} · {when(fix.at)} · asked by {fix.by}</p>
          <div className="row" style={{ marginTop: 6 }}>
            {fix.accepted_by
              ? <><Badge appearance="tint" color="success">Accepted by {fix.accepted_by}{fix.accepted_at ? ` · ${when(fix.accepted_at)}` : ""}</Badge>
                  <Button size="small" appearance="subtle" disabled={accept.isPending} onClick={() => accept.mutate(false)}>Withdraw</Button></>
              : <Button appearance="primary" disabled={accept.isPending} onClick={() => accept.mutate(true)}>
                  {accept.isPending ? "Saving…" : "Accept this suggestion"}</Button>}
            <Button onClick={() => onDraft(fix)}>Use as draft in L2 notes</Button>
            {fix.diff && <Button onClick={() => { setDlErr(null); downloadFile(`/code-findings/${id}/code-fix/patch`, `CF-${id}.patch`).catch(setDlErr); }}>Download .patch</Button>}
          </div>
          <p className="muted small">Accepting puts the cause, the suggested fix, the risk, the tests and the confidence – in words –
            into the Jira ticket (or one comment if the ticket exists) and the knowledge base. The code and the diff never go to Jira:
            the bot team gets them from CF-{id} here or as the .patch file. “Use as draft” copies only the words into L2 notes.</p>
          {accept.data?.jira_note && <MessageBar intent="info"><MessageBarBody>{accept.data.jira_note}</MessageBarBody></MessageBar>}
        </div>)}
    </div>
  );
}
