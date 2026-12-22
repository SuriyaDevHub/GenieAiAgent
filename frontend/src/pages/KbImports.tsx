import { fmt } from "../time";
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Dropdown, Field, Input, Option, SpinButton, Text, Textarea } from "@fluentui/react-components";
import { api, KbDoc, KbImport } from "../api/client";
import { useJob } from "../api/useJob";
import { CountChips, ErrorBar, JobStatus, Kpi, Masked } from "./common";

interface Fields { fields: string[]; required: string[]; multi: string[] }
interface JiraConfig { project_key: string; ticket_project_key: string; epic_names: string[]; summary_text: string; extra_jql: string; max_comments: number; page_size: number;
  max_issues: number; epic_link_jql: string; jira_configured: boolean; root_cause_field: string; resolution_field: string }
interface JiraCheck { epics: { name: string; key: string; summary: string; found_by: string }[]; jql: string;
  tickets_in_epics: number; summary_filter: string }

export default function KbImports() {
  const qc = useQueryClient();
  const imports = useQuery({ queryKey: ["imports"], queryFn: () => api.get<KbImport[]>("/kb/imports") });
  const [selected, setSelected] = useState<number | null>(null);
  const upload = useMutation({
    mutationFn: (f: File) => {
      const fd = new FormData();
      fd.append("file", f);
      return api.post<KbImport>("/kb/imports", fd);
    },
    onSuccess: (imp) => { qc.invalidateQueries({ queryKey: ["imports"] }); setSelected(imp.id); },
  });
  const current = imports.data?.find((i) => i.id === selected);

  return (
    <>
      <JiraImport onImported={(id) => { qc.invalidateQueries({ queryKey: ["imports"] }); setSelected(id); }} />
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Imports</h2>
        <p className="muted">
          Or upload a Jira export (CSV): map columns → preview the masked documents → process.
          Raw tickets hold personal data and are deleted after processing.
        </p>
        <input type="file" accept=".csv" onChange={(e) => e.target.files?.[0] && upload.mutate(e.target.files[0])} />
        {upload.isPending && <Text> Uploading…</Text>}
        <ErrorBar error={upload.error} />
        <table className="t" style={{ marginTop: 12 }}>
          <thead><tr><th>#</th><th>Source</th><th>Rows</th><th>Status</th><th>Included</th><th>Tiers A · B · C</th><th>Imported</th><th /></tr></thead>
          <tbody>
            {imports.data?.filter((i) => i.source !== "article" && i.source !== "group").map((i) => (
              <tr key={i.id} style={{ background: i.id === selected ? "#ebf3fc" : undefined }}>
                <td>{i.id}</td>
                <td><Badge appearance="outline">{i.source === "jira" ? "Jira" : "CSV"}</Badge> {i.filename}</td><td>{i.row_count}</td>
                <td><Badge color={i.status === "processed" ? "success" : i.status === "failed" ? "danger" : "informative"}>{i.status}</Badge></td>
                <td>{i.stats?.included ?? "–"}</td>
                <td>{i.stats?.tiers ? `${i.stats.tiers.A ?? 0} · ${i.stats.tiers.B ?? 0} · ${i.stats.tiers.C ?? 0}` : "–"}</td>
                <td>{fmt(i.uploaded_at)} · {i.uploaded_by}</td>
                <td><Button size="small" onClick={() => setSelected(i.id)}>Open</Button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {current && <ImportDetail key={current.id} imp={current} onDeleted={() => setSelected(null)} />}
    </>
  );
}

function ImportDetail({ imp, onDeleted }: { imp: KbImport; onDeleted: () => void }) {
  const qc = useQueryClient();
  const fields = useQuery({ queryKey: ["kb-fields"], queryFn: () => api.get<Fields>("/kb/fields") });
  const [mapping, setMapping] = useState<Record<string, string[]>>(imp.mapping);
  const [statuses, setStatuses] = useState((imp.filters.include_statuses ?? []).join(", "));
  const [requireRes, setRequireRes] = useState(imp.filters.require_resolution_text ?? true);
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);

  useEffect(() => {
    if (job.data && ["succeeded", "failed"].includes(job.data.status)) {
      qc.invalidateQueries({ queryKey: ["imports"] });
      qc.invalidateQueries({ queryKey: ["docs"] });
    }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  const save = useMutation({
    mutationFn: () => api.put<KbImport>(`/kb/imports/${imp.id}/mapping`, {
      mapping, filters: { include_statuses: statuses.split(",").map((s) => s.trim()).filter(Boolean),
                          require_resolution_text: requireRes } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["imports"] }); preview.mutate(); },
  });
  const preview = useMutation({
    mutationFn: () => api.get<{ documents: KbDoc[] }>(`/kb/imports/${imp.id}/preview?limit=8`),
  });
  const process = useMutation({
    mutationFn: () => api.post<{ job_id: number }>(`/kb/imports/${imp.id}/process`),
    onSuccess: (r) => setJobId(r.job_id),
  });
  const remove = useMutation({
    mutationFn: () => api.del(`/kb/imports/${imp.id}`),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["imports"] }); onDeleted(); },
  });

  const refresh = useMutation({
    mutationFn: () => api.post<{ job_id: number }>(`/kb/imports/${imp.id}/refresh`),
    onSuccess: (r) => setJobId(r.job_id),
  });

  const s = imp.stats ?? {};
  return (
    <>
      {imp.source === "jira" ? (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>{imp.filename}</h3>
          <p className="muted">
            Project {imp.jira?.project_key || "any"} · summary contains “{imp.jira?.summary_text || "anything"}” · comments: {imp.jira?.max_comments ? `last ${imp.jira.max_comments}` : "all"}
            {imp.jira?.extra_jql ? ` · extra JQL: ${imp.jira.extra_jql}` : ""}
          </p>
          {s.jira && (
            <p className="muted">Read {s.jira.scanned} tickets from {s.jira.epics?.filter((e: any) => e.key).length} epics · kept {s.jira.kept} ·
              {" "}{s.jira.comments} comments{s.jira.truncated ? " · stopped at the safety cap" : ""}</p>
          )}
          <div className="row">
            <Button appearance="primary" onClick={() => refresh.mutate()} disabled={refresh.isPending}>Refresh from Jira</Button>
            <Button appearance="subtle" onClick={() => confirm("Delete this import and its documents?") && remove.mutate()}>Delete</Button>
          </div>
          <p className="muted">Refreshing reads the epics again as a new import; approved fixes and AI results are kept.</p>
          <ErrorBar error={refresh.error} />
          <JobStatus job={job.data} />
        </div>
      ) : imp.raw_available ? (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>1 · Map columns – {imp.filename}</h3>
          <div className="grid2">
            {fields.data?.fields.map((f) => {
              const multi = fields.data!.multi.includes(f);
              const req = fields.data!.required.includes(f);
              return (
                <Field key={f} label={`${f}${req ? " *" : ""}${multi ? " (multi)" : ""}`}>
                  <Dropdown multiselect={multi} placeholder="— not mapped —"
                            selectedOptions={mapping[f] ?? []} value={(mapping[f] ?? []).join(", ")}
                            onOptionSelect={(_, d) => setMapping({ ...mapping, [f]: d.selectedOptions.filter(Boolean) })}>
                    {!multi && <Option value="">— not mapped —</Option>}
                    {imp.columns.map((c) => <Option key={c} value={c}>{c}</Option>)}
                  </Dropdown>
                </Field>
              );
            })}
          </div>
          <h3>Filters</h3>
          <div className="row">
            <Field label="Include ticket statuses (blank = all)" style={{ minWidth: 320 }}>
              <Input value={statuses} onChange={(_, d) => setStatuses(d.value)} />
            </Field>
            <Checkbox checked={requireRes} onChange={(_, d) => setRequireRes(!!d.checked)}
                      label="Require root cause or resolution text" />
          </div>
          <div className="row" style={{ marginTop: 12 }}>
            <Button onClick={() => save.mutate()} disabled={save.isPending}>Save mapping &amp; preview</Button>
            <Button appearance="primary" onClick={() => process.mutate()} disabled={process.isPending || save.isPending}>
              Process all rows
            </Button>
            <Button appearance="subtle" onClick={() => confirm("Delete this import and its documents?") && remove.mutate()}>Delete</Button>
          </div>
          <ErrorBar error={save.error || preview.error || process.error} />
          <JobStatus job={job.data} />
        </div>
      ) : (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>{imp.filename}</h3>
          <p className="muted">Processed – the raw file was deleted. Upload the export again to re-process with another mapping.</p>
          <Button appearance="subtle" onClick={() => confirm("Delete this import and its documents?") && remove.mutate()}>Delete</Button>
        </div>
      )}

      {preview.data && (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>2 · Preview (masked, first {preview.data.documents.length} rows)</h3>
          {preview.data.documents.map((d) => (
            <div key={d.jira_key} style={{ borderTop: "1px solid #eee", padding: "8px 0" }}>
              <div className="row">
                <strong>{d.jira_key}</strong>
                <Badge color={d.included ? "success" : "subtle"}>{d.included ? "included" : `excluded: ${d.exclude_reason}`}</Badge>
                <span className="muted">~{d.est_tokens} tokens · masked: <CountChips counts={d.masking_counts} /></span>
              </div>
              <div className="mono" style={{ marginTop: 4 }}><Masked text={d.masked_text ?? ""} /></div>
            </div>
          ))}
        </div>
      )}

      {imp.status === "processed" && (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>3 · Result</h3>
          <div className="kpis">
            <Kpi label="Rows" value={s.rows} />
            <Kpi label="Unique tickets" value={s.documents} />
            <Kpi label="Duplicates in file" value={s.duplicates_in_file} />
            <Kpi label="Included" value={s.included} />
            <Kpi label="Excluded" value={s.excluded} />
            <Kpi label="With exception" value={s.with_exception} />
            {s.tiers && <Kpi label="Tier A · verified fix" value={s.tiers.A ?? 0} />}
            {s.tiers && <Kpi label="Tier B · fix from comments" value={s.tiers.B ?? 0} />}
            {s.tiers && <Kpi label="Tier C · no fix found" value={s.tiers.C ?? 0} />}
            <Kpi label="Est. tokens to embed" value={s.est_tokens?.toLocaleString()} />
          </div>
          <p className="muted">Next: <a href="/kb/review">review the fixes</a> (Tier B is used for L2 only until approved), then build the index.</p>
          <p className="muted">Exclusion reasons: <CountChips counts={s.exclude_reasons ?? {}} /></p>
          <p className="muted">Masked values: <CountChips counts={s.masked_values ?? {}} /></p>
        </div>
      )}
      {imp.status === "failed" && <ErrorBar error={imp.error} />}
    </>
  );
}

function JiraImport({ onImported }: { onImported: (importId: number) => void }) {
  const cfg = useQuery({ queryKey: ["kb-jira-config"], queryFn: () => api.get<JiraConfig>("/kb/jira/config") });
  const [project, setProject] = useState("");
  const [epics, setEpics] = useState("");
  const [summary, setSummary] = useState("");
  const [jql, setJql] = useState("");
  const [maxComments, setMaxComments] = useState(0);
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);
  useEffect(() => {
    if (cfg.data) {
      setProject(cfg.data.project_key); setEpics(cfg.data.epic_names.join("\n")); setSummary(cfg.data.summary_text);
      setJql(cfg.data.extra_jql); setMaxComments(cfg.data.max_comments);
    }
  }, [cfg.data]);
  useEffect(() => {
    const id = Number((job.data?.result as Record<string, unknown> | undefined)?.import_id); if (job.data?.status === "succeeded" && id) onImported(id);
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const body = () => ({ project_key: project.trim(), epic_names: epics.split("\n").map((e) => e.trim()).filter(Boolean), summary_text: summary,
                        extra_jql: jql, max_comments: maxComments });
  const check = useMutation({ mutationFn: () => api.post<JiraCheck>("/kb/jira/check", body()) });
  const run = useMutation({ mutationFn: () => api.post<{ job_id: number }>("/kb/jira/import", body()), onSuccess: (r) => setJobId(r.job_id) });
  const busy = run.isPending || job.data?.status === "running" || job.data?.status === "queued";
  const r = job.data?.result as Record<string, any> | undefined;

  return (
    <div className="card">
      <div className="card-head"><h2>Import from Jira epics</h2></div>
      <p className="muted">
        Reads the tickets of your quarterly prod-issue epics straight from Jira, in batches of {cfg.data?.page_size ?? 50},
        with their comments. The fix is then looked for in the fix fields and the comments (see step 2).
      </p>
      {cfg.data && !cfg.data.jira_configured && <ErrorBar error="Jira is not configured – set GENIE_JIRA_BASE_URL and the login first (Admin → Integrations)." />}
      <div className="grid2">
        <Field label="Epics (one per line – Epic Name or key)" hint="e.g. GIAT 2026 Q1 - Prod Issues">
          <Textarea rows={4} value={epics} onChange={(_, d) => setEpics(d.value)} resize="vertical" />
        </Field>
        <div>
          <Field label="Jira project of the epics" hint={`e.g. GIAT – tickets the service raises go to ${cfg.data?.ticket_project_key || "GENIE_JIRA_PROJECT_KEY"}; this can be another project. Empty = any project`}>
            <Input value={project} onChange={(_, d) => setProject(d.value.toUpperCase())} />
          </Field>
          <Field style={{ marginTop: 8 }} label="Summary contains (word, any case; comma = any of)" hint="e.g. IM – leave empty for every ticket">
            <Input value={summary} onChange={(_, d) => setSummary(d.value)} />
          </Field>
          <Field label="Extra JQL (optional)" hint="e.g. status in (Resolved, Closed)" style={{ marginTop: 8 }}>
            <Input value={jql} onChange={(_, d) => setJql(d.value)} />
          </Field>
          <Field label="Comments per ticket (0 = all, N = the last N)" style={{ marginTop: 8 }}>
            <SpinButton min={0} max={500} value={maxComments} onChange={(_, d) => setMaxComments(Number(d.value ?? d.displayValue ?? 0) || 0)} />
          </Field>
        </div>
      </div>
      <div className="row" style={{ marginTop: 12 }}>
        <Button onClick={() => check.mutate()} disabled={check.isPending || !epics.trim()}>Check epics</Button>
        <Button appearance="primary" onClick={() => run.mutate()} disabled={busy || !epics.trim()}>Import from Jira</Button>
      </div>
      <ErrorBar error={check.error || run.error} />
      {check.data && (
        <>
          <table className="t" style={{ marginTop: 12 }}>
            <thead><tr><th>Epic</th><th>Found</th><th>Key</th><th>How</th></tr></thead>
            <tbody>{check.data.epics.map((e) => (
              <tr key={e.name}><td>{e.name}</td><td>{e.key ? <Badge color="success">found</Badge> : <Badge color="danger">not found</Badge>}</td>
                <td>{e.key || "–"}</td><td className="muted">{{ key: "epic key", epic_name: "Epic Name field", summary: "epic summary" }[e.found_by] ?? "–"}</td></tr>
            ))}</tbody>
          </table>
          <p className="muted">{check.data.tickets_in_epics} tickets in these epics (before the summary filter “{check.data.summary_filter}”).
            JQL: <span className="mono">{check.data.jql || "–"}</span></p>
        </>
      )}
      <JobStatus job={job.data} />
      {r && job.data?.status === "succeeded" && (
        <p className="muted">Imported {r.documents} tickets · in the knowledge base {r.included} ·
          {" "}Tier A {r.tiers?.A ?? 0} · Tier B {r.tiers?.B ?? 0} · Tier C {r.tiers?.C ?? 0} · {r.comments} comments read</p>
      )}
    </div>
  );
}
