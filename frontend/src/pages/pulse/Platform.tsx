import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Input, Select } from "@fluentui/react-components";
import { api, BotList } from "../../api/client";
import { ErrorBar } from "../common";

interface Plat { env: string; version: string; models: Record<string, string | number>; role_groups: Record<string, string[]>;
  settings: { name: string; env: string; value: unknown }[]; prompts: { purpose: string; version: string; text: string }[]; note: string }

const show = (v: unknown) => v === null || v === undefined || v === "" ? "–" : typeof v === "object" ? JSON.stringify(v) : String(v);

/** Read-only view of how this instance is set up: models, AD groups, AI instructions and every setting (secrets hidden). */
export default function Platform() {
  const q = useQuery({ queryKey: ["pulse-platform"], queryFn: () => api.get<Plat>("/pulse/platform") });
  const [f, setF] = useState("");
  const p = q.data;
  const rows = (p?.settings ?? []).filter((s) => !f || (s.env + show(s.value)).toLowerCase().includes(f.toLowerCase()));
  return (
    <>
      <ErrorBar error={q.error} />
      <p className="muted">{p?.note}</p>
      <div className="grid2">
        <div className="card"><div className="card-head"><h2>AI models</h2></div>
          <table className="t"><tbody>{Object.entries(p?.models ?? {}).map(([k, v]) => <tr key={k}><td>{k.replace(/_/g, " ")}</td><td className="mono">{show(v)}</td></tr>)}</tbody></table></div>
        <div className="card"><div className="card-head"><h2>Roles → AD groups</h2></div>
          <table className="t"><tbody>{Object.entries(p?.role_groups ?? {}).map(([r, g]) => <tr key={r}><td>{r}</td><td className="mono">{g.length ? g.join(", ") : "–"}</td></tr>)}</tbody></table></div>
      </div>
      <TimeZones />
      <div className="card"><div className="card-head"><h2>AI instructions (prompts)</h2></div>
        <p className="muted">The version is a fingerprint of the text; every AI call records the version it used.</p>
        {p?.prompts.map((x) => (
          <details key={x.purpose} className="prompt"><summary><b>{x.purpose}</b> <span className="mono">{x.version}</span></summary>
            <pre className="mono logview">{x.text}</pre></details>))}
      </div>
      <div className="card"><div className="card-head"><h2>Settings</h2><Input placeholder="Filter" value={f} onChange={(_, d) => setF(d.value)} /></div>
        <div className="table-scroll"><table className="t"><thead><tr><th>Setting</th><th>Value</th></tr></thead>
          <tbody>{rows.map((s) => <tr key={s.name}><td className="mono">{s.env}</td><td className="mono wrap">{show(s.value)}</td></tr>)}</tbody></table></div>
      </div>
    </>
  );
}

interface TzSettings { team: string; bots: Record<string, string>; choices: Record<string, string> }

/** Team zone (Jira tickets, team e-mails, SLA business days) and each bot's default PC zone. Saved in the database. */
function TimeZones() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["time-zones"], queryFn: () => api.get<TzSettings>("/pulse/time-zones") });
  const bots = useQuery({ queryKey: ["bots"], queryFn: () => api.get<BotList>("/bots") });
  const save = useMutation({
    mutationFn: (body: Partial<TzSettings>) => api.put("/pulse/time-zones", body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["time-zones"] }),
  });
  const t = q.data;
  if (!t) return <ErrorBar error={q.error} />;
  const names = Array.from(new Set((bots.data?.items ?? []).map((b) => b.bot))).sort();
  const opts = Object.entries(t.choices);
  return (
    <div className="card"><div className="card-head"><h2>Time zones</h2></div>
      <ErrorBar error={save.error} />
      <p className="muted">Everything is stored in UTC. Each person picks how the console shows times in the top bar (Auto = their PC).
        The team zone is used for Jira tickets, team e-mails and SLA business days. A bot's zone is used for “on the user's PC”
        times only when GenieGuard did not report the PC's zone and it could not be worked out from the log.</p>
      <div className="row filters">
        <label>Team zone{" "}
          <Select value={t.team} onChange={(_, d) => save.mutate({ team: d.value })}>
            {opts.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </Select></label>
      </div>
      {names.length > 0 && (
        <div className="table-scroll"><table className="t"><thead><tr><th>Bot</th><th>Default PC zone</th></tr></thead>
          <tbody>{names.map((b) => (
            <tr key={b}><td>{b}</td><td>
              <Select style={{ maxWidth: 320 }} value={t.bots[b] ?? ""} onChange={(_, d) => save.mutate({ bots: { ...t.bots, [b]: d.value } })}>
                <option value="">Not set</option>
                {opts.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </Select></td></tr>))}
          </tbody></table></div>)}
      {save.isPending && <Button disabled appearance="subtle">Saving…</Button>}
    </div>
  );
}
