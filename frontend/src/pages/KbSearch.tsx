import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Badge, Button, Textarea } from "@fluentui/react-components";
import { api, SearchResult } from "../api/client";
import { BotTaskPicker, CountChips, ErrorBar, Masked } from "./common";

const BAND = { high: "success", similar: "warning", low: "subtle" } as const;

export default function KbSearch() {
  const [text, setText] = useState("");
  const [bot, setBot] = useState("");
  const [task, setTask] = useState("");
  const search = useMutation({ mutationFn: () => api.post<SearchResult>("/kb/search", { text, bot, task }) });
  const r = search.data;
  return (
    <>
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Search test</h2>
        <p className="muted">
          Paste an error message or log excerpt. It is masked first, then compared with past tickets.
          "high" means the past fix can be reused without the LLM; "similar" means it is given to the LLM as context.
          Pick a bot and task to see how the triage ranks tickets whose summary names that task first.
        </p>
        <Textarea value={text} onChange={(_, d) => setText(d.value)} style={{ width: "100%" }}
                  textarea={{ style: { minHeight: 120, fontFamily: "Consolas, monospace", fontSize: 12 } }} />
        <div className="row" style={{ marginTop: 8 }}>
          <BotTaskPicker bot={bot} task={task} allLabel="No" onChange={(b, t) => { setBot(b); setTask(t); }} />
          <Button appearance="primary" disabled={text.trim().length < 3 || search.isPending} onClick={() => search.mutate()}>Search</Button>
        </div>
        <ErrorBar error={search.error} />
      </div>
      {r && (
        <div className="card">
          <p className="muted">Index v{r.index_version} · query masked: <CountChips counts={r.masking_counts} /></p>
          <div className="mono" style={{ marginBottom: 12 }}><Masked text={r.masked_query} /></div>
          {r.results.length === 0 && <p>No matches.</p>}
          {r.results.map((h) => (
            <div key={h.doc_id} style={{ borderTop: "1px solid #eee", padding: "8px 0" }}>
              <div className="row">
                <strong>{h.jira_key}</strong>
                <Badge color={BAND[h.band]}>{h.band} · {h.score.toFixed(3)}</Badge>
                {h.match && <Badge appearance="outline" color="brand">same {h.match}</Badge>}
                {h.tier && <Badge appearance="outline" color={h.tier === "A" ? "success" : "warning"}>
                  {h.tier === "A" ? "verified fix" : "unverified fix – L2 only"}</Badge>}
                <span><Masked text={h.summary} /></span>
              </div>
              <div className="mono" style={{ marginTop: 4 }}><Masked text={h.text} /></div>
            </div>
          ))}
        </div>
      )}
    </>
  );
}
