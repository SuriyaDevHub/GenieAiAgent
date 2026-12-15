import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useCan } from "../../api/auth";
import { HealthSnap, Overview } from "../../api/pulse";
import { STATE } from "../catalog";
import { ErrorBar } from "../common";
import { StatusTag } from "./HealthBits";

/** Operations Command Centre: is the service healthy, what came in, what needs a person now. */
export default function CommandCentre() {
  const isL2 = useCan("admin");
  const q = useQuery({ queryKey: ["pulse-overview"], queryFn: () => api.get<Overview>("/pulse/overview"), refetchInterval: 30000 });
  const h = useQuery({ queryKey: ["pulse-health"], queryFn: () => api.get<HealthSnap>("/pulse/health"), refetchInterval: 60000 });
  const k = q.data?.kpis;
  const v = (x?: number | null, suffix = "") => (x == null ? "–" : `${x}${suffix}`);
  const tiles: { l: string; v: string; to: string; tone: string; hint: string; l2?: boolean }[] = [
    { l: "Logs read (24 h)", v: v(k?.logs_24h), to: "/intake/fetch", tone: "grey", hint: "Bot log files read from S3 in the last 24 hours", l2: true },
    { l: "Failures (24 h)", v: v(k?.incidents_24h), to: "/incidents", tone: "blue", hint: "Failed bot runs diagnosed in the last 24 hours" },
    { l: "Answered automatically", v: v(k?.answered_automatically_pct, "%"), to: "/metrics", tone: "green", hint: "Share of today's failures answered by an outage, known issue, rule, KB or AI" },
    { l: "Awaiting L2 check", v: v(k?.awaiting_triage), to: "/incidents/review", tone: "amber", hint: "Diagnosed – L2 has not confirmed the answer yet" },
    { l: "Awaiting rerun", v: v(k?.awaiting_rerun), to: "/automation/reruns", tone: "violet", hint: "Waiting for the user to run the task again" },
    { l: "L2 escalations", v: v(k?.l2_escalations), to: "/tickets/sla", tone: "red", hint: "Advice failed, ticket requested or ticket open with L2" },
    { l: "Active outages", v: v(k?.outages), to: "/incidents/outages", tone: (k?.outages ?? 0) > 0 ? "red" : "grey", hint: "Systems marked down (declared or detected)" },
    { l: "SLA at risk / breached", v: k ? `${k.sla_at_risk} / ${k.sla_breached}` : "–", to: "/tickets/sla", tone: (k?.sla_breached ?? 0) > 0 ? "red" : "amber",
      hint: "Jira tickets: pick-up within 2 h, closed or updated within 1 business day" },
    { l: "AI cost (24 h)", v: k ? `$${k.cost_24h_usd.toFixed(3)}` : "–", to: "/admin/usage", tone: "grey", hint: `${k?.ai_calls_24h ?? 0} AI calls · ${(k?.tokens_24h ?? 0).toLocaleString()} tokens`, l2: true },
  ];
  const total = (q.data?.answered_by_24h ?? []).reduce((a, b) => a + b.count, 0);
  const problems = [...(h.data?.components ?? []), ...(h.data?.connections ?? [])].filter((i) => i.status === "warn" || i.status === "down");
  return (
    <>
      <ErrorBar error={q.error} />
      <div className="health-banner">
        <span>Service {h.data ? <StatusTag s={h.data.service} /> : "…"}</span>
        <span>Connections {h.data ? <StatusTag s={h.data.dependencies} /> : "…"}</span>
        {problems.length > 0 && <span className="muted">To check: {problems.map((p) => p.label).join(" · ")}</span>}
        <span style={{ flex: 1 }} />
        <Link to="/health/service">Service health →</Link><Link to="/health/dependencies">Dependency health →</Link>
      </div>
      <div className="pulse-kpis">
        {tiles.filter((t) => !t.l2 || isL2).map((t) => (
          <Link key={t.l} to={t.to} className={`kpi-tile ${t.tone}`} title={t.hint}><span className="l">{t.l}</span><span className="v">{t.v}</span></Link>
        ))}
      </div>
      <div className="grid2">
        <div className="card">
          <div className="card-head"><h2>Who answered today's failures</h2><span className="muted">{total} in 24 h</span></div>
          {total === 0 ? <p className="muted">No failures in the last 24 hours.</p> : (
            <div className="hbars">{q.data!.answered_by_24h.map((a) => (
              <div key={a.source} className="hbar"><span>{a.label}</span>
                <span className="track"><span className="fill" style={{ width: `${(a.count / total) * 100}%` }} /></span>
                <span className="num">{a.count} · {Math.round((a.count / total) * 100)}%</span></div>))}</div>)}
        </div>
        <div className="card">
          <div className="card-head"><h2>Open work by stage</h2><Link to="/incidents?status=open" className="muted">All open →</Link></div>
          {Object.keys(q.data?.open_by_state ?? {}).length === 0 ? <p className="muted">Nothing open.</p> : (
            <table className="t"><tbody>{Object.entries(q.data!.open_by_state).map(([s, n]) => (
              <tr key={s}><td>{STATE[s]?.label ?? s}</td><td className="n">{n}</td></tr>))}</tbody></table>)}
        </div>
      </div>
      <div className="card">
        <div className="card-head"><h2>Safety (last 24 h)</h2></div>
        <div className="safety-row">
          <div><b>{q.data?.safety.masked_items_24h ?? "–"}</b><span>personal-data items masked before storing or sending</span></div>
          <div><b>{q.data?.safety.injection_blocked_24h ?? "–"}</b><span>logs held back from the AI (possible prompt injection)</span></div>
          <div><b>{q.data?.safety.leak_blocked_24h ?? "–"}</b><span>AI prompts stopped by the leak check</span></div>
          <div><b>{q.data?.safety.awaiting_l2_approval ?? "–"}</b><span>AI suggestions and ticket requests waiting for L2</span></div>
        </div>
        <p className="muted">The AI only advises: rules and L2 decide what users are told, tickets are raised by L2, and auto-rerun never runs after a write step.</p>
      </div>
    </>
  );
}
