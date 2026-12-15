import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@fluentui/react-components";
import { api } from "../../api/client";
import { useCan } from "../../api/auth";
import { fmtTime, HealthSnap } from "../../api/pulse";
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
