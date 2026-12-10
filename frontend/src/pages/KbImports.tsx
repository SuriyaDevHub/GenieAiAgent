import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Dropdown, Field, Input, Option, Text } from "@fluentui/react-components";
import { api, KbDoc, KbImport } from "../api/client";
import { useJob } from "../api/useJob";
import { CountChips, ErrorBar, JobStatus, Kpi, Masked } from "./common";

interface Fields { fields: string[]; required: string[]; multi: string[] }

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
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Jira imports</h2>
        <p className="muted">
          Upload the reference Jira export (CSV). Steps: map columns → preview the masked documents → process.
          The raw file holds personal data and is deleted after processing.
        </p>
        <input type="file" accept=".csv" onChange={(e) => e.target.files?.[0] && upload.mutate(e.target.files[0])} />
        {upload.isPending && <Text> Uploading…</Text>}
        <ErrorBar error={upload.error} />
        <table className="t" style={{ marginTop: 12 }}>
          <thead><tr><th>#</th><th>File</th><th>Rows</th><th>Status</th><th>Included</th><th>Uploaded</th><th /></tr></thead>
          <tbody>
            {imports.data?.map((i) => (
              <tr key={i.id} style={{ background: i.id === selected ? "#ebf3fc" : undefined }}>
                <td>{i.id}</td><td>{i.filename}</td><td>{i.row_count}</td>
                <td><Badge color={i.status === "processed" ? "success" : i.status === "failed" ? "danger" : "informative"}>{i.status}</Badge></td>
                <td>{i.stats?.included ?? "–"}</td>
                <td>{new Date(i.uploaded_at).toLocaleString()} · {i.uploaded_by}</td>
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

  const s = imp.stats ?? {};
  return (
    <>
      {imp.raw_available ? (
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
            <Kpi label="Est. tokens to embed" value={s.est_tokens?.toLocaleString()} />
          </div>
          <p className="muted">Exclusion reasons: <CountChips counts={s.exclude_reasons ?? {}} /></p>
          <p className="muted">Masked values: <CountChips counts={s.masked_values ?? {}} /></p>
        </div>
      )}
      {imp.status === "failed" && <ErrorBar error={imp.error} />}
    </>
  );
}
