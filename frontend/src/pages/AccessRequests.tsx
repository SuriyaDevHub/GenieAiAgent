import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Field, Input } from "@fluentui/react-components";
import { Link } from "react-router-dom";
import { useCan } from "../api/auth";
import { api } from "../api/client";
import { fmt } from "../time";
import { Empty, ErrorBar, Hint } from "./common";

interface Row { id: number; incident_id: number; user_id: string; bot: string; task: string; needed: string; status: string;
  jira_key: string; jira_status: string; resolution: string; note: string; error: string; submitted_at: string }
interface Cfg { project: string; issue_type: string; epic: string; label: string; team: string }

const STATE: Record<string, { label: string; color: "informative" | "warning" | "success" | "danger" | "subtle" }> = {
  pending: { label: "Waiting for Jira", color: "warning" }, raised: { label: "In Jira", color: "informative" },
  linked: { label: "Already requested", color: "subtle" }, handled: { label: "Closed", color: "success" },
  failed: { label: "Jira refused", color: "danger" },
};

/** Users who lack access to a bot, task or Genie business drive ask for it from GenieGuard; the Genie team gets it in Jira. */
export default function AccessRequests() {
  const q = useQuery({ queryKey: ["access-requests"], queryFn: () => api.get<{ items: Row[]; settings: Cfg }>("/access-requests") });
  const rows = q.data?.items ?? [];
  const open = rows.filter((r) => r.status !== "handled").length;
  return (
    <>
      <div className="card">
        <div className="card-head">
          <h2>Access requests ({open} open) <Hint text="Raised from the GenieGuard window when a known-error card says the user needs access. One Jira request per user, bot and task – asking again shows 'already requested'. Done in Jira emails the user 'access granted'; Won't Do / Declined emails 'declined'. These are never bot failures or known issues." /></h2>
        </div>
        <ErrorBar error={q.error} />
        {!rows.length && !q.isLoading ? <Empty title="No access requests in the last 60 days" /> : (
          <div className="table-wrap"><table className="t">
            <thead><tr><th>Asked</th><th>Employee no.</th><th>Bot · task</th><th>Access needed</th><th>State</th><th>Jira</th><th /></tr></thead>
            <tbody>{rows.map((r) => (
              <tr key={r.id}>
                <td className="nowrap">{fmt(r.submitted_at)}</td>
                <td className="mono">{r.user_id || "–"}</td>
                <td>{r.bot}{r.task && <> · {r.task}</>}</td>
                <td>{r.needed || "–"}</td>
                <td><Badge appearance="tint" color={STATE[r.status]?.color ?? "subtle"}>{STATE[r.status]?.label ?? r.status}</Badge>
                  {r.error && <div className="muted small">{r.error}</div>}</td>
                <td>{r.jira_key ? <>{r.jira_key}<div className="muted small">{r.jira_status}{r.resolution && ` · ${r.resolution}`}</div></> : "–"}</td>
                <td><Link to={`/incidents/${r.incident_id}`}>Incident #{r.incident_id}</Link></td>
              </tr>))}</tbody>
          </table></div>)}
      </div>
      {q.data && <Settings cfg={q.data.settings} />}
    </>
  );
}

function Settings({ cfg }: { cfg: Cfg }) {
  const canEdit = useCan("manager");
  const qc = useQueryClient();
  const [v, setV] = useState<Cfg>(cfg);
  const save = useMutation({ mutationFn: () => api.put<Cfg>("/access-requests/settings", { label: v.label, team: v.team }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["access-requests"] }) });
  const set = (k: keyof Cfg) => (_: unknown, d: { value: string }) => setV({ ...v, [k]: d.value });
  return (
    <div className="card">
      <div className="card-head"><h3 style={{ margin: 0 }}>Where access requests go <Hint text="The Genie team owns bot and task access and the Genie business drives. Access requests use the same Jira project, issue type and epic as incident tickets – only the label differs." /></h3></div>
      <div className="grid2">
        <Field label="Jira project · issue type · epic (as incident tickets)">
          <Input value={`${cfg.project || "–"} · ${cfg.issue_type || "–"} · ${cfg.epic || "no epic"}`} disabled /></Field>
        <Field label="Label"><Input value={v.label} disabled={!canEdit} onChange={set("label")} /></Field>
        <Field label="Team name (shown in emails)"><Input value={v.team} disabled={!canEdit} onChange={set("team")} /></Field>
      </div>
      <p className="muted small">The request holds the employee number, bot, task, the access needed and the date – never logs, names or emails.</p>
      <ErrorBar error={save.error} />
      {canEdit && <Button appearance="primary" disabled={save.isPending} onClick={() => save.mutate()}>Save</Button>}
      {save.isSuccess && <span className="ok-line small"> Saved.</span>}
    </div>
  );
}
