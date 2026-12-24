import { When } from "../time";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Input, Select, Switch, Textarea } from "@fluentui/react-components";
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
      {useCan("admin") && <ReadsBot bots={[...bots].sort()} />}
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

type Profiles = { defaults: Record<string, string | number>; fields: Record<string, string>; bots: Record<string, Record<string, string | number>> };
const SAMPLE = "12/23/2026 7:43:41 PM\t[INFO] : IM PROD Bot triggered;\n12/23/2026 7:43:41 PM\t[INFO] : Version : Ver. 4.2.1;\n12/23/2026 7:43:41 PM\t[INFO] : Task : MF Task;";

/** FR-29: GenieGuard is generic – it finds each task run from the log the bot writes. This is the only per-bot
 * knowledge it needs; the defaults fit today's Genie bots. */
function ReadsBot({ bots }: { bots: string[] }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["bot-profiles"], queryFn: () => api.get<Profiles>("/bots/profiles") });
  const [bot, setBot] = useState("");
  const [vals, setVals] = useState<Record<string, string>>({});
  const [sample, setSample] = useState(SAMPLE);
  const cur = bot || bots[0] || "";
  const own = q.data?.bots[cur] ?? {};
  const shown = (f: string) => vals[f] ?? String(own[f] ?? q.data?.defaults[f] ?? "");
  const changed = Object.keys(vals).length > 0;
  const test = useMutation({
    mutationFn: () => api.post<{ bot: string; task: string; version: string }>("/bots/profiles/test", { values: { ...own, ...vals }, sample }),
  });
  const save = useMutation({
    mutationFn: (reset: boolean) => api.put(`/bots/profiles/${encodeURIComponent(cur)}`, { values: reset ? null : { ...own, ...vals } }),
    onSuccess: () => { setVals({}); qc.invalidateQueries({ queryKey: ["bot-profiles"] }); },
  });
  if (!q.data || !cur) return null;
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>How GenieGuard reads a bot</h3>
      <p className="muted">
        GenieGuard works the same way for every bot: it opens the bot, and each task the user runs writes a new log file
        whose first lines name the bot and the task. The defaults fit today's Genie bots – change them only for a bot that
        writes its log differently. GenieGuard picks up a change the next time a bot is opened.
      </p>
      <div className="row" style={{ gap: 8, marginBottom: 8 }}>
        <Select value={cur} onChange={(_, d) => { setBot(d.value); setVals({}); test.reset(); }}>
          {bots.map((b) => <option key={b} value={b}>{b}{q.data?.bots[b] ? " (own settings)" : ""}</option>)}
        </Select>
        {Object.keys(own).length > 0 ? <Badge appearance="tint">own settings</Badge> : <Badge appearance="outline">defaults</Badge>}
      </div>
      <table className="t">
        <tbody>{Object.entries(q.data.fields).map(([f, label]) => (
          <tr key={f}>
            <td style={{ width: "40%" }}>{label}</td>
            <td><Input className="mono" style={{ width: "100%" }} value={shown(f)}
                       onChange={(_, d) => setVals((v) => ({ ...v, [f]: d.value }))} /></td>
          </tr>))}</tbody>
      </table>
      <div style={{ marginTop: 10 }}>
        <div className="small muted">Try it on the first lines of one of this bot's logs (dummy values only):</div>
        <Textarea className="mono" style={{ width: "100%" }} rows={3} value={sample} onChange={(_, d) => setSample(d.value)} />
      </div>
      <div className="row" style={{ gap: 8, marginTop: 8 }}>
        <Button onClick={() => test.mutate()} disabled={test.isPending}>Try it</Button>
        <Button appearance="primary" disabled={!changed || save.isPending} onClick={() => save.mutate(false)}>Save for {cur}</Button>
        <Button disabled={Object.keys(own).length === 0 || save.isPending} onClick={() => save.mutate(true)}>Back to the defaults</Button>
        {test.data && <span className="small">Bot: <b>{test.data.bot || "–"}</b> · Task: <b>{test.data.task || "– not found"}</b> · Version: <b>{test.data.version || "–"}</b></span>}
      </div>
      <ErrorBar error={test.error || save.error} />
    </div>
  );
}
