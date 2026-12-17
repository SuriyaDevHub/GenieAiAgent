import { Fragment } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useCan } from "../../api/auth";
import { fmtTime, Journey as J } from "../../api/pulse";
import { JiraLink } from "../common";
import { SlaTag } from "./TicketsSla";

const useJourney = (id: number) =>
  useQuery({ queryKey: ["journey", id], queryFn: () => api.get<J>(`/incidents/${id}/journey`), refetchInterval: 30000 });
const ICON: Record<string, string> = { ok: "✓", blocked: "✕", warn: "!", skip: "–", info: "•" };

/** Recommended next action: who has to do what now. */
export function NextAction({ id, fallback }: { id: number; fallback: string }) {
  const q = useJourney(id);
  const nav = useNavigate();
  const n = q.data?.next_action;
  const a = n?.action;
  const mine = n?.who === "L2";
  return (
    <div className={`next-card ${mine ? "l2" : n?.who === "User" ? "user" : "done"}`}>
      <div className="next-text">
        <span className="next-label">Next step{n?.who ? ` · ${n.who === "L2" ? "for L2" : n.who === "User" ? "with the user" : n.who}` : ""}</span>
        <b>{n?.text ?? fallback}</b>
        {q.data?.sla && <span className="small">Pick-up <SlaTag s={q.data.sla.pickup.state} due={q.data.sla.pickup.due} /> · Update <SlaTag s={q.data.sla.update.state} due={q.data.sla.update.due} /></span>}
      </div>
      {a && (a.jira ? <JiraLink k={a.jira} className="next-btn" />
        : <button className="next-btn" onClick={() => {
            if (a.to === "here") document.getElementById("decide")?.scrollIntoView({ behavior: "smooth", block: "start" });
            else if (a.to) nav(a.to);
          }}>{a.label} →</button>)}
    </div>
  );
}

/** Decision path: intake → masking → parsing → safety gate → each check → decision. */
export function DecisionPath({ id }: { id: number }) {
  const q = useJourney(id);
  const steps = q.data?.pipeline ?? [];
  if (!steps.length) return null;
  return (
    <div className="card">
      <h3 className="h">How this answer was reached</h3>
      <div className="path-strip">
        {steps.map((s, n) => (
          <Fragment key={n}>
            {n > 0 && <span className="path-arrow" aria-hidden>→</span>}
            <span className={`path-step ${s.status}`} title={s.detail}><span aria-hidden>{ICON[s.status] ?? "•"}</span><b>{s.label}</b>
              {s.step !== "triage" && <span className="muted">{s.detail.length > 60 ? s.detail.slice(0, 57) + "…" : s.detail}</span>}
              {s.step === "triage" && <span className="muted">{s.detail.length > 70 ? s.detail.slice(0, 67) + "…" : s.detail}</span>}
              {s.ms != null && <span className="muted">{s.ms} ms</span>}</span>
          </Fragment>))}
      </div>
    </div>
  );
}

/** Full timeline of the run: bot, diagnosis, L2, Jira, e-mails, rerun, close – plus the AI calls made for it. */
export function Journey({ id }: { id: number }) {
  const q = useJourney(id);
  const isManager = useCan("manager");
  const j = q.data;
  if (!j) return null;
  return (
    <div className="card">
      <h3 className="h">Journey of run <span className="mono">{j.run_id}</span></h3>
      <ul className="journey">
        {j.events.map((e, n) => (
          <li key={n} className={e.stage}><div className="when">{fmtTime(e.at)} · {e.actor}</div>
            <b>{e.title}</b>{e.jira_key && <> <JiraLink k={e.jira_key} /></>}{e.detail && <div className="muted">{e.detail}</div>}</li>))}
      </ul>
      {j.ai_calls.length > 0 && <>
        <h3 className="h">AI calls for this incident</h3>
        <table className="t"><thead><tr><th>When</th><th>Purpose</th><th>Model</th><th>Result</th><th className="n">Tokens</th><th className="n">Cost</th><th className="n">Time</th></tr></thead>
          <tbody>{j.ai_calls.map((c) => <tr key={c.id}><td>{isManager ? <Link to={`/audit/ai-calls?run=${encodeURIComponent(j.run_id)}`}>{fmtTime(c.at)}</Link> : fmtTime(c.at)}</td>
            <td>{c.purpose}</td><td className="mono">{c.model}</td><td>{c.ok ? "✓" : "✕ failed"}</td><td className="n">{c.tokens}</td>
            <td className="n">${c.cost_usd.toFixed(4)}</td><td className="n">{c.latency_ms} ms</td></tr>)}</tbody></table>
      </>}
    </div>
  );
}
