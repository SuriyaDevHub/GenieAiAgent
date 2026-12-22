import LogDownload from "./LogDownload";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Dropdown, Field, Input, MessageBar, MessageBarBody, Option, Switch, Textarea } from "@fluentui/react-components";
import { useCan } from "../api/auth";
import { api, Category, KiGroupingSettings, KiTestingSettings, KnownIssue, KnownIssueDetail, KnownIssueList, KnownIssueStatus } from "../api/client";
import { CATEGORY, SOURCE } from "./catalog";
import { StageBadge } from "./StageBadge";
import { ownerText, PlainCheck, RewriteButton, UserPreview } from "./PlainText";
import { Empty, ErrorBar, Hint, JiraLink, Kpi, Masked } from "./common";
import { Match, MatchEditor } from "./MatchEditor";

export const KI_STATUS: Record<KnownIssueStatus, { label: string; color: "warning" | "danger" | "success" | "subtle" }> = {
  proposed: { label: "Proposed – L2 to confirm", color: "warning" },
  confirmed: { label: "Confirmed – L2 working", color: "danger" },
  fix_released: { label: "Fixed – waiting for reruns", color: "warning" },
  resolved: { label: "Resolved – fix checked", color: "success" },
  closed_not_fixed: { label: "Closed in Jira – not fixed", color: "danger" },
  regression: { label: "Came back – L2 to decide", color: "danger" },
  dismissed: { label: "Dismissed", color: "subtle" },
  in_testing: { label: "In testing – waiting for reruns", color: "warning" },
  testing_failed: { label: "Failed in testing – L2 to act", color: "danger" },
  ready_to_close: { label: "All reruns passed – move to Done", color: "success" },
  l1_resolved: { label: "Resolved by L1 resolution – L2 to close", color: "success" },
  reruns_ok: { label: "All reruns passed – move to Done", color: "success" },
};
const MATCH: Record<string, string> = { rule: "same known-error rule", error: "same error", similar: "similar error" };
const ago = (t: string) => new Date(t).toLocaleString();

/** List of known issues: one row (and one Jira ticket) per root cause. */
export default function KnownIssues() {
  const { id } = useParams();
  return id ? <KnownIssuePage id={Number(id)} /> : <KnownIssueListPage />;
}

function KnownIssueListPage() {
  const qc = useQueryClient();
  const canAct = useCan("admin");
  const [status, setStatus] = useState("open");
  const list = useQuery({
    queryKey: ["known-issues", status],
    queryFn: () => api.get<KnownIssueList>(`/known-issues?status=${status === "all" ? "" : status}`),
    refetchInterval: 15000,
  });
  const rebuild = useMutation({
    mutationFn: () => api.post<{ incidents_checked: number; grouped: number; open_known_issues: number }>("/known-issues/rebuild"),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["known-issues"] }),
  });
  const items = list.data?.items ?? [];
  const r = list.data?.rules;
  return (
    <div className="card">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2 style={{ margin: 0 }}>Known issues</h2>
        {canAct && (
          <Button onClick={() => rebuild.mutate()} disabled={rebuild.isPending}>
            {rebuild.isPending ? "Grouping…" : "Group existing incidents"}
          </Button>
        )}
      </div>
      <p className="muted">
        Genie Pulse groups failed runs with the same root cause into one known issue by itself – across users, across the
        tasks of a bot, and across bots when the error comes from the same shared code. Each known issue gets <b>one</b> Jira
        ticket: the first user who clicks Raise ticket creates it, everyone else is added to it (or Genie Pulse creates it
        itself once enough users are hit). Groups made by similar wording only are flagged “check grouping”; L2 can move
        a run out, merge or split at any time. Jira gets one summary comment every {r?.digest_hours ?? 24} h.
      </p>
      {r && (
        <p className="muted">
          Grouped when a bot defect or unknown error repeats ({r.defect_min_runs}+ runs), or a user-side
          problem (machine, access, input data) reaches {r.user_side_min_users}+ users or {r.user_side_min_runs}+ runs
          in {r.window_days} days.
        </p>
      )}
      {list.data && !list.data.enabled && (
        <MessageBar intent="warning"><MessageBarBody>Known issues are switched off (GENIE_KNOWN_ISSUES_ENABLED=false).</MessageBarBody></MessageBar>
      )}
      {rebuild.data && (
        <MessageBar intent="success"><MessageBarBody>
          {rebuild.data.incidents_checked} incidents checked · {rebuild.data.grouped} grouped · {rebuild.data.open_known_issues} open known issues.
        </MessageBarBody></MessageBar>
      )}
      <ErrorBar error={list.error ?? rebuild.error} />
      <div className="row" style={{ margin: "12px 0" }}>
        <Kpi label="To confirm" value={items.filter((k) => k.status === "proposed").length} />
        <Kpi label="L2 working" value={items.filter((k) => k.status === "confirmed").length} />
        <Kpi label="Regressions" value={items.filter((k) => k.regression).length} />
        <Kpi label="In testing" value={items.filter((k) => ["in_testing", "testing_failed", "ready_to_close"].includes(k.status)).length} />
        <Kpi label="Runs covered" value={items.reduce((a, k) => a + k.runs, 0)} />
        <Field label="Show">
          <Dropdown value={{ open: "Not finished", needs_l2: "Needs L2", proposed: "To confirm", confirmed: "L2 working", testing: "In testing", fix_released: "Fix released – waiting for reruns", resolved: "Resolved", dismissed: "Dismissed", all: "All but dismissed" }[status]}
                    selectedOptions={[status]} onOptionSelect={(_, d) => setStatus(d.optionValue ?? "open")}>
            <Option value="open">Not finished</Option><Option value="needs_l2">Needs L2</Option><Option value="proposed">To confirm</Option>
            <Option value="confirmed">L2 working</Option><Option value="testing">In testing</Option><Option value="fix_released">Fix released – waiting for reruns</Option>
            <Option value="resolved">Resolved</Option><Option value="dismissed">Dismissed</Option><Option value="all">All but dismissed</Option>
          </Dropdown>
        </Field>
      </div>
      <table className="t">
        <thead><tr><th>#</th><th>Status</th><th>Bot / tasks</th><th>Problem</th><th>Category</th><th>L1 answer</th><th>Runs</th><th>Users</th><th>Jira</th><th>Last seen</th></tr></thead>
        <tbody>
          {items.map((k) => (
            <tr key={k.id}>
              <td><Link to={`/incidents/known/${k.id}`}>KI-{k.id}</Link></td>
              <td>
                <StatusBadge k={k} />
                {k.regression && <div><Badge color="danger" appearance="outline">regression</Badge></div>}
              </td>
              <td>{k.bot}{(k.other_bots?.length ?? 0) > 0 && <> + {k.other_bots!.join(", ")}</>}<div className="muted">{k.tasks.join(", ") || "–"}</div></td>
              <td><Link to={`/incidents/known/${k.id}`}>{k.title}</Link><div className="muted mono">{k.exception_type}</div></td>
              <td><Badge color={CATEGORY[k.category]?.color}>{CATEGORY[k.category]?.label ?? k.category}</Badge></td>
              <td>{k.l1_check ? <Badge appearance="outline" color={VERDICT[k.l1_check.verdict].color}>{{ correct: "✓ correct", partial: "partly right", wrong: "✗ wrong" }[k.l1_check.verdict]}</Badge>
                : <span className="muted">not checked</span>}</td>
              <td>{k.runs}</td><td>{k.users}</td>
              <td><JiraLink k={k.jira_key} />{k.jira_status && <div className="muted">{k.jira_status}</div>}</td>
              <td>{ago(k.last_seen)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {!items.length && list.data && (
        <Empty title="No known issues here">
          Runs with the same root cause are grouped here automatically.{canAct && " To group incidents recorded earlier, click “Group existing incidents”."}
        </Empty>
      )}
      {canAct && <GroupingSettingsCard />}
      {canAct && <TestingSettingsCard />}
    </div>
  );
}

function KnownIssuePage({ id }: { id: number }) {
  const qc = useQueryClient();
  const nav = useNavigate();
  const canAct = useCan("admin");
  const q = useQuery({ queryKey: ["known-issue", id], queryFn: () => api.get<KnownIssueDetail>(`/known-issues/${id}`) });
  const cfg = useQuery({ queryKey: ["known-issues", "open"], queryFn: () => api.get<KnownIssueList>("/known-issues?status=open") });
  const done = () => { qc.invalidateQueries({ queryKey: ["known-issue", id] }); qc.invalidateQueries({ queryKey: ["known-issues"] }); };
  const k = q.data;
  if (q.error) return <ErrorBar error={q.error} />;
  if (!k) return null;
  return (
    <>
      <div className="row" style={{ marginBottom: 8 }}><Link to="/incidents/known">← Known issues</Link></div>
      <div className="card">
        <div className="row">
          <h2 style={{ margin: 0 }}>KI-{k.id} · {k.bot}</h2>
          <StatusBadge k={k} />
          <Badge color={CATEGORY[k.category]?.color}>{CATEGORY[k.category]?.label ?? k.category}</Badge>
          <Badge appearance="outline">{MATCH[k.match_kind] ?? k.match_kind}</Badge>
          {k.regression && k.status !== "regression" && <Badge color="danger">regression – came back after the fix</Badge>}
          {k.auto && <Badge appearance="outline" color={k.confidence === "high" ? "success" : "warning"}
                            title="Grouped by Genie Pulse without L2 – L2 can still move runs out, merge or split.">
            grouped automatically · {k.confidence === "high" ? "high confidence" : "check grouping"}</Badge>}
          {(k.other_bots?.length ?? 0) > 0 && <Badge appearance="outline" color="brand">also in {k.other_bots!.join(", ")}</Badge>}
        </div>
        {k.needs_check && (
          <MessageBar intent="warning"><MessageBarBody>
            These runs were grouped by <b>similar wording</b>, not by the same error or rule. Users already see one known problem;
            check the incidents below – move a run out if it does not belong, or confirm the grouping.
            {canAct && <> <GroupingOk id={k.id} onDone={done} /></>}
          </MessageBarBody></MessageBar>
        )}
        <h3>{k.title}</h3>
        <p className="mono"><Masked text={`${k.exception_type}${k.error_message ? `: ${k.error_message}` : ""}`} /></p>
        <div className="row">
          <Kpi label="Runs" value={k.runs} /><Kpi label="Users" value={k.users} /><Kpi label="Tasks" value={k.tasks.length} />
          <Kpi label="Jira ticket" value={<JiraLink k={k.jira_key} className="" />} />
          {k.jira && <Kpi label="Jira status" value={k.jira.status || "–"} />}
        </div>
        {k.previous_keys.length > 0 && (
          <p className="muted">Earlier tickets: {k.previous_keys.map((p, n) => <span key={p}>{n ? ", " : ""}<JiraLink k={p} /></span>)}</p>
        )}
        <p className="muted">
          First seen {ago(k.first_seen)} · last seen {ago(k.last_seen)}
          {k.confirmed_by && ` · confirmed by ${k.confirmed_by}`}{k.resolved_at && ["fix_released", "resolved", "closed_not_fixed", "regression"].includes(k.status) && (k.jira_key ? ` · Jira closed ${ago(k.resolved_at)}` : ` · closed ${ago(k.resolved_at)} (resolved by L1 resolution, no ticket)`)}
          {k.tasks.length > 0 && ` · tasks: ${k.tasks.join(", ")}`}
        </p>
        {k.status === "confirmed" && !k.jira_key && (
          <MessageBar intent="info"><MessageBarBody>
            No Jira ticket yet. Users who hit this problem see “Other users have hit this problem too”. The first user who clicks
            Raise ticket creates one ticket for everyone – the others are added to it.
          </MessageBarBody></MessageBar>
        )}
        {k.status === "confirmed" && k.jira_key && (
          <MessageBar intent="info"><MessageBarBody>
            Users who hit this issue are told: “This is a known issue (<JiraLink k={k.jira_key} />). Genie L2 support is already working on it –
            you do not need to raise a ticket.”{k.workaround && " The workaround below is shown as their first step."}
          </MessageBarBody></MessageBar>
        )}
      </div>
      <RerunsOk k={k} canAct={canAct} onDone={done} />
      <WhyGrouped k={k} />
      <RelatedKis id={k.id} />
      <L1Check k={k} canAct={canAct} onDone={done} />
      <TestingPanel k={k} canAct={canAct} onDone={done} />
      <FixPanel k={k} canAct={canAct} onDone={done} />
      <Conditions k={k} canAct={canAct} onDone={done} />
      {canAct ? <Actions k={k} jiraEnabled={!!cfg.data?.jira_enabled} others={(cfg.data?.items ?? []).filter((o) => o.id !== k.id && o.bot === k.bot)}
                         onDone={done} onMerged={(into) => { done(); nav(`/incidents/known/${into}`); }} />
              : <div className="card muted">View only – confirming known issues and raising tickets is done by L2 (admin role).</div>}
      <div className="card">
        <h3 style={{ marginTop: 0 }}>Incidents in this known issue ({k.incidents.length})</h3>
        <p className="muted">{k.user_ids_shown
          ? "User IDs (employee numbers) are shown to L2 and managers only. They are never sent to Jira – the ticket gets counts."
          : "Users are shown as “User 1, User 2…” – their IDs are visible to L2 and managers only."}</p>
        {k.affected_users.length > 0 && (
          <div className="row" style={{ flexWrap: "wrap", gap: 6, marginBottom: 8 }}>
            <span className="muted">Affected users ({k.affected_users.length}):</span>
            {k.affected_users.map((u) => (
              <Badge key={u.user} appearance="outline" title={`${u.runs} runs · tasks: ${u.tasks.join(", ") || "–"} · last ${ago(u.last_seen)}`}>
                <span className="mono">{u.user}</span> · {u.runs}
              </Badge>
            ))}
          </div>
        )}
        <table className="t">
          <thead><tr><th>#</th><th>When</th>{(k.other_bots?.length ?? 0) > 0 && <th>Bot</th>}<th>Task</th><th>How grouped</th><th>User</th><th>State</th><th>Title</th>{k.user_ids_shown && <th>Log</th>}{canAct && <th />}</tr></thead>
          <tbody>
            {k.incidents.map((i) => (
              <tr key={i.id}>
                <td><Link to={`/incidents/${i.id}`}>{i.id}</Link></td>
                <td>{ago(i.created_at)}</td>{(k.other_bots?.length ?? 0) > 0 && <td>{i.bot || "–"}</td>}<td>{i.task || "–"}</td>
                <td className="muted">{i.how || "–"}</td>
                <td className="mono">{k.user_ids_shown && i.user !== "unknown"
                  ? <Link to={`/incidents?q=${encodeURIComponent(i.user)}`}>{i.user}</Link> : i.user}</td>
                <td><StageBadge state={i.state} /></td><td>{i.title}</td>
                {k.user_ids_shown && <td>{i.log_available ? <LogDownload incidentId={i.id} compact /> : <span className="muted">–</span>}</td>}
                {canAct && <td><MoveOut incidentId={i.id} onDone={done} bot={k.bot} fromId={k.id} /></td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function WorkaroundField({ k, value, onChange, source }:
  { k: KnownIssueDetail; value: string; onChange: (v: string) => void; source: string }) {
  return (
    <div className="user-text-editor">
      <Field label="Workaround for the user (optional)" hint="What a Business Ops user can do until it is fixed. Plain words only; masked before saving.">
        <Textarea value={value} onChange={(_, d) => onChange(d.value)} resize="vertical" />
      </Field>
      <PlainCheck message={value} />
      <RewriteButton text={source.trim() || value} category={k.category} refKey={`KI-${k.id}`}
        onResult={(m, st) => onChange(st.length ? st.join(". ").replace(/\.\./g, ".") : m)} />
      <UserPreview view={{ what: "This is a known problem. Genie support is already working on it.", who: ownerText(k.category),
        steps: value.trim() ? [value.trim()]
          : ["ENVIRONMENT", "ACCESS", "DATA"].includes(k.category)
            ? ["(no workaround yet – each user sees the steps of their own answer, e.g. close the file and run again)"]
            : ["Nothing to do – Genie support has already been told. You can keep running your tasks."],
        next: "You will get an email when it is fixed." }} />
    </div>
  );
}

function Actions({ k, jiraEnabled, others, onDone, onMerged }:
  { k: KnownIssueDetail; jiraEnabled: boolean; others: KnownIssue[]; onDone: () => void; onMerged: (into: number) => void }) {
  const [raise, setRaise] = useState(jiraEnabled);
  const [key, setKey] = useState("");
  const [workaround, setWorkaround] = useState(k.workaround);
  const [note, setNote] = useState(k.l2_note);
  const [title, setTitle] = useState(k.title);
  const [into, setInto] = useState("");
  const confirm = useMutation({
    mutationFn: () => api.post(`/known-issues/${k.id}/confirm`, { raise_jira: raise && !key, jira_key: key.trim(), workaround }),
    onSuccess: onDone,
  });
  const save = useMutation({ mutationFn: () => api.post(`/known-issues/${k.id}/update`, { title, workaround, l2_note: note }), onSuccess: onDone });
  const status = useMutation({ mutationFn: (s: string) => api.post(`/known-issues/${k.id}/status`, { status: s }), onSuccess: onDone });
  const merge = useMutation({ mutationFn: () => api.post(`/known-issues/${k.id}/merge`, { into_id: Number(into) }), onSuccess: () => onMerged(Number(into)) });
  const err = confirm.error ?? save.error ?? status.error ?? merge.error;
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>L2 actions</h3>
      <ErrorBar error={err} />
      {(k.status === "proposed" || (k.status === "confirmed" && !k.jira_key)) && (
        <div className="card card-sub">
          <h4 style={{ margin: 0 }}>Confirm this known issue</h4>
          <p className="muted">
            Confirming links all {k.runs} runs to one ticket and marks their open ticket requests as linked. Users who asked
            (Raise ticket / Add me) or ran overnight are emailed the ticket key; everyone else sees it in GenieGuard at their
            next run. New runs with the same error are told about it straight away.
          </p>
          <div className="row">
            <Switch checked={raise && !key} disabled={!jiraEnabled || !!key} onChange={(_, d) => setRaise(d.checked)}
                    label={jiraEnabled ? "Raise one Jira ticket now" : "Raise in Jira (Jira not enabled)"} />
            <Field label="…or link an existing ticket"><Input placeholder="GEN-123" value={key} onChange={(_, d) => setKey(d.value)} /></Field>
          </div>
          <WorkaroundField k={k} value={workaround} onChange={setWorkaround} source={note} />
          <div className="row" style={{ marginTop: 8 }}>
            <Button appearance="primary" disabled={confirm.isPending || (!raise && !key.trim())} onClick={() => confirm.mutate()}>
              {confirm.isPending ? "Confirming…" : key.trim() ? `Confirm and link ${key.trim()}` : "Confirm and raise ticket"}
            </Button>
            {k.status === "proposed" && <Button onClick={() => status.mutate("dismissed")}>Dismiss (not one problem)</Button>}
          </div>
        </div>
      )}
      <div className="grid2" style={{ marginTop: 12 }}>
        <div>
          <Field label="Title" hint="Users see the title in their emails – keep it in everyday words.">
            <Input value={title} onChange={(_, d) => setTitle(d.value)} />
          </Field>
          <PlainCheck message={title} />
          <WorkaroundField k={k} value={workaround} onChange={setWorkaround} source={note} />
          <Field label="Technical notes for L2 (never shown to users)" hint="Cause, exception, what was changed – technical words are fine here.">
            <Textarea value={note} onChange={(_, d) => setNote(d.value)} resize="vertical" />
          </Field>
          <Button style={{ marginTop: 8 }} disabled={save.isPending} onClick={() => save.mutate()}>Save</Button>
        </div>
        <div>
          <p><b>Status</b></p>
          <div className="row">
            {k.status === "confirmed" && <Button onClick={() => status.mutate("resolved")}>Mark resolved by hand (emails users to rerun)</Button>}
            {(k.status === "resolved" || k.status === "dismissed") && <Button onClick={() => status.mutate("proposed")}>Reopen</Button>}
          </div>
          <p className="muted">Normally this happens by itself: when the Jira ticket is moved to Done, every affected user gets
            L2's Resolution description and “fixed, please rerun”, and each user's rerun is checked.</p>
          <p><b>Merge into another known issue of {k.bot}</b></p>
          <div className="row">
            <Dropdown placeholder={others.length ? "Choose…" : "no other open issue"} disabled={!others.length}
                      value={into ? `KI-${into}` : ""} selectedOptions={[into]} onOptionSelect={(_, d) => setInto(d.optionValue ?? "")}>
              {others.map((o) => <Option key={o.id} value={String(o.id)} text={`KI-${o.id}`}>KI-{o.id} · {o.title}</Option>)}
            </Dropdown>
            <Button disabled={!into || merge.isPending} onClick={() => merge.mutate()}>Merge</Button>
          </div>
        </div>
      </div>
    </div>
  );
}

/** L2 takes one run out of a known issue (different cause): handled on its own, or moved to another issue. */
export function MoveOut({ incidentId, onDone, bot, fromId }: { incidentId: number; onDone: () => void; bot?: string; fromId?: number }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [target, setTarget] = useState<string>("own");
  const others = useQuery({ enabled: open, queryKey: ["known-issues", "open"], queryFn: () => api.get<KnownIssueList>("/known-issues?status=open") });
  const choices = (others.data?.items ?? []).filter((k) => k.id !== fromId)
    .sort((a, b) => Number(b.bot === bot) - Number(a.bot === bot)); // same bot first; other bots allowed
  const m = useMutation({
    mutationFn: () => api.post(`/incidents/${incidentId}/known-issue`, { known_issue_id: target === "own" ? null : Number(target), reason }),
    onSuccess: () => { setOpen(false); setReason(""); onDone(); },
  });
  if (!open) return <Button size="small" onClick={() => setOpen(true)} title="This run has a different cause">Remove from group</Button>;
  return (
    <div className="move-out" role="dialog" aria-label={`Remove incident ${incidentId} from the group`}>
      <ErrorBar error={m.error} />
      <Field label="Why does this run not belong here?" required hint="Saved in the audit log.">
        <Textarea value={reason} onChange={(_, d) => setReason(d.value)} placeholder="e.g. a different file is locked – the user's own PC" />
      </Field>
      <Field label="Then">
        <Dropdown value={target === "own" ? "Handle it on its own (L2 checks its answer)" : `Move to KI-${target}`}
          selectedOptions={[target]} onOptionSelect={(_, d) => setTarget(String(d.optionValue))}>
          <Option value="own">Handle it on its own (L2 checks its answer)</Option>
          {choices.map((k) => <Option key={k.id} value={String(k.id)} text={`Move to KI-${k.id}`}>{`Move to KI-${k.id} · ${k.title.slice(0, 60)}`}</Option>)}
        </Dropdown>
      </Field>
      <p className="muted small">The run is never grouped back into this issue. Its Jira ticket's Users Affected is updated within 15 minutes.</p>
      <div className="row">
        <Button appearance="primary" disabled={reason.trim().length < 5 || m.isPending} onClick={() => m.mutate()}>Remove</Button>
        <Button appearance="subtle" onClick={() => setOpen(false)}>Cancel</Button>
      </div>
    </div>
  );
}

/** After the Jira ticket is closed: the fix text users got, the rerun check, and L2's choice on a regression. */
function FixPanel({ k, canAct, onDone }: { k: KnownIssueDetail; canAct: boolean; onDone: () => void }) {
  const [key, setKey] = useState("");
  const jira = useQuery({ queryKey: ["known-issues", "open"], queryFn: () => api.get<KnownIssueList>("/known-issues?status=open") });
  const jiraEnabled = !!jira.data?.jira_enabled;
  const act = useMutation({
    mutationFn: (body: { action: "reopen" | "new"; jira_key?: string }) =>
      api.post<KnownIssueDetail & { jira_note: string; reopened_in_jira: boolean }>(`/known-issues/${k.id}/after-fix`, body),
    onSuccess: onDone,
  });
  const check = useMutation({ mutationFn: () => api.post("/integrations/run"), onSuccess: onDone });
  const c = k.fix_check;
  const after = ["fix_released", "resolved", "closed_not_fixed", "regression"].includes(k.status) && !k.testing?.ready_at;
  if (!after && k.status !== "confirmed") return null;
  return (
    <div className="card">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h3 style={{ margin: 0 }}>Fix and rerun check</h3>
        {canAct && k.jira_key && jiraEnabled && (
          <Button size="small" disabled={check.isPending} onClick={() => check.mutate()}
                  title="The service checks Jira every few minutes; this checks now">
            {check.isPending ? "Checking Jira…" : "Check Jira now"}</Button>
        )}
      </div>
      <ErrorBar error={check.error ?? act.error} />
      {!after && (
        <p className="muted">When L2 has written <b>L2 RCA</b> and <b>L2 Resolution</b> in <JiraLink k={k.jira_key} /> and moves it to
          <b> In Testing</b>, every affected user is emailed once (“fix ready – please run the task again”) and their reruns are followed
          here. When all pass, the team is asked to move the ticket to Done – Genie Pulse never changes the ticket status.
          (Moving it straight to Done still works: users get “fixed – please rerun”.)</p>
      )}
      {after && (
        <>
          <p className="muted" style={{ marginTop: 4 }}>
            Jira closed {k.resolved_at ? ago(k.resolved_at) : ""}{k.jira_resolution ? ` as “${k.jira_resolution}”` : ""}.
            {k.status === "closed_not_fixed" && " Users were NOT told it is fixed."}
          </p>
          {k.status !== "closed_not_fixed" && (
            <div className="mono note-ok" style={{ marginBottom: 8 }}>
              <span className="muted">Sent to users</span>{"\n"}
              {k.fix_text ? <>Resolution: <Masked text={k.fix_text} />{"\n"}</> : <span className="muted">(no Resolution description in the ticket){"\n"}</span>}
              Fixed – please run the task again.
            </div>
          )}
          <div className="row">
            <Kpi label="Waiting for rerun" value={c.waiting} /><Kpi label="Rerun OK" value={c.rerun_ok} />
            <Kpi label="Rerun failed" value={c.rerun_failed} /><Kpi label="Did not rerun (2 days)" value={c.no_rerun} />
          </div>
        </>
      )}
      {canAct && (k.status === "regression" || k.status === "closed_not_fixed") && (
        <MessageBar intent="error" style={{ marginTop: 8 }}><MessageBarBody>
          <b>{k.status === "regression" ? "The same error came back after the fix." : "The ticket was closed without a fix."}</b>{" "}
          Affected users were told L2 has been alerted (no ticket offered to them) and the Genie team was emailed. Decide:
          <div className="row" style={{ marginTop: 8 }}>
            <Button appearance="primary" disabled={act.isPending || !k.jira_key} onClick={() => act.mutate({ action: "reopen" })}>
              Reopen {k.jira_key} (adds a comment)
            </Button>
            <Field label={jiraEnabled ? `…or raise a new ticket linked to ${k.jira_key}` : "…or link a new ticket raised by hand"}>
              <div className="row">
                <Input placeholder={jiraEnabled ? "leave empty to raise it" : "GEN-124"} value={key} onChange={(_, d) => setKey(d.value)} />
                <Button disabled={act.isPending || (!jiraEnabled && !key.trim())}
                        onClick={() => act.mutate({ action: "new", jira_key: key.trim() })}>
                  {key.trim() ? `Use ${key.trim()}` : "Raise new linked ticket"}
                </Button>
              </div>
            </Field>
          </div>
        </MessageBarBody></MessageBar>
      )}
      {act.data?.jira_note && <MessageBar intent="warning"><MessageBarBody>{act.data.jira_note}</MessageBarBody></MessageBar>}
      {k.previous_keys.length > 0 && <p className="muted">Earlier ticket(s): {k.previous_keys.map((x) => <JiraLink key={x} k={x} />)} – linked to <JiraLink k={k.jira_key} /> in Jira.</p>}
    </div>
  );
}

/** L2's own "this error belongs here too" conditions – checked before diagnosis, so a match costs no AI tokens. */
function Conditions({ k, canAct, onDone }: { k: KnownIssueDetail; canAct: boolean; onDone: () => void }) {
  const [list, setList] = useState<Match[]>(k.conditions ?? []);
  const [open, setOpen] = useState(false);
  const save = useMutation({ mutationFn: () => api.put(`/known-issues/${k.id}/conditions`, { conditions: list }),
    onSuccess: () => { setOpen(false); onDone(); } });
  const n = (k.conditions ?? []).length;
  if (!canAct && !n) return null;
  return (
    <div className="card">
      <div className="card-head">
        <h3 style={{ margin: 0 }}>Match conditions <Hint text="Errors that match any of these join this known issue even when the wording differs. For a confirmed issue the user gets your workaround and the ticket key straight away – no AI cost." /></h3>
        {canAct && !open && <Button size="small" onClick={() => { setList(k.conditions?.length ? k.conditions : [{ message_contains: [] }]); setOpen(true); }}>{n ? "Edit conditions" : "Add a condition"}</Button>}
      </div>
      {!open && (n ? <ul className="muted">{(k.conditions ?? []).map((c, i) => <li key={i}>{[...(c.exception_types ?? []), ...(c.message_contains ?? []).map((x) => `“${x}”`), c.message_regex && `/${c.message_regex}/`].filter(Boolean).join(" · ") || "…"}{c.tasks?.length ? ` (tasks: ${c.tasks.join(", ")})` : ""}</li>)}</ul>
        : <p className="muted">None – incidents join only when the error is the same as the first one.</p>)}
      {open && (
        <>
          {list.map((c, i) => (
            <div key={i} style={{ marginBottom: 10 }}>
              <div className="row"><b>Condition {i + 1}</b>
                <Button size="small" appearance="subtle" onClick={() => setList(list.filter((_, j) => j !== i))}>Remove</Button></div>
              <MatchEditor value={c} onChange={(m) => setList(list.map((x, j) => (j === i ? m : x)))} />
            </div>
          ))}
          <div className="row">
            <Button size="small" onClick={() => setList([...list, { message_contains: [] }])}>Add another</Button>
            <Button appearance="primary" disabled={save.isPending} onClick={() => save.mutate()}>Save conditions</Button>
            <Button appearance="subtle" onClick={() => setOpen(false)}>Cancel</Button>
          </div>
          <ErrorBar error={save.error} />
        </>
      )}
    </div>
  );
}

const T_STATE = { passed: { label: "Passed", color: "success" }, failed: { label: "Failed again", color: "danger" },
                  waiting: { label: "Waiting for rerun", color: "warning" } } as const;

/** L2 put the ticket in "In Testing": who was asked to rerun, who passed or failed, and what happens next. */
function TestingPanel({ k, canAct, onDone }: { k: KnownIssueDetail; canAct: boolean; onDone: () => void }) {
  const t = k.testing;
  const remind = useMutation({ mutationFn: () => api.post<{ users: number }>(`/known-issues/${k.id}/testing-reminder`), onSuccess: onDone });
  if (!t || !t.round) return null;
  const pct = (n: number) => (t.users ? `${Math.round((100 * n) / t.users)}%` : "0%");
  return (
    <div className="card">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h3 style={{ margin: 0 }}>Fix in testing{t.round > 1 ? ` – round ${t.round}` : ""}</h3>
        {canAct && k.status === "in_testing" && t.waiting > 0 && (
          <Button size="small" disabled={remind.isPending} onClick={() => remind.mutate()}
                  title="Emails the users who have not rerun yet (once per day)">
            {remind.isPending ? "Sending…" : `Send reminder to ${t.waiting} user(s)`}</Button>
        )}
      </div>
      <ErrorBar error={remind.error} />
      {remind.data && <MessageBar intent="success"><MessageBarBody>Reminder queued for {remind.data.users} user(s).</MessageBarBody></MessageBar>}
      <p className="muted" style={{ marginTop: 4 }}>
        {t.active ? "In testing" : "Tested"} since {t.started_at ? ago(t.started_at) : "–"}. Each affected user got one email:
        “a fix is ready – please run the task again”. A clean rerun counts as passed; the same error again counts as failed.
      </p>
      <div aria-label="Rerun progress" style={{ display: "flex", height: 10, borderRadius: 5, overflow: "hidden", background: "var(--colorNeutralBackground5, #e6e6e6)", margin: "6px 0 10px" }}>
        <div style={{ width: pct(t.passed), background: "#107c10" }} title={`${t.passed} passed`} />
        <div style={{ width: pct(t.failed), background: "#c50f1f", marginLeft: t.passed && t.failed ? 2 : 0 }} title={`${t.failed} failed`} />
      </div>
      <div className="row">
        <Kpi label="Users asked" value={t.users} /><Kpi label="Passed" value={t.passed} /><Kpi label="Failed" value={t.failed} />
        <Kpi label="Waiting" value={t.waiting} /><Kpi label="Clean reruns" value={t.clean_reruns} />
      </div>
      {k.status === "ready_to_close" && (
        <MessageBar intent="success"><MessageBarBody>
          <b>All {t.users} user(s) passed.</b> The team was emailed to move <JiraLink k={k.jira_key} /> to Done – Genie Pulse does not change the ticket status.
        </MessageBarBody></MessageBar>
      )}
      {k.status === "testing_failed" && (
        <MessageBar intent="error"><MessageBarBody>
          <b>A rerun failed with the same error.</b> The team and the user were emailed. <JiraLink k={k.jira_key} /> stays in In Testing –
          move it back (e.g. In Progress) to rework the fix; the next In Testing starts a new round with new rerun emails.
        </MessageBarBody></MessageBar>
      )}
      {k.status === "in_testing" && (
        <p className="small muted">
          {t.reminded_at ? `Reminder sent ${ago(t.reminded_at)}. ` : "Users who have not rerun get one reminder after 1 business day. "}
          {t.overdue_at ? `Team told ${ago(t.overdue_at)} that users are still waiting – close the ticket by hand when satisfied.`
                        : "After 2 business days the team is told, and closes the ticket by hand."}
        </p>
      )}
      {t.rows.length > 0 && (
        <table className="t">
          <thead><tr><th>User</th><th>Tasks</th><th>Result</th><th>When</th></tr></thead>
          <tbody>
            {t.rows.map((r) => (
              <tr key={r.user_id}>
                <td>{k.user_ids_shown ? <Link to={`/incidents?q=${encodeURIComponent(r.user_id)}`}>{r.user_id}</Link> : r.user_id}</td>
                <td>{r.tasks.join(", ") || "–"}</td>
                <td><Badge color={T_STATE[r.state].color}>{T_STATE[r.state].label}</Badge></td>
                <td className="small">{r.failed_at ? ago(r.failed_at) : r.passed_at ? ago(r.passed_at) : "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

/** Manager setting: which Jira status means "In Testing", and when users / the team are reminded. */
/** An issue grouped automatically that has no ticket yet is not "L2 working" – say what it is. */
function StatusBadge({ k }: { k: KnownIssue }) {
  if (k.status === "confirmed" && !k.jira_key)
    return <Badge color={k.needs_check ? "warning" : "informative"}>{k.needs_check ? "Grouped – check grouping" : "Grouped – no ticket yet"}</Badge>;
  return <Badge color={KI_STATUS[k.status].color}>{KI_STATUS[k.status].label}</Badge>;
}

function GroupingOk({ id, onDone }: { id: number; onDone: () => void }) {
  const m = useMutation({ mutationFn: () => api.post(`/known-issues/${id}/grouping-ok`, {}), onSuccess: onDone });
  return <Button size="small" appearance="primary" disabled={m.isPending} onClick={() => m.mutate()}>Grouping is right</Button>;
}

export function GroupingSettingsCard() {
  const canEdit = useCan("manager");
  const q = useQuery({ queryKey: ["ki-grouping-settings"], queryFn: () => api.get<KiGroupingSettings>("/known-issues/grouping-settings") });
  const [draft, setDraft] = useState<KiGroupingSettings | null>(null);
  const save = useMutation({
    mutationFn: (v: KiGroupingSettings) => api.put<KiGroupingSettings>("/known-issues/grouping-settings", v),
    onSuccess: () => { setDraft(null); q.refetch(); },
  });
  const v = draft ?? q.data;
  if (!v) return <ErrorBar error={q.error} />;
  const num = (key: keyof KiGroupingSettings) => (_: unknown, d: { value: string }) => setDraft({ ...v, [key]: Number(d.value) });
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>Grouping settings</h3>
      <p className="muted">
        Runs with the <b>same rule or the same error</b> are grouped at once (high confidence). Runs whose wording is at least as
        similar as the first number are grouped too but flagged “check grouping”. Between the two numbers Genie Pulse only
        suggests the group to L2. A bot defect seen by enough users gets one Jira ticket by itself.
      </p>
      <ErrorBar error={save.error} />
      <div className="row" style={{ flexWrap: "wrap" }}>
        <Field label="Group if wording similarity ≥"><Input type="number" step={0.01} value={String(v.similar)} disabled={!canEdit} onChange={num("similar")} /></Field>
        <Field label="Suggest to L2 if ≥"><Input type="number" step={0.01} value={String(v.suggest)} disabled={!canEdit} onChange={num("suggest")} /></Field>
        <Field label="Automatic ticket">
          <Switch checked={v.auto_ticket} disabled={!canEdit} label={v.auto_ticket ? "on" : "off"}
                  onChange={(_, d) => setDraft({ ...v, auto_ticket: d.checked })} />
        </Field>
        <Field label="… at users"><Input type="number" value={String(v.auto_ticket_users)} disabled={!canEdit || !v.auto_ticket} onChange={num("auto_ticket_users")} /></Field>
        <Field label="… or runs"><Input type="number" value={String(v.auto_ticket_runs)} disabled={!canEdit || !v.auto_ticket} onChange={num("auto_ticket_runs")} /></Field>
        <Field label="Across bots" hint="A known issue and its ticket are for one bot (any of its tasks). The same problem in other bots is shown under Incidents → Correlation.">
          <span className="muted small">never grouped</span>
        </Field>
        <Field label="Shared code namespaces (comma separated)" hint="Used by Correlation to spot one code fix for several bots" style={{ minWidth: 320 }}>
          <Input value={v.shared_code.join(", ")} disabled={!canEdit}
                 onChange={(_, d) => setDraft({ ...v, shared_code: d.value.split(",").map((x) => x.trim()) })} />
        </Field>
      </div>
      {canEdit && draft && (
        <div className="row" style={{ marginTop: 8 }}>
          <Button appearance="primary" disabled={save.isPending}
                  onClick={() => save.mutate({ ...draft, shared_code: draft.shared_code.filter(Boolean) })}>Save</Button>
          <Button onClick={() => setDraft(null)}>Cancel</Button>
        </div>
      )}
    </div>
  );
}

export function TestingSettingsCard() {
  const canEdit = useCan("manager");
  const q = useQuery({ queryKey: ["ki-testing-settings"], queryFn: () => api.get<KiTestingSettings>("/known-issues/testing-settings") });
  const [draft, setDraft] = useState<KiTestingSettings | null>(null);
  const save = useMutation({
    mutationFn: (v: KiTestingSettings) => api.put<KiTestingSettings>("/known-issues/testing-settings", v),
    onSuccess: () => { setDraft(null); q.refetch(); },
  });
  const v = draft ?? q.data;
  if (!v) return <ErrorBar error={q.error} />;
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>In Testing settings</h3>
      <p className="muted">When a known issue's ticket reaches one of these Jira statuses, the affected users are asked to rerun.</p>
      <ErrorBar error={save.error} />
      <div className="row">
        <Field label="Jira status name(s), comma separated">
          <Input value={v.testing_statuses.join(", ")} disabled={!canEdit}
                 onChange={(_, d) => setDraft({ ...v, testing_statuses: d.value.split(",").map((x) => x.trim()) })} />
        </Field>
        <Field label="User reminder after (business days)">
          <Input type="number" value={String(v.reminder_business_days)} disabled={!canEdit}
                 onChange={(_, d) => setDraft({ ...v, reminder_business_days: Number(d.value) })} />
        </Field>
        <Field label="Tell the team after (business days)">
          <Input type="number" value={String(v.team_notice_business_days)} disabled={!canEdit}
                 onChange={(_, d) => setDraft({ ...v, team_notice_business_days: Number(d.value) })} />
        </Field>
      </div>
      {canEdit && draft && (
        <div className="row" style={{ marginTop: 8 }}>
          <Button appearance="primary" disabled={save.isPending}
                  onClick={() => save.mutate({ ...draft, testing_statuses: draft.testing_statuses.filter(Boolean) })}>Save</Button>
          <Button onClick={() => setDraft(null)}>Cancel</Button>
        </div>
      )}
    </div>
  );
}

/** Why these runs are one known issue: the shared cause, and the error texts grouped under it. */
function WhyGrouped({ k }: { k: KnownIssueDetail }) {
  const g = k.grouping;
  if (!g) return null;
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>Why these runs are grouped</h3>
      <p>{g.reason}</p>
      <table className="t"><tbody>
        <tr><th>Common error</th><td className="mono"><Masked text={g.common_error || "–"} /></td></tr>
        {g.rule_id && <tr><th>Known-error rule</th><td className="mono">{g.rule_id}</td></tr>}
        <tr><th>Spread</th><td>{k.runs} run(s) · {k.users} user(s) · {g.tasks} task(s)</td></tr>
        <tr><th>Diagnosed as</th><td>{Object.entries(g.categories).map(([c, n]) => `${CATEGORY[c as keyof typeof CATEGORY]?.label ?? c} (${n})`).join(", ") || "–"}</td></tr>
        {g.extra_conditions > 0 && <tr><th>Extra conditions</th><td>{g.extra_conditions} condition(s) added by L2 (below)</td></tr>}
      </tbody></table>
      {(k.by_task?.length ?? 0) > 0 && <>
        <h4 style={{ marginBottom: 4 }}>By bot and task <Hint text="The same breakdown is in the Jira ticket's Users Affected section, with the employee numbers (no names or e-mail addresses)." /></h4>
        <div className="table-scroll"><table className="t"><thead><tr><th>Bot</th><th>Task</th><th>Users</th><th>Failed runs</th><th>First seen</th><th>Last seen</th></tr></thead><tbody>
          {k.by_task!.map((r) => <tr key={`${r.bot}/${r.task}`}>
            <td>{r.bot || "–"}</td><td>{r.task || "–"}</td>
            <td title={r.users.join(", ")}>{r.user_count}</td><td>{r.runs}</td>
            <td className="nowrap">{new Date(r.first).toLocaleString()}</td><td className="nowrap">{new Date(r.last).toLocaleString()}</td>
          </tr>)}
          {k.by_task!.length > 1 && <tr><th>Total</th><th>{k.by_task!.length} tasks</th><th>{k.users}</th><th>{k.runs}</th><td /><td /></tr>}
        </tbody></table></div>
      </>}
      {g.variants.length > 1 && <>
        <h4 style={{ marginBottom: 4 }}>Error texts in this group</h4>
        <table className="t"><thead><tr><th>Error</th><th>Runs</th></tr></thead><tbody>
          {g.variants.map((v, n) => <tr key={n}><td className="mono"><Masked text={`${v.exception_type}${v.message ? `: ${v.message}` : ""}`} /></td><td>{v.runs}</td></tr>)}
        </tbody></table>
      </>}
    </div>
  );
}

function RelatedKis({ id }: { id: number }) {
  const q = useQuery({ queryKey: ["ki-related", id], queryFn: () => api.get<{ id: number; bot: string; title: string; jira_key: string; status: string; by: string; note: string }[]>(`/known-issues/${id}/related`) });
  if (!q.data?.length) return null;
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>Same root cause in other bots <Hint text="L2 marked these as the same root cause under Incidents → Correlation. Each stays its own known issue and Jira ticket." /></h3>
      <ul className="plain">{q.data.map((r) => (
        <li key={r.id}><Link to={`/incidents/known/${r.id}`}>KI-{r.id}</Link> · {r.bot} · {r.title}{r.jira_key && <> · <JiraLink k={r.jira_key} /></>}
          <span className="muted small"> – marked by {r.by}{r.note ? `: ${r.note}` : ""}</span></li>))}</ul>
    </div>);
}

const VERDICT = {
  correct: { label: "L1 answer correct", color: "success" },
  partial: { label: "L1 answer partly right – steps added", color: "warning" },
  wrong: { label: "L1 answer wrong – corrected", color: "danger" },
} as const;

function L1Check({ k, canAct, onDone }: { k: KnownIssueDetail; canAct: boolean; onDone: () => void }) {
  const answers = k.l1_answers ?? [];
  const c = k.l1_check;
  const [edit, setEdit] = useState(false);
  const [verdict, setVerdict] = useState<"correct" | "wrong" | "partial">("correct");
  const [cat, setCat] = useState<string>("");
  const [steps, setSteps] = useState("");
  const [note, setNote] = useState("");
  const [approve, setApprove] = useState(true);
  const m = useMutation({
    mutationFn: () => api.post(`/known-issues/${k.id}/l1-check`, {
      verdict, corrected_category: verdict === "wrong" ? cat : "", note, approve, overwrite: !!c,
      steps: steps.split("\n").map((x) => x.trim()).filter(Boolean).slice(0, 5),
    }),
    onSuccess: () => { setEdit(false); onDone(); },
  });
  if (!answers.length) return null;
  const top = answers[0];
  const open = canAct && (!c || edit);
  return (
    <div className="card">
      <div className="row">
        <h3 style={{ margin: 0 }}>L1 answer check</h3>
        {c ? <Badge color={VERDICT[c.verdict].color}>{VERDICT[c.verdict].label}</Badge> : <Badge color="warning">Not checked yet</Badge>}
        <Hint text="Judge once whether the L1 answer users got is right. The verdict is applied to every run in this known issue (and to runs that join it later) and feeds the accuracy figure." />
      </div>
      <p className="muted">
        {answers.length === 1 ? `All ${top.runs} run(s) got the same L1 answer:` :
          `The runs got ${answers.length} different L1 answers – the most common one (${top.runs} run(s)) is shown first:`}
      </p>
      {answers.map((a, n) => (
        <div key={n} style={{ borderLeft: "3px solid var(--colorNeutralStroke1)", paddingLeft: 10, marginBottom: 10 }}>
          <div className="row">
            <b>{a.title || "(no title)"}</b>
            <Badge color={CATEGORY[a.category]?.color}>{CATEGORY[a.category]?.label ?? a.category}</Badge>
            <Badge appearance="outline">answered by {SOURCE[a.source] ?? a.source}</Badge>
            <span className="muted">{a.runs} run(s) · <Link to={`/incidents/${a.incident_id}`}>example #{a.incident_id}</Link></span>
          </div>
          {a.message && <p style={{ margin: "4px 0" }}><Masked text={a.message} /></p>}
          {a.user_steps.length > 0 && <ol style={{ margin: "4px 0" }}>{a.user_steps.map((x, i) => <li key={i}><Masked text={x} /></li>)}</ol>}
        </div>
      ))}
      {c && !edit && (
        <MessageBar intent={c.verdict === "wrong" ? "warning" : "success"}><MessageBarBody>
          Checked by {c.by} on {ago(c.at)}.
          {c.verdict === "wrong" && ` Correct category: ${CATEGORY[c.corrected_category as Category]?.label ?? c.corrected_category}.`}
          {c.steps.length > 0 && " The corrected steps are now the workaround users see."}
          {c.approved && c.approved.length > 0 && " Saved as the answer for this error, so new runs get it straight away."}
          {c.note && <> Note: <Masked text={c.note} /></>}
          {canAct && <> <Button size="small" appearance="transparent" onClick={() => { setEdit(true); setVerdict(c.verdict); setCat(c.corrected_category); setSteps(c.steps.join("\n")); setNote(c.note); }}>Change</Button></>}
        </MessageBarBody></MessageBar>
      )}
      {open && (
        <div style={{ display: "grid", gap: 8, maxWidth: 640 }}>
          <div className="row">
            {(["correct", "partial", "wrong"] as const).map((v) => (
              <Button key={v} appearance={verdict === v ? "primary" : "secondary"} onClick={() => setVerdict(v)}>
                {{ correct: "✓ Correct", partial: "Partly right", wrong: "✗ Wrong" }[v]}
              </Button>
            ))}
          </div>
          {verdict === "wrong" && (
            <Field label="Correct category" required>
              <Dropdown placeholder="Choose…" value={cat ? CATEGORY[cat as Category]?.label : ""} selectedOptions={cat ? [cat] : []}
                onOptionSelect={(_, d) => setCat(d.optionValue ?? "")}>
                {Object.entries(CATEGORY).map(([v, x]) => <Option key={v} value={v}>{x.label}</Option>)}
              </Dropdown>
            </Field>
          )}
          {verdict !== "correct" && (
            <Field label="Corrected steps for users (one per line, up to 5)" required
              hint="Replaces the workaround users see for this known issue. Personal data is masked.">
              <Textarea value={steps} onChange={(_, d) => setSteps(d.value)} rows={4} />
            </Field>
          )}
          <Field label="Note (optional)"><Input value={note} onChange={(_, d) => setNote(d.value)} /></Field>
          <Switch checked={approve} onChange={(_, d) => setApprove(d.checked)}
            label="Save as the answer for this error – new runs get it straight away (no AI cost)" />
          {m.error && <ErrorBar error={m.error} />}
          <div className="row">
            <Button appearance="primary" disabled={m.isPending || (verdict === "wrong" && !cat) || (verdict !== "correct" && !steps.trim())}
              onClick={() => m.mutate()}>Save check for all {k.runs} run(s)</Button>
            {edit && <Button onClick={() => setEdit(false)}>Cancel</Button>}
          </div>
        </div>
      )}
    </div>
  );
}

function RerunsOk({ k, canAct, onDone }: { k: KnownIssueDetail; canAct: boolean; onDone: () => void }) {
  const m = useMutation({ mutationFn: (action: "close" | "jira" | "intermittent" | "keep") => api.post(`/known-issues/${k.id}/reruns-ok`, { action }), onSuccess: onDone });
  const wa = useMutation({ mutationFn: () => api.post(`/known-issues/${k.id}/rerun-workaround`, {}), onSuccess: onDone });
  const r = k.reruns;
  if (!r) return null;
  const suggest = k.suggest_rerun_workaround && canAct ? (
    <div className="card">
      <div className="row"><h3 style={{ margin: 0 }}>Suggested workaround</h3>
        <Badge color="informative">{k.recovered} user run(s) worked on rerun</Badge></div>
      <p>Several users got past this problem by simply running the task again. Tell the next users to try that first?</p>
      <p className="muted">“Run the task once more – this problem often clears on a second run.” is added to the workaround users see.</p>
      <Button appearance="primary" disabled={wa.isPending} onClick={() => wa.mutate()}>Add as workaround for users</Button>
      {wa.error && <ErrorBar error={wa.error} />}
    </div>
  ) : null;
  const done = k.status === "l1_resolved" || k.status === "reruns_ok";
  if (!done) {
    if (!r.pairs || !["proposed", "confirmed"].includes(k.status)) return suggest;
    const open = k.status === "confirmed" && !!k.jira_key;
    return (
      <>
        <div className="card">
          <div className="row"><h3 style={{ margin: 0 }}>Reruns</h3>
            <Hint text={open ? "Ticket open, no fix released: a user whose task runs OK again is 'recovered' (still listed in Jira, marked recovered). When every user has recovered and nothing failed for 2 business days, L2 is asked whether it is intermittent."
              : "Per user and task: did the user's latest rerun after the failure pass? When all pass, L2 is asked to close the issue."} /></div>
          <p className="muted">{r.ok} of {r.pairs} user/task pair(s) {open ? "recovered" : "reran OK"} · {r.failed} failed again · {r.pending} not rerun yet.
            {open && r.all_ok && " Everyone has recovered – waiting 2 business days without a new failure before asking L2."}</p>
        </div>
        {suggest}
      </>
    );
  }
  const c = k.rerun_check;
  if (k.status === "reruns_ok" && c?.intermittent) {
    return (
      <>
        <div className="card">
          <div className="row"><h3 style={{ margin: 0 }}>Looks intermittent</h3>
            <Badge color="success">{r.users} user(s) recovered without a fix</Badge></div>
          <p>Every affected user ran the task again successfully while <JiraLink k={k.jira_key} /> was open and no fix had been
            released, and nothing has failed for 2 business days. {r.runs} failed run(s) were grouped here before.</p>
          {c.l2 === "intermittent" ? (
            <MessageBar intent="success"><MessageBarBody>
              Closed as intermittent by {c.l2_by}{c.l2_at && ` ${ago(c.l2_at)}`}. A comment was added – move <JiraLink k={k.jira_key} /> to Done
              in Jira (Genie Pulse does not change ticket status). Users are not emailed again.
            </MessageBarBody></MessageBar>
          ) : canAct && (
            <div className="row">
              <Button appearance="primary" disabled={m.isPending} onClick={() => m.mutate("intermittent")}>Close as intermittent</Button>
              <Button disabled={m.isPending} onClick={() => m.mutate("keep")}>Keep open</Button>
              <Hint text="Close as intermittent adds a comment asking to move the ticket to Done. Keep open: you are asked again only if the problem comes back and everyone recovers again." />
            </div>
          )}
          {m.error && <ErrorBar error={m.error} />}
        </div>
        {suggest}
      </>
    );
  }
  return (
    <div className="card">
      <div className="row">
        <h3 style={{ margin: 0 }}>All affected users reran OK</h3>
        <Badge color="success">{r.users} user(s) · {r.tasks} task(s)</Badge>
      </div>
      <p>
        Every affected user ran the task again without the error after the L1 resolution
        {c?.at && ` (since ${ago(c.at)})`}. {r.runs} failed run(s) were grouped here before.
      </p>
      {k.status === "reruns_ok" ? (
        <MessageBar intent="success"><MessageBarBody>
          The team was emailed and a counts-only comment was added to <JiraLink k={k.jira_key} />. Review it and move it to Done in Jira –
          Genie Pulse does not change the ticket status. When it reaches Done this issue closes, and users are not emailed again.
        </MessageBarBody></MessageBar>
      ) : (
        <>
          <p className="muted">No Jira ticket exists yet. Decide whether one is needed. Either way the L1 answer is marked correct
            (unless you already checked it below).</p>
          {canAct && (
            <div className="row">
              <Button appearance="primary" disabled={m.isPending} onClick={() => m.mutate("close")}>Close – no ticket needed</Button>
              <Button disabled={m.isPending} onClick={() => m.mutate("jira")}>Raise Jira for the record</Button>
              <Hint text="Raise one for repeat user-side problems the bot should handle itself (e.g. a locked file). The ticket gets the standard layout and a rerun summary; the team is emailed to review and close it." />
            </div>
          )}
        </>
      )}
      {m.error && <ErrorBar error={m.error} />}
    </div>
  );
}
