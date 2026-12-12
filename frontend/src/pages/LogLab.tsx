import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Field, Input, Textarea } from "@fluentui/react-components";
import { api, BotList, LabResult } from "../api/client";
import { BotTaskPicker, CountChips, ErrorBar, Kpi, Masked } from "./common";
import { Replay } from "./Incidents";

export default function LogLab() {
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const [markers, setMarkers] = useState("");
  const [bot, setBot] = useState("");
  const [task, setTask] = useState("");
  const bots = useQuery({ queryKey: ["bots"], queryFn: () => api.get<BotList>("/bots"), staleTime: 60_000 });
  const pickTask = (b: string, t: string) => {  // fill in the task's own write-step messages (or the global list)
    setBot(b); setTask(t);
    const bt = bots.data?.items.find((x) => x.bot === b && x.task === t);
    setMarkers(t ? (bt?.write_step_markers ?? bots.data?.default_write_step_markers ?? []).join(", ") : "");
  };
  const analyse = useMutation({
    mutationFn: () =>
      api.post<LabResult>("/lab/analyse", {
        text,
        write_step_markers: markers.trim() ? markers.split(",").map((m) => m.trim()).filter(Boolean) : null,
      }),
  });
  const loadSample = async () => setText((await api.get<{ text: string }>("/lab/sample")).text);
  const onFile = async (f?: File) => f && setText(await f.text());
  const r = analyse.data;

  return (
    <>
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Log Lab</h2>
        <p className="muted">
          Paste or upload a Genie bot log to check masking, run detection, error grouping and write-step detection.
          Nothing is stored and nothing is sent to the AI platform.
        </p>
        <Textarea value={text} onChange={(_, d) => setText(d.value)} resize="vertical" style={{ width: "100%" }}
                  textarea={{ style: { minHeight: 180, fontFamily: "Consolas, monospace", fontSize: 12 } }}
                  placeholder="Paste log text here…" />
        <div className="row" style={{ marginTop: 8 }}>
          <Button onClick={loadSample}>Load sample log</Button>
          <input type="file" accept=".log,.txt" onChange={(e) => onFile(e.target.files?.[0])} />
          <BotTaskPicker bot={bot} task={task} allLabel="No" onChange={pickTask} />
          <Field label="Write-step markers (comma separated, blank = configured)" style={{ minWidth: 320 }}>
            <Input value={markers} onChange={(_, d) => setMarkers(d.value)} placeholder="Creating ICON record, Saving to ICON" />
          </Field>
          <Button appearance="primary" disabled={!text.trim() || analyse.isPending} onClick={() => analyse.mutate()}>
            {analyse.isPending ? "Analysing…" : "Analyse"}
          </Button>
        </div>
        <ErrorBar error={analyse.error} />
      </div>

      {r && (
        <>
          <div className="card">
            <div className="kpis">
              <Kpi label="Log records" value={r.records} />
              <Kpi label="Unparsed lines" value={r.unparsed_lines} />
              <Kpi label="Runs" value={r.runs.length} />
              <Kpi label="Values masked" value={Object.values(r.masking_counts).reduce((a, b) => a + b, 0)} />
              <Kpi label="Leak gate" value={r.leak_findings.length ? <Badge color="danger">BLOCKED</Badge> : <Badge color="success">PASS</Badge>} />
            </div>
            <p className="muted">Masked: <CountChips counts={r.masking_counts} /></p>
            {r.leak_findings.length > 0 && <ErrorBar error={`Unmasked data found: ${r.leak_findings.map((f) => f.type).join(", ")}`} />}
          </div>

          {r.runs.map((run) => (
            <div className="card" key={run.index}>
              <h3 style={{ marginTop: 0 }}>
                Run {run.index}: {run.bot || "unknown bot"} {run.version && `v${run.version}`} {run.role && `· ${run.role}`}
              </h3>
              <div className="row">
                <Badge color={run.errors ? "danger" : "success"}>{run.errors} error(s)</Badge>
                <Badge color={run.write_step_reached ? "warning" : "informative"}>
                  {run.write_step_reached ? "Write step reached – auto-rerun NOT safe" : "No write step – auto-rerun allowed"}
                </Badge>
                <span className="muted">Last step: {run.last_step || "–"}</span>
              </div>

              {run.groups.map((g) => (
                <div key={g.signature} className="card" style={{ marginTop: 12, background: "#fdf3f4" }}>
                  <div className="row">
                    <strong>{g.exception_type || "Error without exception"}</strong>
                    <Badge>{g.occurrences}×</Badge>
                    <span className="mono">sig {g.signature.slice(0, 12)}</span>
                  </div>
                  <div className="mono" style={{ marginTop: 6 }}><Masked text={g.normalised_message} /></div>
                  <div className="muted" style={{ marginTop: 6 }}>
                    Affected items: {g.affected_items.length ? <Masked text={g.affected_items.join(", ")} /> : "–"}
                  </div>
                  {g.frames.length > 0 && <div className="mono" style={{ marginTop: 6 }}>{g.frames.map((f) => `at ${f}`).join("\n")}</div>}
                </div>
              ))}

              <h4>Breadcrumbs (sent to the AI as context)</h4>
              <div className="mono"><Masked text={run.breadcrumbs.join("\n") || "–"} /></div>

              <h4>Masked log</h4>
              <div className="logview mono">
                {run.log.map((l) => (
                  <div className="logline" key={l.line}>
                    <span className="muted">{l.line}</span>
                    <span className={`lvl-${l.level}`}>{l.level}</span>
                    <span><Masked text={l.text} /></span>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </>
      )}
      <Replay onDone={() => qc.invalidateQueries({ queryKey: ["incidents"] })} />
    </>
  );
}
