import { fmt, pcTime, When } from "../time";
import LogDownload from "./LogDownload";
import { StageBadge } from "./StageBadge";
import { ReactNode, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DecisionPath, Journey, NextAction } from "./pulse/JourneyBits";
import { Badge, Button, Field, Input, MessageBar, MessageBarBody, Tab, TabList } from "@fluentui/react-components";
import { useCan } from "../api/auth";
import { api, IncidentDetail as Detail, Meta } from "../api/client";
import { answeredColor, CATEGORY, NEXT_STEP, RERUN, SOURCE, STATE, TERMS } from "./catalog";
import { AnswerProof, Decision, Progress } from "./IncidentDecision";
import { ownerText, PlainCheck, UserPreview } from "./PlainText";
import { CountChips, ErrorBar, Hint, JiraLink, Masked } from "./common";
import Notifications from "./Notifications";
import { KI_STATUS, MoveOut } from "./KnownIssues";
import { KnownIssue, L2Suggestion } from "../api/client";

type DetailTab = "resolution" | "impact" | "timeline" | "evidence" | "similar" | "ticket" | "notes";

/** One incident: header with status and key numbers, tabs for the details, and the L1 assistant column. */
const RUN_RESULT: Record<string, string> = { completed: "Completed", partial: "Partially completed", failed: "Failed",
  hung: "Stopped – not responding", lost: "Lost contact", cancelled: "Cancelled by the user" };

export default function IncidentDetail({ id: propId, backTo = "/incidents" }: { id?: string; backTo?: string }) {
  const params = useParams();
  const id = propId ?? params.id;
  const canAct = useCan("admin");
  const [tab, setTab] = useState<DetailTab>("resolution");
  const q = useQuery({ queryKey: ["incident", id], queryFn: () => api.get<Detail>(`/incidents/${id}`) });
  const ki = useQuery({ queryKey: ["known-issue", q.data?.known_issue_id], enabled: !!q.data?.known_issue_id,
    queryFn: () => api.get<KnownIssue>(`/known-issues/${q.data!.known_issue_id}`) });
  const i = q.data;
  if (q.error) return <ErrorBar error={q.error} />;
  if (!i) return <div className="card muted">Loading incident #{id}…</div>;
  const d = i.decision;
  const answer = i.answered_by ?? SOURCE[i.source] ?? i.source;
  const k = ki.data;
  const jiraKey = i.jira?.key || i.ticket_request?.jira_key || k?.jira_key || "";
  const jiraStatus = i.jira?.status || i.ticket_request?.jira?.status || "";
  const tabs: { k: DetailTab; label: string; show: boolean }[] = [
    { k: "resolution", label: "Resolution", show: true },
    { k: "impact", label: "Impact", show: true },
    { k: "timeline", label: "Timeline", show: true },
    { k: "evidence", label: "Evidence", show: true },
    { k: "similar", label: `Similar${i.evidence.similar.length ? ` (${i.evidence.similar.length})` : ""}`, show: true },
    { k: "ticket", label: "Ticket", show: canAct },
    { k: "notes", label: "Notes", show: canAct },
  ];
  return (
    <div className="incident">
      <Link to={backTo} className="back-link">← All incidents</Link>
      <div className="card inc-head">
        <div className="inc-head-top">
          <div>
            <div className="muted small">#{i.id} · {i.bot || "unknown bot"}{i.task ? ` – ${i.task}` : ""}</div>
            <h2><Masked text={d.title || i.exception_type || "Failed run"} /></h2>
          </div>
          <div className="chips">
            <Badge color={CATEGORY[i.category].color}>{CATEGORY[i.category].label}</Badge>
            <StageBadge state={i.state} reviewed={!!i.review_verdict} kiJira={i.known_issue?.jira_key} detail />
            <Badge appearance="filled" color={answeredColor(answer)}>Answered by: {answer}{i.rule_id ? ` · ${i.rule_id}` : ""}</Badge>
            {i.log_available && <LogDownload incidentId={i.id} />}
            {i.simulated && <Badge appearance="tint" color="subtle" title="Made by the GenieGuard simulator (DEV / UAT)">Simulated run</Badge>}
            {d.partial && <Badge color="warning" title="The bot reached its end; only some items failed">Partly completed – {d.partial.failed_items} item(s) failed</Badge>}
            {i.evidence.data_warnings && <Badge color="warning" appearance="tint" title="[WARNING] [DATA] lines before the error">Input data warnings: {i.evidence.data_warnings.count}</Badge>}
          </div>
        </div>
        {i.evidence.data_warnings && (
          <MessageBar intent="warning" style={{ marginTop: 8 }}><MessageBarBody>
            <b>Likely caused by input data.</b> Before the error the bot logged {i.evidence.data_warnings.count} input-data warning(s):{" "}
            {i.evidence.data_warnings.items.map((w, x) => <span key={x} className="mono">{x ? "; " : ""}<Masked text={w.message} />{w.count > 1 ? ` (×${w.count})` : ""}</span>)}.
            {" "}The user's message asks them to check the input first. See <Link to="/incidents/data-warnings">Data warnings</Link>.
          </MessageBarBody></MessageBar>)}
        <div className="stat-tiles">
          {k ? <>
            <Stat l="Runs" v={k.runs} /><Stat l="Users" v={k.users} /><Stat l="Tasks" v={k.tasks.length} />
          </> : <Stat l="User" v={i.user_id ? <span className="mono">{i.user_id}</span> : "–"} />}
          <Stat l="Jira" v={jiraKey ? <JiraLink k={jiraKey} className="" /> : <span className="muted">none</span>} />
          <Stat l="Jira status" v={jiraStatus || "–"} />
          <Stat l={k ? "First seen" : "Failed at"} v={k ? <When at={k.first_seen} /> : <>
            <When at={i.created_at} />
            {pcTime(i.created_at, i.run?.utc_offset_min) && (
              <div className="muted small" title={PC_TZ_HINT[i.run?.tz_source ?? ""] ?? ""}>on the user's PC: {pcTime(i.created_at, i.run?.utc_offset_min)}</div>)}
          </>} />
          <Stat l="Last seen" v={<When at={k?.last_seen ?? i.created_at} />} />
          <Stat l="AI cost" v={i.tokens ? `$${i.cost_usd.toFixed(4)}` : "none"} />
        </div>
        <Progress state={i.state} reviewed={!!i.review.verdict} />
        <NextAction id={i.id} fallback={`${NEXT_STEP[i.state] ?? ""}${i.state === "CLOSED" && i.closed_reason ? ` Reason: ${i.closed_reason}.` : ""}`} />
      </div>

      <div className="detail-grid">
        <div className="detail-main">
          <TabList className="detail-tabs" selectedValue={tab} onTabSelect={(_, v) => setTab(v.value as DetailTab)}>
            {tabs.filter((t) => t.show).map((t) => <Tab key={t.k} value={t.k}>{t.label}</Tab>)}
          </TabList>

          {tab === "resolution" && <>
            <DecisionPath id={i.id} />
            <div className="card">
              <h3 className="h">What the user is told</h3>
              {d.ai_generated && <Badge color="warning" style={{ marginBottom: 6 }}>AI suggestion – not checked by L2 yet</Badge>}
              <UserPreview title="As the user sees it" view={d.user_view ?? { what: d.message, who: ownerText(i.category),
                steps: d.user_steps, next: "Rerun the task. If it fails again, you can raise a ticket from this window." }} />
              {(i.evidence.notes ?? []).filter((n) => n.startsWith("Wording for the user")).map((n) =>
                <MessageBar key={n} intent="warning" style={{ marginTop: 6 }}><MessageBarBody>{n}{n.includes("Runbooks") ? "" : " – the technical text is kept for L2 below."}</MessageBarBody></MessageBar>)}
              <PlainCheck message={d.message} steps={d.user_steps} />
              <div className="muted">Who fixes it: {d.owner}{d.dependency_incident && ` · outage #${d.dependency_incident.id} of ${d.dependency_incident.dependency}`}</div>
            </div>
            <div className="card">
              <h3 className="h">Fix and rerun check</h3>
              <table className="t"><tbody>
                <tr><th>Rerun</th><td>{RERUN[i.rerun.mode ?? "none"]}{i.rerun.allowed ? " · safe to rerun" : ""}<div className="muted">{i.rerun.reason}</div></td></tr>
                <tr><th>Result</th><td>{i.outcome ? OUTCOME[i.outcome.result] ?? i.outcome.result : "Not rerun yet"}</td></tr>
                <tr><th>Write step reached<Hint text={TERMS.write_step} /></th><td>{i.run?.write_step_reached ? "Yes – no automatic rerun" : "No"}</td></tr>
                {i.verified_answer && <tr><th>Approved answer<Hint text={TERMS.proven} /></th><td><AnswerProof va={i.verified_answer} /></td></tr>}
              </tbody></table>
            </div>
            {canAct && k && k.status !== "dismissed"
              ? <MessageBar intent="info" layout="multiline" style={{ marginBottom: 16 }}><MessageBarBody>
                  <b>Decided on the known issue.</b> This run is one of {k.runs} with the same root cause
                  (<Link to={`/incidents/known/${k.id}`}>KI-{k.id}</Link> · {KI_STATUS[k.status].label}). Confirm, raise the
                  Jira ticket and close it there once for all of them – not here one by one.
                  {canAct && <> If this run does not belong to it, move it out on the Impact tab.</>}
                </MessageBarBody></MessageBar>
              : canAct ? <div id="decide"><Decision detail={i} /></div> : <ReadOnlyNote />}
            {canAct && <FollowUp detail={i} />}
            {canAct && <RerunUpload detail={i} />}
          </>}

          {tab === "impact" && <div className="card">
            <h3 className="h">Who and what is affected</h3>
            {i.known_issue_id ? <KnownIssueBox kiId={i.known_issue_id} incidentId={i.id} canAct={canAct} how={i.ki_match} />
              : i.ki_suggest ? <KiSuggestion incidentId={i.id} s={i.ki_suggest} canAct={canAct} />
              : <p className="muted">Only this run so far – it is not part of a known issue.</p>}
            <table className="t" style={{ marginTop: 8 }}><tbody>
              <tr><th>Bot / task</th><td>{i.bot}{i.task ? ` – ${i.task}` : ""}</td></tr>
              <tr><th>User</th><td>{i.user_id ? <><span className="mono">{i.user_id}</span>{i.user_id !== "hidden" && <> · <Link to={`/incidents?q=${encodeURIComponent(i.user_id)}`}>all incidents of this user</Link></>}</> : "–"}</td></tr>
              {k && <tr><th>Tasks hit</th><td>{k.tasks.join(", ") || "–"}</td></tr>}
              <tr><th>Ticket for L2</th><td>{i.ticket.recommended ? (i.ticket.auto_submit ? "Yes – submitted automatically (unattended run)" : "Yes – after the user reviews it") : "No – the user can fix this"}</td></tr>
              <tr><th>Run</th><td className="mono">{i.run_id} · {ORIGIN[i.origin] ?? i.origin}{i.mode ? ` · ${i.mode}` : ""}</td></tr>
              {i.user_id !== "hidden" && <tr><th>Log file</th><td>{i.log_available
                ? <LogDownload incidentId={i.id} />
                : <span className="muted">{i.origin === "replay" ? "Replayed run – only the uploaded file was used" : "Not available"}</span>}</td></tr>}
              {i.run?.parent_run_id && <tr><th>Rerun of</th><td className="mono">{i.run.parent_run_id}</td></tr>}
            </tbody></table>
          </div>}

          {tab === "timeline" && <Journey id={i.id} />}
          {tab === "timeline" && !!i.runs?.length && <div className="card">
            <h3 className="h">Runs of this problem</h3>
            <p className="muted small">The failed run and every rerun of the same task after it, as GenieGuard reported them.</p>
            <table className="t"><thead><tr><th>Started</th><th>Run</th><th>Result</th><th>Took</th><th>Last step</th><th></th></tr></thead>
              <tbody>{i.runs.map((r) => (
                <tr key={r.id}>
                  <td className="small">{fmt(r.first_seen)}</td>
                  <td>{r.run_id === i.run_id ? "This failure" : "Rerun"}{r.simulated && <span className="muted small"> · simulated</span>}</td>
                  <td>{RUN_RESULT[r.result] ?? (r.state === "FINISHED" || r.state === "FAILED" ? r.state.toLowerCase() : "running")}</td>
                  <td className="small">{r.duration}</td>
                  <td className="small">{r.last_step || "–"}</td>
                  <td className="small">{r.incident_id && r.incident_id !== i.id ? <Link to={`/incidents/${r.incident_id}`}>failed again – #{r.incident_id}</Link>
                    : <Link to={r.is_long ? `/incidents/long-runs/${r.id}` : `/monitor/runs/${r.id}`}>run record</Link>}</td>
                </tr>))}</tbody></table>
          </div>}
          {tab === "timeline" && <div className="card">
            <h3 className="h">Summary</h3>
            <ol className="timeline">
              {i.long_run && <li><b>{fmt(i.long_run.first_seen)}</b> Long run: busy without logging, watched by GenieGuard ({i.long_run.reports} report(s), {Math.round(i.long_run.minutes_running)} min) – <Link to={`/incidents/long-runs/${i.long_run.id}`}>LR-{i.long_run.id}</Link></li>}
              <li><b>{fmt(i.created_at)}</b> Bot run failed{i.run?.last_step ? <> after “<Masked text={i.run.last_step} />”</> : ""}</li>
              <li><b>{fmt(i.created_at)}</b> Answered by {answer}{i.status_written ? " · answer sent to GenieGuard" : ""}
                {!!i.trace?.length && <div className="trace">{i.trace.map((t, n) => <span key={n} className="trace-step">{t}</span>)}<span className="trace-step final">→ {answer}</span></div>}</li>
              {i.review.verdict && <li><b>{fmt(i.review.at)}</b> L2 ({i.review.by}) marked the answer {i.review.verdict}{i.review.note ? ` – ${i.review.note}` : ""}</li>}
              {i.ticket_request && <li><b>{fmt(i.ticket_request.submitted_at)}</b> Ticket {TICKET_STATUS[i.ticket_request.status] ?? i.ticket_request.status}{i.ticket_request.jira_key ? <> · <JiraLink k={i.ticket_request.jira_key} /></> : ""}</li>}
              {i.outcome && <li><b>{fmt(i.outcome.at)}</b> {OUTCOME[i.outcome.result] ?? i.outcome.result}</li>}
              {i.closed_at && <li><b>{fmt(i.closed_at)}</b> Closed{i.closed_reason ? <> – <Reason text={i.closed_reason} /></> : ""}</li>}
            </ol>
          </div>}

          {tab === "evidence" && <div className="card">
            <h3 className="h">Evidence from the log</h3>
            {i.evidence.technical_summary && <p className="muted">Technical summary: <Masked text={i.evidence.technical_summary} /></p>}
            <p className="muted">Personal data hidden before anything left the server: <CountChips counts={i.evidence.masking_counts} /></p>
            {i.evidence.groups.map((g) => (
              <div key={g.signature} className="err-group">
                <div className="row"><strong>{g.exception_type || "Error"}</strong><Badge>{g.occurrences}×</Badge>
                  <span className="mono">signature {g.signature.slice(0, 12)}</span><Hint text={TERMS.signature} /></div>
                <div className="mono"><Masked text={g.normalised_message} /></div>
                {g.frames.length > 0 && <div className="mono muted">{g.frames.map((f) => `at ${f}`).join("\n")}</div>}
              </div>
            ))}
            <h4>Log excerpt</h4>
            <div className="logview mono">
              {i.evidence.log_excerpt.map((l) => (
                <div className="logline" key={l.line}><span className="muted">{l.line}</span><span className={`lvl-${l.level}`}>{l.level}</span><span><Masked text={l.text} /></span></div>
              ))}
            </div>
          </div>}

          {tab === "similar" && <div className="card">
            <h3 className="h">Similar past tickets</h3>
            {i.evidence.similar.length === 0 ? <p className="muted">No similar ticket in the knowledge base.</p> : (
              <ul className="similar">{i.evidence.similar.map((x) => (
                <li key={x.jira_key}><div className="row"><JiraLink k={x.jira_key} /><Badge size="small" appearance="outline">{x.band} · {x.score.toFixed(2)}</Badge>
                  {x.tier && <Badge size="small" color={x.tier === "A" ? "success" : "warning"} appearance="tint">{x.tier === "A" ? "verified fix" : "unverified (L2 only)"}</Badge>}</div>
                  <div><Masked text={x.summary} /></div>{x.fix && <div className="muted">Fix: <Masked text={x.fix} /></div>}</li>))}</ul>
            )}
          </div>}

          {tab === "ticket" && canAct && <TicketPreview detail={i} />}
          {tab === "notes" && canAct && <>
            {(i.evidence.notes.length > 0 || i.review.note) && <div className="card"><h3 className="h">Notes</h3>
              {i.review.note && <p>L2: {i.review.note}</p>}
              {i.evidence.notes.length > 0 && <ul className="muted">{i.evidence.notes.map((n, x) => <li key={x}>{n}</li>)}</ul>}</div>}
            <Notifications incidentId={i.id} />
          </>}
        </div>

        <aside className="assistant">
          <div className="card">
            <h3 className="h">AI assistant (L1)</h3>
            <div className="row"><Badge appearance="filled" color={answeredColor(answer)}>{answer}</Badge>
              {i.confidence ? <span className="muted small">confidence {Math.round(i.confidence * 100)}%</span> : null}</div>
            {d.ai_generated && <p className="small warn-text">AI suggestion – L2 has not checked it yet.</p>}
            {d.user_steps.length > 0 && <><div className="muted small" style={{ marginTop: 8 }}>Suggested steps</div>
              <ol className="advice small">{d.user_steps.map((x, n) => <li key={n}><Masked text={x} /></li>)}</ol></>}
            {!!i.trace?.length && <details className="fold small"><summary>How it was answered</summary>
              <ol className="muted">{i.trace.map((t, n) => <li key={n}>{t}</li>)}<li><b>→ {answer}</b></li></ol></details>}
            {canAct && <Link className="small" to={`/intake/rules?from_incident=${i.id}`}>Make a rule from this →</Link>}
          </div>
          {canAct && <L2SuggestionCard detail={i} />}
          <div className="card">
            <h3 className="h">Related knowledge</h3>
            {i.evidence.similar.length === 0 ? <p className="muted small">No similar past ticket.</p> : (
              <ul className="related">{i.evidence.similar.slice(0, 4).map((x) => (
                <li key={x.jira_key}><JiraLink k={x.jira_key} /> <span className="muted small">{x.band}</span>
                  <div className="small"><Masked text={x.summary} /></div></li>))}</ul>
            )}
            {k && <p className="small">Known issue: <Link to={`/incidents/known/${k.id}`}>KI-{k.id}</Link> · {KI_STATUS[k.status].label}</p>}
            {canAct && <Link className="small" to="/kb/articles">Ask the knowledge base →</Link>}
          </div>
        </aside>
      </div>
    </div>
  );
}

const PC_TZ_HINT: Record<string, string> = {
  genieguard: "The time zone GenieGuard reported for this PC",
  estimated: "Estimated from the last log line and the S3 upload time",
  "bot default": "The bot's default time zone (Admin → Platform → Time zones)",
};
function Stat({ l, v }: { l: string; v: ReactNode }) {
  return <div className="stat"><span className="l">{l}</span><span className="v">{v}</span></div>;
}

const ORIGIN: Record<string, string> = { guard: "from GenieGuard", log_fallback: "from the bot log folder", replay: "replayed log", rerun_test: "rerun log uploaded for testing" };

const TICKET_STATUS: Record<string, string> = {
  pending: "waiting to be raised", raised: "raised in Jira", linked: "added to an open ticket",
  handled: "raised by hand", rejected: "rejected", failed: "Jira creation failed",
  not_needed: "not needed – the rerun after the L1 resolution passed",
};

const OUTCOME: Record<string, string> = {
  success: "Rerun succeeded – the advice fixed it",
  failed: "Rerun failed again – the advice did not fix it",
  not_rerun: "No rerun – closed automatically",
  clean_run: "Task ran cleanly – not counted as proof (the user had not seen the advice, or L2 has a ticket)",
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
        {detail.state === "CLOSED" && <tr><th>Closed</th><td><Reason text={detail.closed_reason} />{detail.closed_at ? <span className="muted"> · {new Date(detail.closed_at).toLocaleString()}</span> : null}</td></tr>}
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
        ) : <div style={{ marginTop: 12 }}><Button size="small" appearance="subtle" onClick={() => setClosing(true)}>Close by hand…</Button></div>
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
  components: string[]; unmask_types: string[]; epic: string;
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
  const canRaise = useCan("admin");
  const raise = useMutation({
    mutationFn: () => api.post<{ jira_key?: string }>(`/incidents/${detail.id}/raise-ticket`, {}),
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
            all other personal data stays masked. No log lines go to Jira – L2 opens the logs from the console links.
          </MessageBarBody></MessageBar>
          <div className="row" style={{ marginTop: 8 }}>
            <Button onClick={copy}>{copied ? "Copied" : "Copy summary + description"}</Button>
            {canRaise && v.jira_enabled && !detail.known_issue_id && !(detail as { ticket_request?: { jira_key?: string } }).ticket_request?.jira_key && (
              <Button appearance="primary" disabled={raise.isPending} onClick={() => raise.mutate()}>Raise Jira ticket (L2)</Button>
            )}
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
          {raise.error && <ErrorBar error={raise.error} />}
          {raise.data?.jira_key && <MessageBar intent="success"><MessageBarBody>Raised <JiraLink k={raise.data.jira_key} />.</MessageBarBody></MessageBar>}
        </>
      )}
    </div>
  );
}

function ReadOnlyNote() {
  return <div className="card muted">View only – reviewing, tickets and follow-up are done by the L2 / bot team (admin role).</div>;
}

/** Genie Pulse was not sure enough to group this run: L2 can move it into the suggested known issue. */
function KiSuggestion({ incidentId, s, canAct }: { incidentId: number; s: { ki_id: number; score: number; why: string }; canAct: boolean }) {
  const qc = useQueryClient();
  const m = useMutation({
    mutationFn: () => api.post(`/incidents/${incidentId}/known-issue`, { known_issue_id: s.ki_id, reason: `accepted suggestion: ${s.why}` }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["incident"] }); qc.invalidateQueries({ queryKey: ["known-issue", s.ki_id] }); },
  });
  return (
    <MessageBar intent="info" style={{ marginTop: 8 }}>
      <MessageBarBody>
        Possibly the same problem as <Link to={`/incidents/known/${s.ki_id}`}>KI-{s.ki_id}</Link> ({s.why}
        {s.score < 1 ? `, similarity ${s.score.toFixed(2)}` : ""}) – not grouped automatically because Genie Pulse is not sure enough.
        {canAct && <> <Button size="small" disabled={m.isPending} onClick={() => m.mutate()}>Move into KI-{s.ki_id}</Button></>}
        <ErrorBar error={m.error} />
      </MessageBarBody>
    </MessageBar>
  );
}

function KnownIssueBox({ kiId, incidentId, canAct, how }: { kiId: number; incidentId: number; canAct: boolean; how?: string }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["known-issue", kiId], queryFn: () => api.get<KnownIssue>(`/known-issues/${kiId}`) });
  const k = q.data;
  if (!k) return null;
  return (
    <MessageBar intent={k.status === "confirmed" ? "warning" : "info"} style={{ marginTop: 8 }}>
      <MessageBarBody>
        Part of <Link to={`/incidents/known/${k.id}`}>known issue KI-{k.id}</Link> ({KI_STATUS[k.status].label}
        {k.jira_key ? <> · <JiraLink k={k.jira_key} /></> : ""}) – {k.runs} runs, {k.users} users{how ? ` · grouped by ${how}` : ""}. <Link to={`/incidents?known_issue=${k.id}`}>See all</Link>
        {canAct && <> · <MoveOut incidentId={incidentId} fromId={kiId} onDone={() => { qc.invalidateQueries({ queryKey: ["incident"] }); qc.invalidateQueries({ queryKey: ["known-issue", kiId] }); }} /></>}
      </MessageBarBody>
    </MessageBar>
  );
}

function L2SuggestionCard({ detail }: { detail: Detail }) {
  const qc = useQueryClient();
  const sug = detail.decision.l2_suggestion;
  const err = detail.decision.l2_suggestion_error;
  const m = useMutation({
    mutationFn: () => api.post<L2Suggestion>(`/incidents/${detail.id}/l2-suggestion?force=${sug ? "true" : "false"}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["incident", String(detail.id)] }),
  });
  return (
    <div className="card l2-sugg">
      <h3 className="h">AI suggestion for L2<Hint text="The AI's view of the likely root cause, a workaround and a permanent fix, from the masked log, similar past fixes and the exception glossary. Advice only – nothing is changed until L2 acts." /></h3>
      {!sug ? <>
        <p className="muted small">{err ? `Last attempt failed: ${err}` :
          "Made automatically when an issue needs L2 (ticket request, bot defect or unknown). You can also ask for one now."}</p>
        <Button size="small" appearance="primary" disabled={m.isPending} onClick={() => m.mutate()}>
          {m.isPending ? "Asking the AI…" : "Suggest a fix"}</Button>
      </> : <>
        <Badge color="warning" size="small">Not verified · confidence {Math.round(sug.confidence * 100)}%</Badge>
        {(sug.possible_causes?.length ?? 0) > 1 ? <><div className="lbl">Possible root causes (most likely first)</div>
          <ol className="small">{sug.possible_causes!.map((c, n) => <li key={n}><Masked text={c.cause} /> <span className="muted">· {Math.round(c.confidence * 100)}%</span>
            {c.evidence.length > 0 && <div className="muted">Evidence: {c.evidence.map((e, i) => <span key={i}><Masked text={e} />{i < c.evidence.length - 1 ? " · " : ""}</span>)}</div>}
            {c.how_to_confirm && <div className="muted">How to confirm: <Masked text={c.how_to_confirm} /></div>}</li>)}</ol></>
          : sug.likely_root_cause && <><div className="lbl">Likely root cause</div><p className="small"><Masked text={sug.likely_root_cause} /></p>
            {sug.possible_causes?.[0]?.how_to_confirm && <p className="small muted">How to confirm: <Masked text={sug.possible_causes[0].how_to_confirm} /></p>}</>}
        {sug.workaround && <><div className="lbl">Workaround (unblock the user)</div><p className="small"><Masked text={sug.workaround} /></p></>}
        {sug.permanent_fix && <><div className="lbl">Permanent fix (bot team)</div><p className="small"><Masked text={sug.permanent_fix} /></p></>}
        {sug.checks.length > 0 && <><div className="lbl">Check first</div>
          <ul className="small">{sug.checks.map((c, n) => <li key={n}><Masked text={c} /></li>)}</ul></>}
        {sug.based_on.length > 0 && <div className="muted small">Based on: {sug.based_on.map((k) => <span key={k}><JiraLink k={k} /> </span>)}</div>}
        <div className="row small muted" style={{ marginTop: 6 }}>
          <span>{fmt(sug.at)} · ${sug.cost_usd.toFixed(4)}</span>
          <Button size="small" appearance="subtle" disabled={m.isPending} onClick={() => m.mutate()}>
            {m.isPending ? "Asking…" : "Suggest again"}</Button>
        </div>
      </>}
      {m.error && <ErrorBar error={m.error} />}
    </div>
  );
}

/** DEV / UAT test aid until GenieGuard exists: a log treated as this user's next run of this task. */
function RerunUpload({ detail }: { detail: Detail }) {
  const qc = useQueryClient();
  const meta = useQuery({ queryKey: ["meta"], queryFn: () => api.get<Meta>("/meta"), staleTime: 300000 });
  const [file, setFile] = useState<File | null>(null);
  const m = useMutation({
    mutationFn: () => {
      const fd = new FormData();
      fd.append("file", file!);
      return api.post<{ result: string; log: string; warnings: number; new_incident_id: number | null; state: string;
                        known_issue_status: string | null }>(`/incidents/${detail.id}/rerun-log`, fd);
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["incident"] }); qc.invalidateQueries({ queryKey: ["known-issue"] }); },
  });
  if (!meta.data || meta.data.env === "prod" || (detail.state === "RESOLVED" && !m.data)) return null;
  const r = m.data;
  return (
    <div className="card">
      <h3 className="h">Test a rerun (DEV / UAT)<Hint text="Until GenieGuard reports reruns, upload a log as this user's next run of this task. No [ERROR] line = the rerun worked; the same error = it failed (a known issue in testing counts it too); another error = a new incident. Never counts towards answers or AI suggestions." /></h3>
      <div className="row">
        <input type="file" accept=".txt,.log" aria-label="Rerun log file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        <Button appearance="primary" disabled={!file || m.isPending} onClick={() => m.mutate()}>{m.isPending ? "Checking…" : "Upload as rerun"}</Button>
      </div>
      <ErrorBar error={m.error} />
      {r && (
        <MessageBar intent={r.result === "success" ? "success" : r.result === "failed" ? "error" : "warning"} style={{ marginTop: 8 }}>
          <MessageBarBody>
            {r.result === "success" && <>Rerun worked{r.warnings ? ` (${r.warnings} [WARN] line(s) recorded as code findings)` : ""}.</>}
            {r.result === "failed" && <>Rerun failed with the same error.</>}
            {r.result === "other_error" && <>The rerun failed with a different error – not counted against this advice.</>}
            {" "}Incident now: {STATE[r.state]?.label ?? r.state}.
            {r.known_issue_status && <> Known issue: {KI_STATUS[r.known_issue_status as keyof typeof KI_STATUS]?.label ?? r.known_issue_status}.</>}
            {r.new_incident_id && <> New incident: <Link to={`/incidents/${r.new_incident_id}`}>#{r.new_incident_id}</Link>.</>}
          </MessageBarBody>
        </MessageBar>
      )}
    </div>
  );
}

/** A closed reason; "(#12)" links to the incident that superseded this one. */
function Reason({ text }: { text: string }) {
  const m = /^(.*)\(#(\d+)\)\s*$/.exec(text || "");
  if (!m) return <>{text}</>;
  return <>{m[1]}(<Link to={`/incidents/${m[2]}`}>superseded by #{m[2]}</Link>)</>;
}
