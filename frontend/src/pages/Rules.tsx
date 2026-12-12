import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button } from "@fluentui/react-components";
import { api } from "../api/client";
import { CATEGORY } from "./catalog";
import { ErrorBar } from "./common";

interface Rules { rules: { id: string; category: keyof typeof CATEGORY; title: string; description: string; rerun_safe: boolean; dependency: string }[] }

export default function Rules() {
  const qc = useQueryClient();
  const rules = useQuery({ queryKey: ["rules"], queryFn: () => api.get<Rules>("/triage/rules") });
  const reload = useMutation({ mutationFn: () => api.post("/triage/reload"), onSuccess: () => qc.invalidateQueries({ queryKey: ["rules"] }) });
  return (
    <>
      <div className="card">
        <div className="row"><h2 style={{ margin: 0 }}>Known-error rules</h2>
          <Button size="small" onClick={() => reload.mutate()}>Reload rules.yaml</Button></div>
        <ErrorBar error={reload.error} />
        <table className="t" style={{ marginTop: 8 }}>
          <thead><tr><th>Rule</th><th>Category</th><th>Title</th><th>Auto-rerun safe</th><th>Outage of</th></tr></thead>
          <tbody>{rules.data?.rules.map((r) => (
            <tr key={r.id}><td className="mono">{r.id}<div className="muted">{r.description}</div></td>
              <td><Badge color={CATEGORY[r.category].color}>{CATEGORY[r.category].label}</Badge></td>
              <td>{r.title}</td><td>{r.rerun_safe ? "yes" : "no"}</td><td>{r.dependency || "–"}</td></tr>
          ))}</tbody>
        </table>
      </div>
    </>
  );
}
