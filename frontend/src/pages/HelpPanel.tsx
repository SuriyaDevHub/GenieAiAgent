import { Link } from "react-router-dom";
import { STAGES, TERMS } from "./catalog";

const WHERE: [string, string, string][] = [
  ["What do I need to do now?", "/work", "My Work"],
  ["Confirm or split a group of runs", "/incidents/known", "Incidents → Grouped by known issue"],
  ["Check one incident's answer", "/incidents/review", "My Work → Answers to check"],
  ["A Jira ticket close to its SLA", "/tickets/sla", "Tickets & Follow-up"],
  ["Who still has to rerun?", "/automation/reruns", "Tickets & Follow-up → Waiting for reruns"],
  ["Review and publish a knowledge article", "/kb/review", "Knowledge"],
  ["Declare or end a system outage", "/incidents/outages", "Runbooks → Systems & outages"],
  ["Reword what users read", "/intake/wording", "Runbooks → User wording"],
];

/** The "?" panel: what this page is for, where to find things, and the words the console uses. */
export function HelpPanel({ title, purpose, onClose }: { title: string; purpose: string; onClose: () => void }) {
  return (
    <aside className="help-panel" role="dialog" aria-label="Help">
      <div className="row" style={{ justifyContent: "space-between" }}><b>Help</b><button className="icon-btn plain" onClick={onClose} aria-label="Close help">✕</button></div>
      <h3>{title}</h3>
      <p className="muted">{purpose}</p>
      <h4>Where do I…</h4>
      <ul className="help-where">{WHERE.map(([q, to, where]) => <li key={to}><Link to={to} onClick={onClose}>{q}</Link><span className="muted small">{where}</span></li>)}</ul>
      <h4>Incident stages</h4>
      <ul className="help-terms">{STAGES.map((s) => <li key={s.id}><span className={`stage s-${s.id}`}>{s.label}</span> {s.help}</li>)}</ul>
      <h4>Words used here</h4>
      <dl className="help-terms">{Object.entries(TERMS).map(([k, v]) => <div key={k}><dt>{k.replace("_", " ")}</dt><dd>{v}</dd></div>)}</dl>
      <p className="muted small">Tip: press <kbd>Ctrl</kbd> + <kbd>K</kbd> to jump to any page, incident (#123) or known issue (KI-4).</p>
    </aside>
  );
}
