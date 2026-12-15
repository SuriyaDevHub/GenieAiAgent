import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Button, Dialog, DialogBody, DialogContent, DialogSurface, DialogTitle, Input, Select } from "@fluentui/react-components";
import { api } from "../../api/client";
import { AiCallFull, AiCallRow, fmtTime } from "../../api/pulse";
import { Empty, ErrorBar } from "../common";

const PURPOSE: Record<string, string> = { diagnosis: "Diagnosis (L1 answer)", l2_suggestion: "Suggestion for L2", kb_extract: "KB fix extraction" };

/** Every call to the AI platform: what it was asked (masked) and what it answered. Managers only; kept 90 days. */
export default function AiCalls() {
  const [sp] = useSearchParams();
  const [purpose, setPurpose] = useState("");
  const [run, setRun] = useState(sp.get("run") ?? "");
  const [page, setPage] = useState(0);
  const [open, setOpen] = useState<number | null>(null);
  const qs = new URLSearchParams({ limit: "50", offset: String(page * 50) });
  if (purpose) qs.set("purpose", purpose);
  if (run.trim()) qs.set("run_id", run.trim());
  const q = useQuery({ queryKey: ["ai-calls", qs.toString()], queryFn: () => api.get<{ total: number; items: AiCallRow[]; retention_days: number }>(`/pulse/ai-calls?${qs}`),
    placeholderData: keepPreviousData });
  const one = useQuery({ queryKey: ["ai-call", open], enabled: open != null, queryFn: () => api.get<AiCallFull>(`/pulse/ai-calls/${open}`) });
  return (
    <>
      <ErrorBar error={q.error ?? one.error} />
      <div className="card">
        <p className="muted">What the AI was asked – after masking and the leak check – and what it answered, kept {q.data?.retention_days ?? 90} days, then deleted automatically.
          Opening a call is recorded in the audit log.</p>
        <div className="row filters">
          <label>Purpose<Select value={purpose} onChange={(_, d) => { setPurpose(d.value); setPage(0); }}>
            <option value="">All</option>{Object.entries(PURPOSE).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select></label>
          <label>Run ID<Input value={run} onChange={(_, d) => { setRun(d.value); setPage(0); }} placeholder="run id" /></label>
          <span className="muted">{q.data?.total ?? 0} call(s)</span>
        </div>
        {!q.data?.items.length ? <Empty title="No AI calls">Calls appear when the AI is asked to diagnose a failure, suggest a fix to L2 or read a past ticket.</Empty> : (
          <div className="table-scroll"><table className="t">
            <thead><tr><th>When</th><th>Purpose</th><th>Model</th><th>Incident / ref</th><th>Prompt version</th><th>Result</th><th className="n">Tokens in / out</th><th className="n">Cost</th><th className="n">Time</th><th /></tr></thead>
            <tbody>{q.data.items.map((c) => (
              <tr key={c.id}><td>{fmtTime(c.at)}</td><td>{PURPOSE[c.purpose] ?? c.purpose}</td><td className="mono">{c.model}</td>
                <td>{c.incident_id ? <Link to={`/incidents/${c.incident_id}`}>#{c.incident_id}</Link> : c.ref || "–"}</td>
                <td className="mono">{c.prompt_version}</td><td>{c.ok ? "✓ answered" : <span className="bad">✕ {c.error || "failed"}</span>}</td>
                <td className="n">{c.tokens_in} / {c.tokens_out}</td><td className="n">${c.cost_usd.toFixed(4)}</td><td className="n">{c.latency_ms} ms</td>
                <td className="actions"><Button size="small" onClick={() => setOpen(c.id)}>Open</Button></td></tr>))}</tbody>
          </table></div>)}
        <div className="row" style={{ marginTop: 8 }}>
          <Button size="small" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</Button>
          <Button size="small" disabled={(page + 1) * 50 >= (q.data?.total ?? 0)} onClick={() => setPage(page + 1)}>Next</Button>
        </div>
      </div>
      <Dialog open={open != null} onOpenChange={(_, d) => !d.open && setOpen(null)}>
        <DialogSurface style={{ maxWidth: 960, width: "95vw" }}><DialogBody>
          <DialogTitle>AI call #{open}</DialogTitle>
          <DialogContent>
            {one.data && (<>
              <p className="muted">{fmtTime(one.data.at)} · {PURPOSE[one.data.purpose] ?? one.data.purpose} · {one.data.model} · prompt {one.data.prompt_version}
                {one.data.run_id && <> · run <span className="mono">{one.data.run_id}</span></>}</p>
              <h3>Instructions (system prompt)</h3><pre className="mono logview">{one.data.system_prompt}</pre>
              <h3>What it was asked (masked)</h3><pre className="mono logview">{one.data.prompt}</pre>
              <h3>What it answered</h3><pre className="mono logview">{one.data.answer || one.data.error || "–"}</pre>
            </>)}
          </DialogContent>
          <div className="row" style={{ justifyContent: "flex-end", marginTop: 8 }}><Button onClick={() => setOpen(null)}>Close</Button></div>
        </DialogBody></DialogSurface>
      </Dialog>
    </>
  );
}
