import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@fluentui/react-components";
import { api } from "../../api/client";
import { useCan } from "../../api/auth";
import { fmtTime, HealthSnap, Overview } from "../../api/pulse";
import { ErrorBar } from "../common";
import { HistoryStrip, StatusTag } from "./HealthBits";

/** Service Health (our own parts) or Dependency Health (what we connect to) – kept apart on purpose. */
export default function Health({ kind }: { kind: "component" | "dependency" }) {
  const qc = useQueryClient();
  const canCheck = useCan("admin");
  const q = useQuery({ queryKey: ["pulse-health"], queryFn: () => api.get<HealthSnap>("/pulse/health"), refetchInterval: 60000 });
  const check = useMutation({ mutationFn: () => api.post<HealthSnap>("/pulse/health/check"),
    onSuccess: (d) => qc.setQueryData(["pulse-health"], d) });
  const items = (kind === "component" ? q.data?.components : q.data?.connections) ?? [];
  const overall = kind === "component" ? q.data?.service : q.data?.dependencies;
  return (
    <>
      <ErrorBar error={q.error ?? check.error} />
      <div className="card">
        <div className="card-head">
          <h2>{kind === "component" ? "Service components" : "Connections"} {overall && <StatusTag s={overall} />}</h2>
          {canCheck && <Button size="small" onClick={() => check.mutate()} disabled={check.isPending}>{check.isPending ? "Checking…" : "Check now"}</Button>}
        </div>
        <p className="muted">
          {kind === "component" ? "The parts of Genie Pulse itself. A problem here is ours to fix."
            : "Systems the service talks to, checked every 5 minutes with cheap calls (S3 listing, sign-in, Jira profile, Exchange sign-in). "
              + "GPT and embeddings are never called just to check them – they are judged from real use in the last 24 hours."}
        </p>
        <div className="table-scroll">
          <table className="t">
            <thead><tr><th>Name</th><th>Status</th><th>Detail</th><th className="n">Response</th><th className="n">Uptime 24 h</th><th>Last checks</th><th>Checked</th></tr></thead>
            <tbody>{items.map((i) => (
              <tr key={i.name}>
                <td><b>{i.label}</b><div className="muted">{i.purpose}</div></td>
                <td><StatusTag s={i.status} /></td>
                <td className="wrap">{i.detail}</td>
                <td className="n">{i.latency_ms == null ? "–" : `${i.latency_ms} ms`}</td>
                <td className="n">{i.uptime_24h == null ? "–" : `${i.uptime_24h}%`}</td>
                <td><HistoryStrip items={i.history} /></td>
                <td className="muted">{fmtTime(i.checked_at)}</td>
              </tr>))}</tbody>
          </table>
        </div>
      </div>
    </>
  );
}

/** System Health overview: our own parts and our connections side by side, plus anything to look at now. */
export function HealthOverview() {
  const qc = useQueryClient();
  const canCheck = useCan("admin");
  const q = useQuery({ queryKey: ["pulse-health"], queryFn: () => api.get<HealthSnap>("/pulse/health"), refetchInterval: 60000 });
  const ov = useQuery({ queryKey: ["pulse-overview"], queryFn: () => api.get<Overview>("/pulse/overview"), refetchInterval: 60000 });
  const check = useMutation({ mutationFn: () => api.post<HealthSnap>("/pulse/health/check"),
    onSuccess: (d) => qc.setQueryData(["pulse-health"], d) });
  const d = q.data;
  const problems = [...(d?.components ?? []), ...(d?.connections ?? [])].filter((i) => i.status === "warn" || i.status === "down");
  const outages = ov.data?.kpis.outages ?? 0;
  const block = (title: string, to: string, s: string | undefined, items: HealthSnap["components"]) => (
    <div className="card" style={{ margin: 0 }}>
      <div className="card-head"><h2>{title} {s && <StatusTag s={s} />}</h2><Link to={to} className="muted">Details →</Link></div>
      <div className="hgrid">{items.map((i) => (
        <div key={i.name} title={`${i.detail}${i.uptime_24h == null ? "" : ` · uptime 24 h ${i.uptime_24h}%`}`}>
          <i className={`sdot ${i.status}`} /><span><b>{i.label}</b> · {i.detail}</span></div>))}</div>
    </div>);
  return (
    <>
      <ErrorBar error={q.error ?? check.error} />
      <div className="card">
        <div className="card-head">
          <h2>Overview</h2>
          {canCheck && <Button size="small" onClick={() => check.mutate()} disabled={check.isPending}>{check.isPending ? "Checking…" : "Check now"}</Button>}
        </div>
        {problems.length === 0 && outages === 0 ? <p className="muted" style={{ margin: 0 }}>Everything that is switched on looks healthy.</p> : (
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            {outages > 0 && <li><b>{outages} active outage(s)</b> of a system the bots use – <Link to="/incidents/outages">Runbooks → Systems &amp; outages</Link></li>}
            {problems.map((p) => <li key={p.name}><b>{p.label}</b> <StatusTag s={p.status} /> – {p.detail}</li>)}
          </ul>)}
      </div>
      {d && <div className="cc-grid g-1-1">
        {block("Service components", "/health/service", d.service, d.components)}
        {block("Connections", "/health/dependencies", d.dependencies, d.connections)}
      </div>}
      <p className="muted small">Service components are the parts of Genie Pulse itself – a problem there is ours to fix. Connections are
        checked with cheap calls; GPT and embeddings are judged from real use only, never called just to check them.</p>
    </>
  );
}
