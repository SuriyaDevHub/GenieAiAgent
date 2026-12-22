import { When } from "../time";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Input, Switch } from "@fluentui/react-components";
import { useCan } from "../api/auth";
import { api, BotList, BotTask } from "../api/client";
import { ErrorBar, Kpi } from "./common";

export default function Bots() {
  const canEdit = useCan("manager");
  const list = useQuery({ queryKey: ["bots"], queryFn: () => api.get<BotList>("/bots"), refetchInterval: 60_000 });
  const items = list.data?.items ?? [];
  const bots = new Set(items.map((b) => b.bot));
  return (
    <>
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Bots &amp; tasks</h2>
        <p className="muted">
          Found automatically from the log folders (<span className="mono">{list.data?.log_prefix}{list.data?.log_key_pattern}</span>)
          and GenieGuard reports – a new task folder appears here after its first log. Every task is triaged unless it is
          switched off. A task can have its own write-step messages (the log lines that mean the bot has started creating
          or changing records, so an automatic rerun is not safe); blank uses the global list.
        </p>
        <div className="kpis">
          <Kpi label="Bots" value={bots.size} />
          <Kpi label="Tasks" value={items.length} />
          <Kpi label="Switched off" value={items.filter((b) => !b.enabled).length} />
          <Kpi label={`Incidents (${list.data?.days ?? 30} days)`} value={items.reduce((a, b) => a + b.incidents, 0)} />
        </div>
        <ErrorBar error={list.error} />
      </div>
      <div className="card">
        {items.length === 0 && !list.isLoading && <p className="muted">No bot logs seen yet.</p>}
        {items.length > 0 && (
          <table className="t">
            <thead><tr><th>Bot</th><th>Task</th><th>Triaged</th><th>Runs seen</th><th>Incidents</th><th>Last seen</th>
              <th>Write-step messages</th></tr></thead>
            <tbody>
              {items.map((b) => <Row key={b.id} b={b} canEdit={canEdit} defaults={list.data?.default_write_step_markers ?? []} />)}
            </tbody>
          </table>
        )}
      </div>
    </>
  );
}

function Row({ b, canEdit, defaults }: { b: BotTask; canEdit: boolean; defaults: string[] }) {
  const qc = useQueryClient();
  const [markers, setMarkers] = useState((b.write_step_markers ?? []).join(", "));
  const save = useMutation({
    mutationFn: (body: Partial<{ enabled: boolean; write_step_markers: string[] }>) => api.put(`/bots/${b.id}`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["bots"] }),
  });
  const own = (b.write_step_markers ?? []).join(", ");
  return (
    <tr>
      <td>{b.bot}</td>
      <td>{b.task || <span className="muted">(no task)</span>}</td>
      <td>
        {canEdit
          ? <Switch checked={b.enabled} disabled={save.isPending} label={b.enabled ? "on" : "off"}
                    onChange={(_, d) => save.mutate({ enabled: d.checked })} />
          : <Badge color={b.enabled ? "success" : "subtle"}>{b.enabled ? "on" : "off"}</Badge>}
      </td>
      <td>{b.runs}</td>
      <td>{b.incidents}</td>
      <td><When at={b.last_seen} /></td>
      <td style={{ minWidth: 320 }}>
        {canEdit ? (
          <div className="row">
            <Input style={{ flex: 1 }} value={markers} placeholder={`global: ${defaults.join(", ")}`}
                   onChange={(_, d) => setMarkers(d.value)} />
            <Button size="small" disabled={save.isPending || markers === own}
                    onClick={() => save.mutate({ write_step_markers: markers.split(",").map((m) => m.trim()).filter(Boolean) })}>
              Save
            </Button>
          </div>
        ) : (own || <span className="muted">global list</span>)}
        <ErrorBar error={save.error} />
      </td>
    </tr>
  );
}
