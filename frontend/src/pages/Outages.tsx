import { useState } from "react";
import { PlainCheck } from "./PlainText";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Field, Input, Switch, Textarea } from "@fluentui/react-components";
import { api } from "../api/client";
import { Empty, ErrorBar, Hint, scrollOnce } from "./common";
import { Versions } from "./Versions";

interface SystemData {
  name: string; owner_team: string; owner_email: string; used_by: string[]; contains: string[]; regex: string[];
  needs_correlation: boolean; outage_contacts: string[]; user_message: string; user_steps: string[];
}
interface Outage { id: number; state: string; source: string; opened_at: string; opened_by: string; note: string;
  user_message: string; eta: string; affected_runs: number; system?: string; recovered_at?: string | null }
interface SystemRow { id: string; active: boolean; version: number; updated_by: string; updated_at: string; data: SystemData;
  outage: Outage | null; can_declare: boolean }
interface Systems { systems: SystemRow[]; recent_outages: Outage[]; can_edit: boolean; source: string }

const EMPTY: SystemData = { name: "", owner_team: "", owner_email: "", used_by: [], contains: [], regex: [],
  needs_correlation: false, outage_contacts: [], user_message: "", user_steps: [] };
const lines = (v: string) => v.split("\n").map((x) => x.trim()).filter(Boolean);
const csv = (v: string) => v.split(",").map((x) => x.trim()).filter(Boolean);

export default function Outages() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["systems"], queryFn: () => api.get<Systems>("/systems"), refetchInterval: 15000 });
  const refresh = () => { qc.invalidateQueries({ queryKey: ["systems"] }); qc.invalidateQueries({ queryKey: ["deps"] }); };
  const [declaring, setDeclaring] = useState<{ id: string; name: string; note: string; user_message: string; eta: string } | null>(null);
  const [edit, setEdit] = useState<{ id: string; data: SystemData; active: boolean; isNew: boolean } | null>(null);
  const declare = useMutation({ mutationFn: () => api.post(`/systems/${encodeURIComponent(declaring!.id)}/declare`,
    { note: declaring!.note, user_message: declaring!.user_message, eta: declaring!.eta }), onSuccess: () => { setDeclaring(null); refresh(); } });
  const recover = useMutation({ mutationFn: (id: number) => api.post(`/outages/${id}/recover`), onSuccess: refresh });
  const save = useMutation({ mutationFn: () => api.put(`/systems/${encodeURIComponent(edit!.id)}`, { data: edit!.data, active: edit!.active }),
    onSuccess: () => { setEdit(null); refresh(); } });
  const canEdit = !!q.data?.can_edit;
  const down = (q.data?.systems ?? []).filter((s) => s.outage);
  const setD = (k: keyof SystemData, v: unknown) => setEdit((e) => e && { ...e, data: { ...e.data, [k]: v } });

  return (
    <>
      {down.length > 0 && (
        <div className="card alert-card">
          <h2>{down.length === 1 ? "1 system is down" : `${down.length} systems are down`}</h2>
          {down.map((s) => (
            <div key={s.id} className="outage-line">
              <Badge color="danger">DOWN</Badge> <b>{s.data.name}</b>
              <span className="muted"> since {new Date(s.outage!.opened_at).toLocaleString()} · {s.outage!.source === "manual" ? `declared by ${s.outage!.opened_by}` : `detected (${s.outage!.source})`}
                · {s.outage!.affected_runs} failed runs{s.outage!.eta ? ` · expected back ${s.outage!.eta}` : ""}</span>
              {s.outage!.user_message && <div className="quote">Users are told: “{s.outage!.user_message}”</div>}
              {s.can_declare && <div className="row" style={{ marginTop: 4 }}>
                <Button size="small" onClick={() => setDeclaring({ id: s.id, name: s.data.name, note: s.outage!.note, user_message: s.outage!.user_message, eta: s.outage!.eta })}>Update message / ETA</Button>
                <Button size="small" appearance="primary" onClick={() => recover.mutate(s.outage!.id)}>Mark recovered</Button></div>}
            </div>
          ))}
        </div>
      )}

      <div className="card">
        <div className="card-head">
          <h2>Systems the bots depend on <Hint text="While a system is down, failures that point at it are answered as “not a bot problem”, automatic reruns of tasks that use it wait, and safe runs are rerun once it is marked recovered." /></h2>
          {canEdit && <Button appearance="primary" onClick={() => setEdit({ id: "", data: EMPTY, active: true, isNew: true })}>Add system</Button>}
        </div>
        <p className="muted">Genie L2 and each system’s outage contacts can mark it down or recovered. Changes apply straight away.</p>
        <ErrorBar error={q.error || recover.error} />
        {q.data && q.data.systems.length === 0 && <Empty title="No systems yet">Add the applications and APIs the bots call (ICON, pricing API …).</Empty>}
        <table className="t">
          <thead><tr><th>System</th><th>Status</th><th>Used by</th><th>Owner</th><th>Outage contacts</th><th /></tr></thead>
          <tbody>{q.data?.systems.map((s) => (
            <tr key={s.id} className={s.active ? "" : "off"}>
              <td><b>{s.data.name}</b><div className="muted mono">{s.id} · v{s.version}</div></td>
              <td>{!s.active ? <Badge appearance="outline">not checked</Badge> : s.outage ? <Badge color="danger">DOWN</Badge> : <Badge color="success">OK</Badge>}</td>
              <td>{s.data.used_by.join(", ") || "all bots"}</td>
              <td>{s.data.owner_team || "–"}</td>
              <td className="muted">{s.data.outage_contacts.join(", ") || "L2 only"}</td>
              <td className="actions">
                {s.can_declare && s.active && !s.outage && <Button size="small" onClick={() => setDeclaring({ id: s.id, name: s.data.name, note: "", user_message: "", eta: "" })}>Mark down</Button>}
                <Button size="small" appearance="subtle" onClick={() => setEdit({ id: s.id, data: { ...EMPTY, ...s.data }, active: s.active, isNew: false })}>{canEdit ? "Edit" : "View"}</Button>
              </td>
            </tr>
          ))}</tbody>
        </table>
      </div>

      {declaring && (
        <div className="card editor" ref={scrollOnce}>
          <div className="card-head"><h2>{declaring.name} is down</h2><Button appearance="subtle" onClick={() => setDeclaring(null)}>Cancel</Button></div>
          <div className="grid2">
            <Field label="What users are told when their bot fails" hint="Shown instead of the standard text. No names or IDs.">
              <Textarea rows={3} value={declaring.user_message} placeholder={`${declaring.name} is not available at the moment. You do not need to raise a ticket.`}
                onChange={(_, d) => setDeclaring({ ...declaring, user_message: d.value })} /></Field>
              <PlainCheck message={declaring.user_message} />
            <div>
              <Field label="Expected back" hint="e.g. 15:00 or end of day"><Input value={declaring.eta} onChange={(_, d) => setDeclaring({ ...declaring, eta: d.value })} /></Field>
              <Field label="Internal note (L2 and owner team)"><Input value={declaring.note} onChange={(_, d) => setDeclaring({ ...declaring, note: d.value })} /></Field>
            </div>
          </div>
          <ErrorBar error={declare.error} />
          <Button appearance="primary" style={{ marginTop: 10 }} disabled={declare.isPending} onClick={() => declare.mutate()}>Save – tell affected users</Button>
        </div>
      )}

      {edit && (
        <div className="card editor" ref={scrollOnce}>
          <div className="card-head"><h2>{edit.isNew ? "Add system" : edit.data.name}</h2><Button appearance="subtle" onClick={() => setEdit(null)}>Close</Button></div>
          <div className="grid2">
            <Field label="ID" hint="Short, no spaces (cannot be changed later)"><Input value={edit.id} disabled={!edit.isNew || !canEdit}
              onChange={(_, d) => setEdit({ ...edit, id: d.value.replace(/\s/g, "_").toUpperCase() })} /></Field>
            <Field label="Name"><Input value={edit.data.name} disabled={!canEdit} onChange={(_, d) => setD("name", d.value)} /></Field>
            <Field label="Owner team"><Input value={edit.data.owner_team} disabled={!canEdit} onChange={(_, d) => setD("owner_team", d.value)} /></Field>
            <Field label="Owner team mailbox" hint="Told once per outage"><Input value={edit.data.owner_email} disabled={!canEdit} onChange={(_, d) => setD("owner_email", d.value)} /></Field>
            <Field label="Used by" hint="Bots or bot/task, comma separated – empty = every bot"><Input value={edit.data.used_by.join(", ")} disabled={!canEdit} onChange={(_, d) => setD("used_by", csv(d.value))} /></Field>
            <Field label="Outage contacts" hint="Console user IDs who may mark it down / recovered (besides L2)"><Input value={edit.data.outage_contacts.join(", ")} disabled={!canEdit} onChange={(_, d) => setD("outage_contacts", csv(d.value))} /></Field>
            <Field label="How it shows in a log (one phrase per line)" hint="Checked before masking, e.g. “ICON not responding”"><Textarea rows={2} value={edit.data.contains.join("\n")} disabled={!canEdit} onChange={(_, d) => setD("contains", lines(d.value))} /></Field>
            <Field label="Advanced: regular expressions (one per line)"><Textarea className="mono" rows={2} value={edit.data.regex.join("\n")} disabled={!canEdit} onChange={(_, d) => setD("regex", lines(d.value))} /></Field>
            <Field label="Standard message to users while it is down" hint="Optional – the one typed when marking it down wins"><Textarea rows={2} value={edit.data.user_message} disabled={!canEdit} onChange={(_, d) => setD("user_message", d.value)} /></Field>
            <Field label="Steps for users (one per line)"><Textarea rows={2} value={edit.data.user_steps.join("\n")} disabled={!canEdit} onChange={(_, d) => setD("user_steps", lines(d.value))} /></Field>
            <PlainCheck message={edit.data.user_message} steps={edit.data.user_steps} />
          </div>
          <Checkbox label="A log line alone is not proof – only blame it when an outage is open or several users fail at once"
            checked={edit.data.needs_correlation} disabled={!canEdit} onChange={(_, d) => setD("needs_correlation", !!d.checked)} />
          <ErrorBar error={save.error} />
          {canEdit && <div className="row" style={{ marginTop: 10 }}>
            <Switch label={edit.active ? "Checked" : "Not checked"} checked={edit.active} onChange={(_, d) => setEdit({ ...edit, active: d.checked })} />
            <Button appearance="primary" disabled={!edit.id || !edit.data.name || save.isPending} onClick={() => save.mutate()}>Save – applies immediately</Button></div>}
          {!edit.isNew && <Versions kind="systems" id={edit.id} canRestore={canEdit} onRestored={() => { setEdit(null); refresh(); }} />}
        </div>
      )}

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Outage history</h2>
        <table className="t">
          <thead><tr><th>#</th><th>System</th><th>State</th><th>How</th><th>Opened</th><th>Recovered</th><th className="n">Runs</th></tr></thead>
          <tbody>{q.data?.recent_outages.map((d) => (
            <tr key={d.id}><td>{d.id}</td><td>{d.system}</td><td>{d.state}</td><td>{d.source === "manual" ? `declared by ${d.opened_by}` : d.source}</td>
              <td>{new Date(d.opened_at).toLocaleString()}</td><td>{d.recovered_at ? new Date(d.recovered_at).toLocaleString() : "–"}</td>
              <td className="n">{d.affected_runs}</td></tr>
          ))}</tbody>
        </table>
      </div>
    </>
  );
}
