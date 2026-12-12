import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Input } from "@fluentui/react-components";
import { useCan } from "../api/auth";
import { api } from "../api/client";
import { ErrorBar } from "./common";

interface Deps {
  registry: { id: string; name: string; owner_team: string; used_by_bots: string[]; also_requires_correlation: boolean }[];
  incidents: { id: number; dependency_id: string; state: string; source: string; opened_at: string;
               recovered_at: string | null; affected_runs: number; note: string; opened_by: string }[];
}

export default function Outages() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["deps"], queryFn: () => api.get<Deps>("/dependencies"), refetchInterval: 15000 });
  const [note, setNote] = useState("");
  const canAct = useCan("admin");
  const refresh = () => qc.invalidateQueries({ queryKey: ["deps"] });
  const declare = useMutation({ mutationFn: (id: string) => api.post(`/dependencies/${id}/declare`, { note }), onSuccess: refresh });
  const recover = useMutation({ mutationFn: (id: number) => api.post(`/dependency-incidents/${id}/recover`), onSuccess: refresh });
  const open = new Map((q.data?.incidents ?? []).filter((d) => d.state !== "RECOVERED").map((d) => [d.dependency_id, d]));

  return (
    <>
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Systems &amp; outages</h2>
        <p className="muted">
          When a system is marked down, failures that point at it are answered as "not a bot problem", GenieGuard warns
          users before they start a bot that uses it, and safe runs are rerun when it is marked as recovered.
        </p>
        {canAct && <div className="row"><Input placeholder="Note for a new outage (optional)" value={note} onChange={(_, d) => setNote(d.value)} style={{ minWidth: 320 }} /></div>}
        <table className="t" style={{ marginTop: 12 }}>
          <thead><tr><th>System</th><th>Owner</th><th>Used by</th><th>Status</th><th /></tr></thead>
          <tbody>
            {q.data?.registry.map((d) => {
              const di = open.get(d.id);
              return (
                <tr key={d.id}>
                  <td>{d.name}<div className="muted mono">{d.id}</div></td><td>{d.owner_team}</td>
                  <td>{d.used_by_bots.join(", ") || "all bots"}</td>
                  <td>{di ? <Badge color="danger">DOWN since {new Date(di.opened_at).toLocaleTimeString()} · {di.affected_runs} runs</Badge> : <Badge color="success">OK</Badge>}</td>
                  <td>{!canAct ? null : di ? <Button size="small" onClick={() => recover.mutate(di.id)}>Mark recovered</Button>
                          : <Button size="small" onClick={() => declare.mutate(d.id)}>Declare outage</Button>}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        <ErrorBar error={q.error || declare.error || recover.error} />
      </div>
      <div className="card">
        <h3 style={{ marginTop: 0 }}>Outage history</h3>
        <table className="t">
          <thead><tr><th>#</th><th>System</th><th>State</th><th>Detected by</th><th>Opened</th><th>Recovered</th><th>Runs</th><th>Note</th></tr></thead>
          <tbody>
            {q.data?.incidents.map((d) => (
              <tr key={d.id}><td>{d.id}</td><td>{d.dependency_id}</td><td>{d.state}</td><td>{d.source} · {d.opened_by}</td>
                <td>{new Date(d.opened_at).toLocaleString()}</td><td>{d.recovered_at ? new Date(d.recovered_at).toLocaleString() : "–"}</td>
                <td>{d.affected_runs}</td><td>{d.note}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
