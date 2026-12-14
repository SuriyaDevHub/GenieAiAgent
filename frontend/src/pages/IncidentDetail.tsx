import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Field, Input, MessageBar, MessageBarBody } from "@fluentui/react-components";
import { useCan } from "../api/auth";
import { api, IncidentDetail as Detail, Meta } from "../api/client";
import { answeredColor, CATEGORY, NEXT_STEP, RERUN, SOURCE, STATE, TERMS } from "./catalog";
import { AnswerProof, Decision, Progress } from "./IncidentDecision";
import { CountChips, ErrorBar, Hint, JiraLink, Masked } from "./common";
import Notifications from "./Notifications";
import { KI_STATUS, MoveOut } from "./KnownIssues";
import { KnownIssue } from "../api/client";

export default function IncidentDetail() {
  const { id } = useParams();
  const canAct = useCan("admin");
  const q = useQuery({ queryKey: ["incident", id], queryFn: () => api.get<Detail>(`/incidents/${id}`) });
  const i = q.data;
  if (q.error) return <ErrorBar error={q.error} />;
  if (!i) return null;
  const d = i.decision;
  const answer = i.answered_by ?? SOURCE[i.source] ?? i.source;
  return (
    <>
      <div className="row" style={{ marginBottom: 8 }}><Link to="/incidents">← Incidents</Link></div>
      <div className="card">
        <div className="row">
          <h2 style={{ margin: 0 }}>#{i.id} · {i.bot || "unknown bot"}{i.task ? ` – ${i.task}` : ""}</h2>
          <Badge color={CATEGORY[i.category].color}>{CATEGORY[i.category].label}</Badge>
          <Badge appearance="filled" color={answeredColor(answer)}>
            Answered by: {answer}{i.rule_id ? ` · ${i.rule_id}` : ""}</Badge>
          <Badge appearance="tint" color={STATE[i.state]?.color ?? "subtle"}>{STATE[i.state]?.label ?? i.state}</Badge>
        </div>
        <Progress state={i.state} reviewed={!!i.review.verdict} />
        {!!i.trace?.length && (
          <div className="trace"><strong>How it was answered: </strong>
            {i.trace.map((t, n) => <span key={n} className="trace-step">{t}</span>)}
            <span className="trace-step final">→ {answer}</span></div>
        )}
        <div className="next"><strong>What happens next: </strong>{NEXT_STEP[i.state] ?? ""}
          {i.state === "CLOSED" && i.closed_reason ? ` Reason: ${i.closed_reason}.` : ""}</div>
        {i.known_issue_id ? <KnownIssueBox kiId={i.known_issue_id} incidentId={i.id} canAct={canAct} /> : null}
        <p className="muted">
          {i.user_id && <>User <strong className="mono">{i.user_id}</strong>{i.user_id !== "hidden" &&
            <> (<Link to={`/incidents?q=${encodeURIComponent(i.user_id)}`}>all incidents of this user</Link>)</>} · </>}
          Run {i.run_id} · {ORIGIN[i.origin] ?? i.origin} · {new Date(i.created_at).toLocaleString()} ·
          {" "}{i.tokens ? `${i.tokens} AI tokens ($${i.cost_usd.toFixed(4)})` : "no AI cost"}{i.status_written ? " · answer sent to GenieGuard" : ""}
        </p>
        <div className="grid2">
          <div>
            <h3>What the user sees</h3>
            <div className="card" style={{ background: "#fafafa" }}>
              {d.ai_generated && <Badge color="warning" style={{ marginBottom: 6 }}>AI suggestion – not checked by L2 yet</Badge>}
              <div style={{ fontWeight: 600 }}><Masked text={d.title} /></div>
              <p><Masked text={d.message} /></p>
              {d.user_steps.length > 0 && <ol>{d.user_steps.map((s, n) => <li key={n}><Masked text={s} /></li>)}</ol>}
              <div className="muted">Who fixes it: {d.owner}</div>
              {d.dependency_incident && <div className="muted">Outage #{d.dependency_incident.id}: {d.dependency_incident.dependency}</div>}
            </div>
          </div>
          <div>
            <h3>What the rules decided</h3>
            <table className="t"><tbody>
              <tr><th>Rerun</th><td>{RERUN[i.rerun.mode ?? "none"]}{i.rerun.allowed ? " · safe to rerun" : ""}<div className="muted">{i.rerun.reason}</div></td></tr>
              <tr><th>Ticket for L2</th><td>{i.ticket.recommended ? (i.ticket.auto_submit ? "Yes – submitted automatically (unattended run)" : "Yes – after the user reviews it") : "No – the user can fix this"}</td></tr>
              <tr><th>Write step reached<Hint text={TERMS.write_step} /></th><td>{i.run?.write_step_reached ? "Yes – no automatic rerun" : "No"}</td></tr>
              <tr><th>Last step</th><td><Masked text={i.run?.last_step || "–"} /></td></tr>
              {i.run?.parent_run_id && <tr><th>Rerun of</th><td className="mono">{i.run.parent_run_id}</td></tr>}
              {i.verified_answer && (
                <tr><th>Approved answer<Hint text={TERMS.proven} /></th><td><AnswerProof va={i.verified_answer} /></td></tr>
              )}
            </tbody></table>
            {i.evidence.notes.length > 0 && <p className="muted">Notes: {i.evidence.notes.join(" · ")}</p>}
          </div>
        </div>
      </div>

      {canAct ? <Decision detail={i} /> : <ReadOnlyNote />}
      {canAct && <FollowUp detail={i} />}
      {canAct && <TicketPreview detail={i} />}

      <div className="card">
        <details className="fold" open={!canAct}>
          <summary>Evidence from the log <span className="muted">– error, similar past tickets and the masked log excerpt</span></summary>
          {i.evidence.technical_summary && <p className="muted">Technical summary: <Masked text={i.evidence.technical_summary} /></p>}
          <p className="muted">Personal data hidden before anything left the server: <CountChips counts={i.evidence.masking_counts} /></p>
          {i.evidence.groups.map((g) => (
            <div key={g.signature} className="card" style={{ background: "#fdf3f4" }}>
              <div className="row"><strong>{g.exception_type || "Error"}</strong><Badge>{g.occurrences}×</Badge>
                <span className="mono">signature {g.signature.slice(0, 12)}</span><Hint text={TERMS.signature} /></div>
              <div className="mono"><Masked text={g.normalised_message} /></div>
              {g.frames.length > 0 && <div className="mono muted">{g.frames.map((f) => `at ${f}`).join("\n")}</div>}
            </div>
          ))}
          {i.evidence.similar.length > 0 && (
            <>
              <h4>Similar past tickets</h4>
              <ul>{i.evidence.similar.map((s) => (
                <li key={s.jira_key}><JiraLink k={s.jira_key} /> · {s.band} match ({s.score.toFixed(2)}) · <Masked text={s.summary} />
                  {s.fix && <div className="muted">{s.tier === "A" ? "Verified fix" : "Unverified fix (L2 only, not shown to the user)"}: <Masked text={s.fix} /></div>}
                </li>))}</ul>
            </>
          )}
          <h4>Log excerpt</h4>
          <div className="logview mono">
            {i.evidence.log_excerpt.map((l) => (
              <div className="logline" key={l.line}>
                <span className="muted">{l.line}</span><span className={`lvl-${l.level}`}>{l.level}</span><span><Masked text={l.text} /></span>
              </div>
            ))}
          </div>
        </details>
      </div>
      {canAct && <Notifications incidentId={i.id} />}
    </>
  );
}

const ORIGIN: Record<string, string> = { guard: "from GenieGuard", log_fallback: "from the bot log folder", replay: "replayed log" };

const TICKET_STATUS: Record<string, string> = {
  pending: "waiting to be raised", raised: "raised in Jira", linked: "added to an open ticket",
  handled: "raised by hand", rejected: "rejected", failed: "Jira creation failed",
};

const OUTCOME: Record<string, string> = {
  success: "Rerun succeeded – the advice fixed it",
  failed: "Rerun failed again – the advice did not fix it",
  not_rerun: "No rerun – closed automatically",
};

function FollowUp({ detail }: { detail: Detail }) {
  const qc = useQueryClient();
  const refresh = () => ["incident", "review", "incidents"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
  const t = detail.ticket_request;
  const [jira, setJira] = useState(t?.jira_key ?? "");
  const [tnote, setTnote] = useState(t?.note ?? "");
  const [reason, setReason] = useState("");
  const [closing, setClosing] = useState(false);
  const ticket = useMutation({
    mutationFn: (status: string) => api.post(`/ticket-requests/${t!.id}`, { status, jira_key: jira.trim().toUpperCase(), note: tnote }),
    onSuccess: refresh,
  });
  const close = useMutation({ mutationFn: () => api.post(`/incidents/${detail.id}/close`, { reason }),
                              onSuccess: () => { setClosing(false); refresh(); } });
  const createJira = useMutation({ mutationFn: () => api.post(`/ticket-requests/${t!.id}/jira`, {}),
                                   onSuccess: () => { refresh(); qc.invalidateQueries({ queryKey: ["notifications"] }); } });
  const prev = (detail.outcome as { previous?: { result?: string } } | null)?.previous;
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>Follow-up <span className="muted" style={{ fontWeight: "normal" }}>– did the advice work, and is there a ticket?</span></h3>
      <table className="t"><tbody>
        <tr><th style={{ width: 160 }}>Fix check</th><td>{detail.outcome?.result
          ? <>{OUTCOME[detail.outcome.result]}<div className="muted">{TRIGGER[detail.outcome.trigger] ?? detail.outcome.trigger}{detail.outcome.rerun_run_id ? ` · run ${detail.outcome.rerun_run_id}` : ""} · {new Date(detail.outcome.at).toLocaleString()}</div></>
          : <span className="muted">Waiting for the next run of this task by the same user
              {detail.origin === "log_fallback" ? " (the next log in the bot log folder counts as the rerun)" : ""}.
              {prev?.result === "failed" ? " The first rerun had failed; L2 has changed the answer since." : ""}</span>}</td></tr>
        <tr><th>Ticket request</th><td>{t
          ? <>{t.source === "auto" ? "Automatic (unattended run)" : "Requested by the user"} · {t.urgency} · <strong>{TICKET_STATUS[t.status] ?? t.status}</strong>
              {t.jira_key && <> · <JiraLink k={t.jira_key} /></>}
              {t.jira && <div className="muted">Jira: {t.jira.status || "–"}{t.jira.assignee ? ` · picked up by ${t.jira.assignee}` : " · not picked up yet"}
                {t.jira.resolution ? ` · ${t.jira.resolution}` : ""}{t.jira.occurrences > 1 ? ` · ${t.jira.occurrences} occurrences` : ""}</div>}
              {t.jira_error && <div style={{ color: "#a4262c" }}>Jira: {t.jira_error} (attempt {t.jira_attempts})</div>}
              {t.comments && <div className="muted">User comments: <Masked text={t.comments} /></div>}</>
          : <span className="muted">None – the user has not asked for a ticket.</span>}</td></tr>
        {detail.state === "CLOSED" && <tr><th>Closed</th><td>{detail.closed_reason}{detail.closed_at ? <span className="muted"> · {new Date(detail.closed_at).toLocaleString()}</span> : null}</td></tr>}
      </tbody></table>
      {t && t.jira_enabled && ["pending", "failed"].includes(t.status) && (
        <div className="row" style={{ marginTop: 8 }}>
          <Button appearance="primary" disabled={createJira.isPending} onClick={() => createJira.mutate()}>
            {t.status === "failed" || t.jira_attempts ? "Retry creating in Jira" : "Create in Jira"}</Button>
          <span className="muted">{t.jira_create_mode === "auto" && t.status === "pending" ? "Will be created automatically within a minute." : "Duplicates of an open ticket are linked, not created."}</span>
        </div>
      )}
      <ErrorBar error={createJira.error} />
      {t && ["pending", "failed"].includes(t.status) && (
        <>
          <h4>{t.jira_enabled ? "Or record a ticket raised by hand" : "Raise in Jira"}</h4>
          <p className="muted">{t.jira_enabled ? "If you created the ticket yourself, record its key – the user is told and the ticket is tracked." : "Jira integration is off: create the ticket in the Genie L2 project, then record its key here. The user is emailed."}</p>
          <div className="row">
            <Field label="Jira key"><Input placeholder="GEN-123" value={jira} onChange={(_, o) => setJira(o.value)} /></Field>
            <Field label="Note"><Input value={tnote} onChange={(_, o) => setTnote(o.value)} /></Field>
          </div>
          <div className="row" style={{ marginTop: 8 }}>
            <Button appearance="primary" disabled={!jira.trim() || ticket.isPending} onClick={() => ticket.mutate("handled")}>Mark raised</Button>
            <Button disabled={ticket.isPending} onClick={() => ticket.mutate("rejected")}>Reject (not a bot issue)</Button>
          </div>
          <ErrorBar error={ticket.error} />
        </>
      )}
      {detail.state !== "CLOSED" && detail.state !== "RESOLVED" && (
        closing ? (
          <div style={{ marginTop: 12 }}>
            <MessageBar intent="warning"><MessageBarBody>
              Usually not needed: the rerun settles this incident by itself, and it closes after 2 days without a rerun. Close by
              hand only for duplicates or test runs. If the user's rerun fails within 2 days, it reopens as “Advice did not fix it”.
            </MessageBarBody></MessageBar>
            <div className="row" style={{ marginTop: 8 }}>
              <Input placeholder="Reason, e.g. duplicate of #12 / test run" value={reason} onChange={(_, o) => setReason(o.value)} style={{ minWidth: 320 }} />
              <Button appearance="primary" disabled={reason.trim().length < 3 || close.isPending} onClick={() => close.mutate()}>Close incident</Button>
              <Button onClick={() => setClosing(false)}>Cancel</Button>
            </div>
          </div>
        ) : <div style={{ marginTop: 12 }}><Button size="small" appearance="subtle" onClick={() => setClosing(true)}>Close by hand…</Button>
          <Link to={`/intake/rules?from_incident=${detail.id}`} style={{ marginLeft: 12, fontSize: 13 }} title="Pre-fills a rule from this error, for the next time it happens">Make a rule from this</Link></div>
      )}
      <ErrorBar error={close.error} />
    </div>
  );
}

const TRIGGER: Record<string, string> = {
  "next log": "Found from the user's next log of this task", timeout: "No rerun within 2 days",
};

type Preview = {
  draft: boolean; recommended: boolean; duplicate_of: string | null; project: string; issue_type: string;
  jira_enabled: boolean; summary: string; description: string; labels: string[]; priority: string;
  components: string[]; unmask_types: string[]; attach_raw_log: boolean; epic: string;
};

function TicketPreview({ detail }: { detail: Detail }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(detail.ticket?.recommended ?? false);
  const meta = useQuery({ queryKey: ["meta"], queryFn: () => api.get<Meta>("/meta") });
  const p = useQuery({ queryKey: ["ticket-preview", detail.id], enabled: open,
                       queryFn: () => api.get<Preview>(`/incidents/${detail.id}/ticket-preview`) });
  const simulate = useMutation({
    mutationFn: () => api.post(`/intake/simulate-submission/${detail.id}`, {}),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["incident", String(detail.id)] });
                       qc.invalidateQueries({ queryKey: ["ticket-preview", detail.id] }); },
  });
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    if (!p.data) return;
    await navigator.clipboard.writeText(`${p.data.summary}\n\n${p.data.description}`);
    setCopied(true); setTimeout(() => setCopied(false), 1500);
  };
  const v = p.data;
  return (
    <div className="card">
      <div className="row">
        <h3 style={{ margin: 0 }}>L2 ticket preview</h3>
        {v && (v.draft ? <Badge appearance="outline">draft – not requested yet</Badge> : <Badge color="informative">requested</Badge>)}
        {v && !v.recommended && <Badge color="warning">rules don't recommend a ticket for this category</Badge>}
        {v?.duplicate_of && <Badge color="important">would be added to open ticket {v.duplicate_of}</Badge>}
        <Button size="small" onClick={() => setOpen(!open)}>{open ? "Hide" : "Show"}</Button>
      </div>
      {open && <ErrorBar error={p.error} />}
      {open && v && (
        <>
          <table className="t" style={{ marginTop: 8 }}><tbody>
            <tr><th>Project / type</th><td>{v.project || <span className="muted">(GENIE_JIRA_PROJECT_KEY not set)</span>} · {v.issue_type}{v.priority ? ` · priority ${v.priority}` : ""}{v.components.length ? ` · ${v.components.join(", ")}` : ""}{v.epic ? ` · under epic ${v.epic}` : ""}</td></tr>
            <tr><th>Summary</th><td><strong><Masked text={v.summary} /></strong></td></tr>
            <tr><th>Labels</th><td className="mono">{v.labels.join("  ")}</td></tr>
          </tbody></table>
          <h4>Description (Jira format)</h4>
          <div className="logview mono" style={{ whiteSpace: "pre-wrap" }}><Masked text={v.description} /></div>
          <MessageBar intent="info" style={{ marginTop: 8 }}><MessageBarBody>
            This preview keeps everything masked. In the real ticket the failed items' business ids
            ({v.unmask_types.join(", ") || "none"}) are shown with their real values from the raw log (decision D-16);
            all other personal data stays masked{v.attach_raw_log ? ", and the raw log is attached" : ""}.
          </MessageBarBody></MessageBar>
          <div className="row" style={{ marginTop: 8 }}>
            <Button onClick={copy}>{copied ? "Copied" : "Copy summary + description"}</Button>
            {v.draft && meta.data && meta.data.env !== "prod" && (
              <Button appearance="primary" disabled={simulate.isPending} onClick={() => simulate.mutate()}>
                Simulate user "Raise ticket" (dev/UAT)</Button>
            )}
            <span className="muted">
              {v.draft ? "Normally created when the user clicks Raise ticket in GenieGuard, or automatically for unattended runs."
                       : v.jira_enabled ? "Create it from the Follow-up panel above." : "Jira integration is off: copy this into Jira by hand, then record the key in Follow-up."}
            </span>
          </div>
          <ErrorBar error={simulate.error} />
        </>
      )}
    </div>
  );
}

function ReadOnlyNote() {
  return <div className="card muted">View only – reviewing, tickets and follow-up are done by the L2 / bot team (admin role).</div>;
}

function KnownIssueBox({ kiId, incidentId, canAct }: { kiId: number; incidentId: number; canAct: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["known-issue", kiId], queryFn: () => api.get<KnownIssue>(`/known-issues/${kiId}`) });
  const k = q.data;
  if (!k) return null;
  return (
    <MessageBar intent={k.status === "confirmed" ? "warning" : "info"} style={{ marginTop: 8 }}>
      <MessageBarBody>
        Part of <Link to={`/incidents/known/${k.id}`}>known issue KI-{k.id}</Link> ({KI_STATUS[k.status].label}
        {k.jira_key ? <> · <JiraLink k={k.jira_key} /></> : ""}) – {k.runs} runs, {k.users} users. <Link to={`/incidents?known_issue=${k.id}`}>See all</Link>
        {canAct && <> · <MoveOut incidentId={incidentId} onDone={() => { qc.invalidateQueries({ queryKey: ["incident"] }); qc.invalidateQueries({ queryKey: ["known-issue", kiId] }); }} /></>}
      </MessageBarBody>
    </MessageBar>
  );
}
