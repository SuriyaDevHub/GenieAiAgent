import { fmt } from "../time";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button } from "@fluentui/react-components";
import { api } from "../api/client";
import { ErrorBar } from "./common";

interface V { version: number; action: string; active: boolean; changed_by: string; at: string }

/** Who changed a rule or system and when; any earlier version can be saved again. */
export function Versions({ kind, id, canRestore, onRestored }: { kind: "rules" | "systems"; id: string; canRestore: boolean; onRestored: () => void }) {
  const q = useQuery({ queryKey: ["versions", kind, id], queryFn: () => api.get<{ versions: V[] }>(`/${kind}/${encodeURIComponent(id)}/versions`) });
  const restore = useMutation({ mutationFn: (v: number) => api.post(`/${kind}/${encodeURIComponent(id)}/restore/${v}`), onSuccess: onRestored });
  return (
    <details className="versions">
      <summary>History ({q.data?.versions.length ?? 0} versions)</summary>
      <ErrorBar error={q.error || restore.error} />
      <table className="t compact">
        <thead><tr><th>Version</th><th>What</th><th>By</th><th>When</th><th /></tr></thead>
        <tbody>{q.data?.versions.map((v, i) => (
          <tr key={v.version}><td>v{v.version}</td><td>{v.action}{v.active ? "" : " (off)"}</td><td>{v.changed_by}</td>
            <td>{fmt(v.at)}</td>
            <td>{canRestore && i > 0 && <Button size="small" onClick={() => restore.mutate(v.version)}>Go back to this</Button>}</td></tr>
        ))}</tbody>
      </table>
    </details>
  );
}
