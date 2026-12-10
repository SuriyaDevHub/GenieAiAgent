import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Dropdown, Field, Input, MessageBar, MessageBarBody, Option, Textarea } from "@fluentui/react-components";
import { api, Category, IncidentDetail as Detail } from "../api/client";
import { CATEGORY, RERUN, SOURCE, STATE } from "./catalog";
import { CountChips, ErrorBar, Masked } from "./common";

export default function IncidentDetail() {
  const { id } = useParams();
  const q = useQuery({ queryKey: ["incident", id], queryFn: () => api.get<Detail>(`/incidents/${id}`) });
  const i = q.data;
  if (q.error) return <ErrorBar error={q.error} />;
  if (!i) return null;
  const d = i.decision;
  return (
    <>
      <div className="row" style={{ marginBottom: 8 }}><Link to="/incidents">← Incidents</Link></div>
      <div className="card">
        <div className="row">
          <h2 style={{ margin: 0 }}>#{i.id} · {i.bot || "unknown bot"}</h2>
          <Badge color={CATEGORY[i.category].color}>{CATEGORY[i.category].label}</Badge>
          <Badge appearance="outline">{SOURCE[i.source] ?? i.source}{i.rule_id ? ` · ${i.rule_id}` : ""}</Badge>
          {i.verified ? <Badge color="success">verified</Badge> : <Badge color="warning">not verified</Badge>}
          {i.verified_answer && <Badge color="informative">signature has a verified answer</Badge>}
          <Badge appearance="tint" color={STATE[i.state]?.color ?? "subtle"}>{STATE[i.state]?.label ?? i.state}</Badge>
        </div>
        <p className="muted">
          run {i.run_id} · {i.origin} · {i.mode} · {new Date(i.created_at).toLocaleString()} · {i.duration_ms} ms ·
          {" "}{i.tokens} tokens (${i.cost_usd.toFixed(4)}){i.status_written ? " · status sent to GenieGuard" : ""}
        </p>
        <div className="grid2">
          <div>
            <h3>What the user sees</h3>
            <div className="card" style={{ background: "#fafafa" }}>
              {d.ai_generated && <Badge color="warning" style={{ marginBottom: 6 }}>AI suggestion – not verified</Badge>}
              <div style={{ fontWeight: 600 }}><Masked text={d.title} /></div>
              <p><Masked text={d.message} /></p>
              {d.user_steps.length > 0 && <ol>{d.user_steps.map((s, n) => <li key={n}><Masked text={s} /></li>)}</ol>}
              <div className="muted">Owner: {d.owner}</div>
              {d.dependency_incident && <div className="muted">Outage #{d.dependency_incident.id}: {d.dependency_incident.dependency}</div>}
            </div>
          </div>
          <div>
            <h3>Actions decided by rules</h3>
            <table className="t"><tbody>
              <tr><th>Rerun</th><td>{RERUN[i.rerun.mode ?? "none"]}{i.rerun.allowed ? " · safe to rerun" : ""}<div className="muted">{i.rerun.reason}</div></td></tr>
              <tr><th>Ticket for L2</th><td>{i.ticket.recommended ? (i.ticket.auto_submit ? "Yes – submitted automatically (unattended)" : "Yes – after the user reviews it") : "No"}</td></tr>
              <tr><th>Write step reached</th><td>{i.run?.write_step_reached ? "Yes – no automatic rerun" : "No"}</td></tr>
              <tr><th>Last step</th><td><Masked text={i.run?.last_step || "–"} /></td></tr>
              <tr><th>Rerun of</th><td>{i.run?.parent_run_id ?? "–"}</td></tr>
            </tbody></table>
            {i.evidence.notes.length > 0 && <p className="muted">Notes: {i.evidence.notes.join(" · ")}</p>}
            {i.evidence.technical_summary && <p className="muted">Technical: <Masked text={i.evidence.technical_summary} /></p>}
          </div>
        </div>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Evidence (masked)</h3>
        <p className="muted">Masked values: <CountChips counts={i.evidence.masking_counts} /></p>
        {i.evidence.groups.map((g) => (
          <div key={g.signature} className="card" style={{ background: "#fdf3f4" }}>
            <div className="row"><strong>{g.exception_type || "Error"}</strong><Badge>{g.occurrences}×</Badge>
              <span className="mono">sig {g.signature.slice(0, 12)}</span></div>
            <div className="mono"><Masked text={g.normalised_message} /></div>
            {g.frames.length > 0 && <div className="mono muted">{g.frames.map((f) => `at ${f}`).join("\n")}</div>}
          </div>
        ))}
        {i.evidence.similar.length > 0 && (
          <>
            <h4>Similar past tickets</h4>
            <ul>{i.evidence.similar.map((s) => <li key={s.jira_key}>{s.jira_key} · {s.band} {s.score.toFixed(3)} · <Masked text={s.summary} /></li>)}</ul>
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
      </div>
      <FollowUp detail={i} />
      {i.signature && <VerifyForm detail={i} />}
    </>
  );
}

function VerifyForm({ detail }: { detail: Detail }) {
  const qc = useQueryClient();
  const d = detail.decision;
  const [category, setCategory] = useState<Category>(detail.category);
  const [title, setTitle] = useState(d.title);
  const [message, setMessage] = useState(d.message);
  const [steps, setSteps] = useState(d.user_steps.join("\n"));
  const [rerunSafe, setRerunSafe] = useState(false);
  const save = useMutation({
    mutationFn: () => api.post(`/incidents/${detail.id}/verify`, {
      category, title, message, rerun_safe: rerunSafe,
      user_steps: steps.split("\n").map((s) => s.trim()).filter(Boolean).slice(0, 5),
    }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["incident", String(detail.id)] }),
  });
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>Approve as verified answer</h3>
      <p className="muted">Future runs with the same error signature get this answer straight away, with 0 AI tokens. Use only text that is safe for any user to see.</p>
      <div className="grid2">
        <Field label="Category">
          <Dropdown value={CATEGORY[category].label} selectedOptions={[category]} onOptionSelect={(_, o) => setCategory(o.optionValue as Category)}>
            {Object.entries(CATEGORY).map(([k, v]) => <Option key={k} value={k}>{v.label}</Option>)}
          </Dropdown>
        </Field>
        <Field label="Title"><Input value={title} onChange={(_, o) => setTitle(o.value)} /></Field>
      </div>
      <Field label="Message to the user"><Textarea value={message} onChange={(_, o) => setMessage(o.value)} /></Field>
      <Field label="Steps (one per line, max 5)"><Textarea value={steps} onChange={(_, o) => setSteps(o.value)} /></Field>
      <Checkbox checked={rerunSafe} onChange={(_, o) => setRerunSafe(!!o.checked)} label="Automatic rerun is safe when no write step was reached" />
      <div className="row" style={{ marginTop: 8 }}>
        <Button appearance="primary" disabled={save.isPending} onClick={() => save.mutate()}>Approve</Button>
      </div>
      {save.isSuccess && <MessageBar intent="success"><MessageBarBody>Approved for signature {detail.signature.slice(0, 12)}.</MessageBarBody></MessageBar>}
      <ErrorBar error={save.error} />
    </div>
  );
}

const OUTCOME: Record<string, string> = {
  success: "Rerun succeeded – the advice fixed it",
  failed: "Rerun failed again – the advice did not fix it",
  not_rerun: "User did not rerun",
};

function FollowUp({ detail }: { detail: Detail }) {
  const qc = useQueryClient();
  const refresh = () => { qc.invalidateQueries({ queryKey: ["incident", String(detail.id)] }); qc.invalidateQueries({ queryKey: ["review"] }); };
  const t = detail.ticket_request;
  const [verdict, setVerdict] = useState(detail.review.verdict || "");
  const [corrected, setCorrected] = useState<string>(detail.review.corrected_category || "");
  const [note, setNote] = useState(detail.review.note || "");
  const [jira, setJira] = useState(t?.jira_key ?? "");
  const [tnote, setTnote] = useState(t?.note ?? "");
  const [reason, setReason] = useState("");
  const review = useMutation({
    mutationFn: () => api.post(`/incidents/${detail.id}/review`, { verdict, corrected_category: corrected, note }),
    onSuccess: refresh,
  });
  const ticket = useMutation({
    mutationFn: (status: string) => api.post(`/ticket-requests/${t!.id}`, { status, jira_key: jira.trim().toUpperCase(), note: tnote }),
    onSuccess: refresh,
  });
  const close = useMutation({ mutationFn: () => api.post(`/incidents/${detail.id}/close`, { reason }), onSuccess: refresh });

  return (
    <div className="grid2">
      <div className="card">
        <h3 style={{ marginTop: 0 }}>Follow-up</h3>
        <table className="t"><tbody>
          <tr><th>Fix check</th><td>{detail.outcome?.result
            ? <>{OUTCOME[detail.outcome.result]}<div className="muted">{detail.outcome.trigger}{detail.outcome.rerun_run_id ? ` · run ${detail.outcome.rerun_run_id}` : ""} · {new Date(detail.outcome.at).toLocaleString()}</div></>
            : <span className="muted">Waiting for the next run of this task</span>}</td></tr>
          <tr><th>Ticket request</th><td>{t
            ? <>{t.source === "auto" ? "Automatic (unattended run)" : "Requested by the user"} · {t.urgency} · <strong>{t.status}</strong>
                {t.jira_key && <> · <span className="mono">{t.jira_key}</span></>}
                {t.comments && <div className="muted">User comments: <Masked text={t.comments} /></div>}</>
            : <span className="muted">None</span>}</td></tr>
          {detail.closed_reason && <tr><th>Closed</th><td>{detail.closed_reason}</td></tr>}
        </tbody></table>
        {t && t.status === "pending" && (
          <>
            <h4>Raise in Jira</h4>
            <p className="muted">POC: create the ticket in the Genie L2 Jira project, then record its key here. Automatic creation comes in W5.</p>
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
        {detail.state !== "CLOSED" && (
          <div className="row" style={{ marginTop: 12 }}>
            <Input placeholder="Reason for closing" value={reason} onChange={(_, o) => setReason(o.value)} />
            <Button disabled={reason.trim().length < 3 || close.isPending} onClick={() => close.mutate()}>Close incident</Button>
          </div>
        )}
        <ErrorBar error={close.error} />
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Review the diagnosis</h3>
        <p className="muted">Was the category right? This is the POC accuracy measure (target ≥ 80%).</p>
        {detail.review.verdict && <MessageBar intent={detail.review.verdict === "correct" ? "success" : "warning"}>
          <MessageBarBody>Reviewed as <strong>{detail.review.verdict}</strong>{detail.review.corrected_category ? ` → ${CATEGORY[detail.review.corrected_category as Category]?.label}` : ""} by {detail.review.by}</MessageBarBody>
        </MessageBar>}
        <div className="row" style={{ marginTop: 8 }}>
          <Button appearance={verdict === "correct" ? "primary" : "secondary"} onClick={() => setVerdict("correct")}>Correct</Button>
          <Button appearance={verdict === "wrong" ? "primary" : "secondary"} onClick={() => setVerdict("wrong")}>Wrong</Button>
        </div>
        {verdict === "wrong" && (
          <Field label="Correct category">
            <Dropdown placeholder="Choose" value={corrected ? CATEGORY[corrected as Category].label : ""} selectedOptions={[corrected]}
                      onOptionSelect={(_, o) => setCorrected(o.optionValue ?? "")}>
              {Object.entries(CATEGORY).map(([k, v]) => <Option key={k} value={k}>{v.label}</Option>)}
            </Dropdown>
          </Field>
        )}
        <Field label="Note (optional)"><Textarea value={note} onChange={(_, o) => setNote(o.value)} /></Field>
        <div className="row" style={{ marginTop: 8 }}>
          <Button appearance="primary" disabled={!verdict || (verdict === "wrong" && !corrected) || review.isPending}
                  onClick={() => review.mutate()}>Save review</Button>
        </div>
        <ErrorBar error={review.error} />
      </div>
    </div>
  );
}
