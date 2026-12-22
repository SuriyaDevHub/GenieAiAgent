import { fmt } from "../time";
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, MessageBar, MessageBarBody } from "@fluentui/react-components";
import { api } from "../api/client";
import { useJob } from "../api/useJob";
import { ErrorBar, JobStatus, Kpi } from "./common";

interface Estimate { documents: number; already_embedded: number; to_embed: number; est_tokens: number;
                     est_cost_usd: number; provider: string; model: string; dimensions: number }
interface ConnTest { ok: boolean; error: string | null; provider: string; model: string; dimensions: number | null;
                    expected_dimensions: number; usage_tokens: number; latency_ms: number;
                    auth: { mode: string; openam_cached?: boolean; ai_user?: string } }
interface IndexStatus { state: string; reason: string; version: number | null }
interface Version { version: number; created_at: string; created_by: string; provider: string; model: string;
                    dimensions: number; doc_count: number; is_active: boolean; tokens_used: number; cost_usd: number;
                    snapshot: boolean | null }

export default function KbIndex() {
  const qc = useQueryClient();
  const reload = useMutation({
    mutationFn: () => api.post<IndexStatus>("/kb/index/reload", {}),
    onSuccess: () => ["versions", "meta"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })),
  });
  const estimate = useQuery({ queryKey: ["estimate"], queryFn: () => api.post<Estimate>("/kb/index/estimate", {}) });
  const versions = useQuery({ queryKey: ["versions"], queryFn: () => api.get<{ items: Version[]; snapshot_enabled: boolean; status: IndexStatus }>("/kb/index/versions") });
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);
  const build = useMutation({
    mutationFn: () => api.post<{ job_id: number }>("/kb/index/build", {}),
    onSuccess: (r) => setJobId(r.job_id),
  });
  const conn = useMutation({ mutationFn: () => api.post<ConnTest>("/kb/embedding/test") });
  const snap = useMutation({
    mutationFn: (v: number) => api.post(`/kb/index/versions/${v}/snapshot`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["versions"] }),
  });
  const activate = useMutation({
    mutationFn: (v: number) => api.post(`/kb/index/versions/${v}/activate`),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["versions"] }); qc.invalidateQueries({ queryKey: ["meta"] }); },
  });
  useEffect(() => {
    if (job.data?.status === "succeeded" || job.data?.status === "failed") {
      ["versions", "estimate", "meta"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
    }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const e = estimate.data;

  return (
    <>
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Embeddings &amp; FAISS index</h2>
        <p className="muted">
          Only new or changed documents are sent to the embedding model; earlier embeddings are reused from the cache.
          Every build creates a new index version, and you can switch back to an older one at any time.
        </p>
        {e && (
          <>
            <div className="kpis">
              <Kpi label="Included documents" value={e.documents} />
              <Kpi label="Already embedded" value={e.already_embedded} />
              <Kpi label="To embed now" value={e.to_embed} />
              <Kpi label="Est. tokens" value={e.est_tokens.toLocaleString()} />
              <Kpi label="Est. cost" value={`$${e.est_cost_usd.toFixed(4)}`} />
            </div>
            <p className="muted">Model: {e.model} ({e.dimensions} dims) via {e.provider}</p>
            {e.provider === "local_hash" && (
              <MessageBar intent="warning"><MessageBarBody>
                Development embeddings (local_hash). Configure the AI platform embedding model before UAT.
              </MessageBarBody></MessageBar>
            )}
          </>
        )}
        <div className="row" style={{ marginTop: 12 }}>
          <Button appearance="primary" disabled={!e?.documents || build.isPending || job.data?.status === "running"}
                  onClick={() => build.mutate()}>Build new index version</Button>
          <Button onClick={() => estimate.refetch()}>Refresh estimate</Button>
          <Button onClick={() => conn.mutate()} disabled={conn.isPending}>
            {conn.isPending ? "Testing…" : "Test AI platform connection"}
          </Button>
        </div>
        {conn.data && (
          <MessageBar intent={conn.data.ok ? "success" : "error"} style={{ marginTop: 8 }}>
            <MessageBarBody>
              {conn.data.ok
                ? `Connected: ${conn.data.model} returned ${conn.data.dimensions} dimensions in ${conn.data.latency_ms} ms` +
                  (conn.data.usage_tokens ? ` · ${conn.data.usage_tokens} tokens` : "") +
                  ` · auth ${conn.data.auth.mode}` +
                  (conn.data.auth.mode === "openam" ? ` (OpenAM token ${conn.data.auth.openam_cached ? "✓" : "–"})` : "") +
                  (conn.data.dimensions !== conn.data.expected_dimensions ? ` · WARNING: expected ${conn.data.expected_dimensions}` : "")
                : `Failed (${conn.data.auth.mode}): ${conn.data.error}`}
            </MessageBarBody>
          </MessageBar>
        )}
        <ErrorBar error={estimate.error || build.error || activate.error} />
        <JobStatus job={job.data} />
        {job.data?.status === "succeeded" && (
          <p className="muted">Built v{String(job.data.result.version)} · {String(job.data.result.new_embeddings)} new embeddings ·
            {" "}{String(job.data.result.tokens_used)} tokens · ${String(job.data.result.cost_usd)}</p>
        )}
      </div>
      <div className="card">
        <h3 style={{ marginTop: 0 }}>Index versions</h3>
        <p className="muted">Each version is also saved to <span className="mono">faiss/v&lt;n&gt;/</span> in the S3 bucket
          (masked embeddings only). If the server's copy is lost, it is restored from there automatically – no new
          embedding cost.</p>
        {versions.data?.status && versions.data.status.state !== "loaded" && versions.data.status.state !== "not_built" && (
          <MessageBar intent="error" style={{ marginBottom: 8 }}><MessageBarBody>
            <b>The knowledge base is not in use:</b> {versions.data.status.reason}. The service retries every minute and
            after each sign-in; you can also{" "}
            <Button size="small" disabled={reload.isPending} onClick={() => reload.mutate()}>Reload index now</Button>
          </MessageBarBody></MessageBar>
        )}
        {versions.data?.status?.state === "loaded" && <p><Badge appearance="tint" color="success">In use</Badge> {versions.data.status.reason}</p>}
        <ErrorBar error={snap.error || reload.error} />
        <table className="t">
          <thead><tr><th>Version</th><th>Created</th><th>Model</th><th>Docs</th><th>Tokens</th><th>Cost</th><th>S3 snapshot</th><th /></tr></thead>
          <tbody>
            {versions.data?.items.map((v) => (
              <tr key={v.version}>
                <td>v{v.version} {v.is_active && <Badge color="success">active</Badge>}</td>
                <td>{fmt(v.created_at)} · {v.created_by}</td>
                <td>{v.model} ({v.provider})</td><td>{v.doc_count}</td><td>{v.tokens_used.toLocaleString()}</td>
                <td>${v.cost_usd.toFixed(4)}</td>
                <td>{v.snapshot === null ? <span className="muted">off</span>
                  : v.snapshot ? <Badge color="success" appearance="tint">saved</Badge>
                  : <><Badge color="warning" appearance="tint">missing</Badge>{" "}
                      <Button size="small" disabled={snap.isPending} onClick={() => snap.mutate(v.version)}>Upload</Button></>}</td>
                <td>{!v.is_active && <Button size="small" onClick={() => activate.mutate(v.version)}>Activate</Button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
