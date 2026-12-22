import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Input } from "@fluentui/react-components";
import { api } from "../../api/client";
import { useCan } from "../../api/auth";
import { fmtTime, SLA_LABEL, SlaBoard, SlaState, SlaTargets } from "../../api/pulse";
import { Empty, ErrorBar, JiraLink } from "../common";

export function SlaTag({ s, due }: { s: SlaState; due?: string }) {
  const icon = { met: "✓", breached: "✕", at_risk: "!", on_track: "•" }[s];
  return <span className={`stag sla-${s}`} title={due ? `Due ${fmtTime(due)}` : undefined}><span aria-hidden>{icon}</span>{SLA_LABEL[s]}</span>;
}

/** Tickets & SLA: every Jira ticket the service raised, against the pick-up and update targets. */
export default function TicketsSla() {
  const qc = useQueryClient();
  const isManager = useCan("manager");
  const [days, setDays] = useState(30);
  const tz = useQuery({ queryKey: ["time-zones"], queryFn: () => api.get<{ team: string; choices: Record<string, string> }>("/pulse/time-zones") });
  const teamZone = tz.data ? tz.data.choices[tz.data.team] ?? tz.data.team : "India (IST)";
  const q = useQuery({ queryKey: ["pulse-sla", days], queryFn: () => api.get<SlaBoard>(`/pulse/sla?days=${days}`), refetchInterval: 60000 });
  const [edit, setEdit] = useState<SlaTargets | null>(null);
  useEffect(() => { if (q.data && !edit) setEdit(q.data.targets); }, [q.data, edit]);
  const save = useMutation({ mutationFn: (t: SlaTargets) => api.put<SlaTargets>("/pulse/sla/targets", t),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["pulse-sla"] }) });
  const s = q.data?.summary;
  const tg = q.data?.targets;
  const pct = (x?: number | null) => (x == null ? "–" : `${x}%`);
  return (
    <>
      <ErrorBar error={q.error ?? save.error} />
      <div className="pulse-kpis">
        <div className="kpi-tile blue"><span className="l">Open tickets</span><span className="v">{s?.open ?? "–"}</span></div>
        <div className="kpi-tile amber"><span className="l">At risk</span><span className="v">{s?.at_risk ?? "–"}</span></div>
        <div className="kpi-tile red"><span className="l">Breached</span><span className="v">{s?.breached ?? "–"}</span></div>
        <div className="kpi-tile green" title="Of tickets where the pick-up target is decided"><span className="l">Picked up in time</span><span className="v">{pct(s?.pickup_met_pct)}</span></div>
        <div className="kpi-tile green"><span className="l">Updated / closed in time</span><span className="v">{pct(s?.update_met_pct)}</span></div>
      </div>
      <div className="card">
        <div className="card-head"><h2>Targets</h2></div>
        {tg && <p>Pick up within <b>{tg.pickup_hours} h</b> (assign it, or move it off "To do") · close or update within <b>{tg.update_business_days} business day{tg.update_business_days > 1 ? "s" : ""}</b> (a status change or Done) · "at risk" after {tg.at_risk_pct}% of the time. Business days are Monday–Friday in the team zone ({teamZone}).</p>}
        <p className="muted">Business days are Monday–Friday (UTC); public holidays are not known to the service. Times are seen at the Jira sync, so they can be up to 5 minutes late.</p>
        {isManager && edit && (
          <div className="row filters">
            <label>Pick-up (hours)<Input type="number" value={String(edit.pickup_hours)} onChange={(_, d) => setEdit({ ...edit, pickup_hours: Number(d.value) })} /></label>
            <label>Update (business days)<Input type="number" value={String(edit.update_business_days)} onChange={(_, d) => setEdit({ ...edit, update_business_days: Number(d.value) })} /></label>
            <label>At risk at (%)<Input type="number" value={String(edit.at_risk_pct)} onChange={(_, d) => setEdit({ ...edit, at_risk_pct: Number(d.value) })} /></label>
            <Button appearance="primary" onClick={() => save.mutate(edit)} disabled={save.isPending}>Save targets</Button>
          </div>)}
      </div>
      <div className="card">
        <div className="card-head"><h2>Tickets raised by Genie Pulse</h2>
          <label className="row">Last <Input type="number" style={{ width: 70 }} value={String(days)} onChange={(_, d) => setDays(Math.max(1, Math.min(180, Number(d.value) || 30)))} /> days</label></div>
        {!q.data?.tickets.length ? <Empty title="No tickets yet">Tickets appear here once L2 raises them from an incident or a known issue.</Empty> : (
          <div className="table-scroll"><table className="t">
            <thead><tr><th>Ticket</th><th>Bot · task</th><th>Jira status</th><th>Assignee</th><th>Raised</th><th>Pick-up (2 h)</th><th>Update (1 business day)</th></tr></thead>
            <tbody>{q.data.tickets.map((t) => (
              <tr key={t.key}>
                <td><JiraLink k={t.key} /><div className="muted wrap">{t.summary}</div></td>
                <td>{t.bot}{t.task ? ` · ${t.task}` : ""}</td>
                <td>{t.status || "–"}</td>
                <td>{t.assignee || <span className="muted">unassigned</span>}</td>
                <td>{fmtTime(t.created_at)}</td>
                <td><SlaTag s={t.pickup.state} due={t.pickup.due} /><div className="muted">{t.picked_at ? fmtTime(t.picked_at) : `due ${fmtTime(t.pickup.due)}`}</div></td>
                <td><SlaTag s={t.update.state} due={t.update.due} /><div className="muted">{t.updated_at ? fmtTime(t.updated_at) : `due ${fmtTime(t.update.due)}`}</div></td>
              </tr>))}</tbody>
          </table></div>)}
      </div>
    </>
  );
}
