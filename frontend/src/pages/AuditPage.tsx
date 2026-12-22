import { When } from "../time";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";

interface Entry { id: number; at: string; actor: string; action: string; entity: string; entity_id: string;
                  details: Record<string, unknown> }

export default function AuditPage() {
  const q = useQuery({ queryKey: ["audit"], queryFn: () => api.get<Entry[]>("/audit?limit=200") });
  return (
    <div className="card">
      <h2>Audit log</h2>
      <table className="t">
        <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Entity</th><th>Details</th></tr></thead>
        <tbody>
          {q.data?.map((e) => (
            <tr key={e.id}>
              <td><When at={e.at} seconds /></td><td>{e.actor}</td><td>{e.action}</td>
              <td>{e.entity} {e.entity_id}</td><td className="mono">{JSON.stringify(e.details)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
