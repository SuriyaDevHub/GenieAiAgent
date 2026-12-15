import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Input } from "@fluentui/react-components";
import { api } from "../../api/client";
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
