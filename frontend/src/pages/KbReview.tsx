import { useEffect, useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Dropdown, Field, Input, MessageBar, MessageBarBody, Option, Tab, TabList, Textarea } from "@fluentui/react-components";
import { api } from "../api/client";
import { useCan } from "../api/auth";
import { useJob } from "../api/useJob";
import { UserTextEditor } from "./PlainText";
import { ErrorBar, JobStatus, Kpi, Masked } from "./common";
import KbGroups from "./KbGroups";

const PAGE = 20;

interface Comment { n: number; at: string; role: string; score: number; labels: string[]; text: string }
interface ReviewDoc {
  id: number; jira_key: string; status: string; created: string; resolved: string; summary: string; exception_type: string;
  tier: string; fix_source: string; root_cause: string; resolution: string; symptom: string;
  evidence: { n: number; score: number | null; labels: string[]; section?: string }[]; comments: Comment[];
  sections: { problem: string; cause: string; resolution: string; found: string[] } | null;
  review_status: string; reviewed_by: string | null; reviewed_at: string | null;
  ai: { confidence: number; applied: boolean; resolved: boolean; suggested_root_cause?: string; cause_confidence?: number } | null;
  included: boolean; exclude_reason: string; group_key: string; group_size: number;
  user_text: { message: string; steps: string[] } | null;
}
interface ReviewList { total: number; counts: Record<string, number>; sources?: Record<string, number>; items: ReviewDoc[] }
interface Estimate { tickets: number; max_per_click: number; est_tokens_in: number; est_cost_usd_max: number;
  used_today: number; daily_cap: number; model: string; enabled: boolean }

const TIER: Record<string, { label: string; color: "success" | "warning" | "subtle"; help: string }> = {
  A: { label: "Tier A · verified", color: "success", help: "Fix field, the description's Resolution section on a resolved ticket, or approved by a reviewer – may be shown to users." },
  B: { label: "Tier B · unverified", color: "warning", help: "Found in the comments or by AI – L2 only until approved." },
  C: { label: "Tier C · no fix", color: "subtle", help: "Only the symptom is known – not in the index unless a fix is added." },
};
const SOURCE: Record<string, string> = { field: "fix field", description: "Description · Resolution section", comment: "best comment", ai: "AI extraction", reviewer: "written by reviewer" };

const SOURCE_SHORT: Record<string, string> = { description: "description", comment: "comment", field: "fix field",
  ai: "AI read", reviewer: "reviewer", none: "no fix found" };

export default function KbReview() {
  const [view, setView] = useState<"groups" | "tickets">("groups");
  return (
    <>
      <TabList selectedValue={view} onTabSelect={(_, d) => setView(d.value as "groups" | "tickets")} style={{ marginBottom: 8 }}>
        <Tab value="groups">Problem groups</Tab><Tab value="tickets">Single tickets</Tab>
      </TabList>
      {view === "groups" ? <KbGroups /> : <TicketReview />}
    </>
  );
}

function TicketReview() {
  const qc = useQueryClient();
  const isManager = useCan("manager");
  const [tier, setTier] = useState("");
  const [review, setReview] = useState("");
  const [source, setSource] = useState("");
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<number | null>(null);
  const params = new URLSearchParams({ tier, review, source, q, offset: String(offset), limit: String(PAGE) });
  const list = useQuery({ queryKey: ["kb-review", tier, review, source, q, offset],
    queryFn: () => api.get<ReviewList>(`/kb/review?${params}`), placeholderData: keepPreviousData });
  const c = list.data?.counts ?? {};
  const total = list.data?.total ?? 0;

  return (
    <>
      <div className="card">
        <div className="card-head"><h2>Review fixes</h2></div>
        <p className="muted">
          Jira tickets rarely say how they were fixed, so the fix is taken from a fix field, the description's "Resolution description" section, the best comment, or an optional AI
          read of the comments. Unverified fixes (Tier B) are used for L2 only; approving one makes it Tier A, which may be
          shown to users. Start at the top – the most frequent problems come first. Rebuild the index after reviewing.
        </p>
        <div className="kpis">
          <Kpi label="Tickets" value={c.total ?? "–"} />
          <Kpi label="Tier A · verified" value={c.A ?? 0} />
          <Kpi label="Tier B · L2 only" value={c.B ?? 0} />
          <Kpi label="Tier C · no fix" value={c.C ?? 0} />
          <Kpi label="Waiting for review" value={c.pending ?? 0} />
          <Kpi label="Fixed by AI read" value={c.ai_extracted ?? 0} />
        </div>
      </div>

      {isManager && <AiExtract onDone={() => qc.invalidateQueries({ queryKey: ["kb-review"] })} />}

      <div className="card">
        <div className="row">
          <Dropdown value={tier ? TIER[tier].label : "All tiers"} selectedOptions={[tier]}
                    onOptionSelect={(_, d) => { setTier(d.optionValue ?? ""); setOffset(0); }}>
            <Option value="">All tiers</Option>
            {Object.entries(TIER).map(([k, t]) => <Option key={k} value={k}>{t.label}</Option>)}
          </Dropdown>
          <Dropdown value={{ "": "Any review state", pending: "Waiting for review", approved: "Approved", rejected: "Rejected", none: "Not needed" }[review]}
                    selectedOptions={[review]} onOptionSelect={(_, d) => { setReview(d.optionValue ?? ""); setOffset(0); }}>
            <Option value="">Any review state</Option><Option value="pending">Waiting for review</Option>
            <Option value="approved">Approved</Option><Option value="rejected">Rejected</Option><Option value="none">Not needed</Option>
          </Dropdown>
          <Dropdown value={source ? `Fix from: ${SOURCE_SHORT[source] ?? source}` : "Fix from: any"} selectedOptions={[source]}
                    onOptionSelect={(_, d) => { setSource(d.optionValue ?? ""); setOffset(0); }}>
            <Option value="">Fix from: any</Option>
            {Object.entries(SOURCE_SHORT).map(([k, label]) => (
              <Option key={k} value={k} text={label}>{label} ({list.data?.sources?.[k] ?? 0})</Option>
            ))}
          </Dropdown>
          <Input placeholder="Search key, summary, fix" value={q} onChange={(_, d) => { setQ(d.value); setOffset(0); }} />
          <span className="muted">{total} tickets</span>
        </div>
        <ErrorBar error={list.error} />
        {list.data?.items.length === 0 && <p className="muted">No tickets yet – import them in step 1.</p>}
        {list.data?.items.map((d) => (
          <ReviewCard key={d.id} d={d} open={open === d.id} onToggle={() => setOpen(open === d.id ? null : d.id)} />
        ))}
        <div className="row" style={{ marginTop: 8 }}>
          <Button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button>
          <span className="muted">{total ? `${offset + 1}–${Math.min(offset + PAGE, total)} of ${total}` : ""}</span>
          <Button disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
        </div>
      </div>
    </>
  );
}

function ReviewCard({ d, open, onToggle }: { d: ReviewDoc; open: boolean; onToggle: () => void }) {
  const qc = useQueryClient();
  const [rc, setRc] = useState(d.root_cause);
  const [fx, setFx] = useState(d.resolution);
  const [um, setUm] = useState(d.user_text?.message ?? "");
  const [us, setUs] = useState<string[]>(d.user_text?.steps ?? []);
  useEffect(() => { setRc(d.root_cause); setFx(d.resolution); }, [d.root_cause, d.resolution]);
  useEffect(() => { setUm(d.user_text?.message ?? ""); setUs(d.user_text?.steps ?? []); }, [d.user_text]);
  const act = useMutation({
    mutationFn: (action: string) => api.post(`/kb/documents/${d.id}/review`, action === "approve"
      ? { action, root_cause: rc, resolution: fx, user_message: um, user_steps: us } : { action }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["kb-review"] }),
  });
  const t = TIER[d.tier] ?? TIER.C;
  const used = new Set(d.evidence.map((e) => e.n));

  return (
    <div style={{ borderTop: "1px solid #eee", padding: "10px 0" }}>
      <div className="row" style={{ cursor: "pointer" }} onClick={onToggle}>
        <strong>{d.jira_key}</strong>
        <Badge color={t.color} appearance="filled">{t.label}</Badge>
        {d.fix_source && <Badge appearance="outline">{SOURCE[d.fix_source] ?? d.fix_source}</Badge>}
        {!d.root_cause && d.ai?.suggested_root_cause && <Badge appearance="tint" color="warning">AI cause suggested</Badge>}
        {d.group_size > 1 && <Badge appearance="tint" color="brand">seen {d.group_size}×</Badge>}
        {d.review_status === "approved" && <Badge color="success" appearance="outline">approved{d.reviewed_by ? ` by ${d.reviewed_by}` : ""}</Badge>}
        {d.review_status === "rejected" && <Badge color="danger" appearance="outline">rejected</Badge>}
        {!d.included && d.review_status !== "rejected" && <Badge appearance="outline">not in index: {d.exclude_reason}</Badge>}
        <span style={{ flex: 1 }}><Masked text={d.summary} /></span>
        <span className="muted">{open ? "▲" : "▼"}</span>
      </div>
      {!open && (d.resolution || d.root_cause) && (
        <div className="muted" style={{ marginTop: 4 }}>Fix: <Masked text={(d.resolution || d.root_cause).slice(0, 220)} /></div>
      )}
      {open && (
        <div style={{ marginTop: 8 }}>
          <p className="muted" style={{ marginTop: 0 }}>{t.help}{typeof d.ai?.confidence === "number" ? ` · AI confidence ${Math.round(d.ai.confidence * 100)}%` : ""}</p>
          <div className="grid2">
            <div>
              <h4 style={{ margin: "4px 0" }}>Symptom</h4>
              <div className="mono"><Masked text={d.symptom} /></div>
            </div>
            <div>
              <Field label="Root cause"><Textarea value={rc} onChange={(_, v) => setRc(v.value)} resize="vertical" /></Field>
              {!rc.trim() && d.ai?.suggested_root_cause && (
                <div className="ai-cause small">
                  <Badge color="warning" size="small">AI suggestion{d.ai.cause_confidence ? ` · ${Math.round(d.ai.cause_confidence * 100)}%` : ""}</Badge>{" "}
                  <Masked text={d.ai.suggested_root_cause} />{" "}
                  <Button size="small" appearance="subtle" onClick={() => setRc(d.ai!.suggested_root_cause!)}>Use it</Button>
                </div>)}
              <Field label="Fix (what was done) – for L2" style={{ marginTop: 8 }}>
                <Textarea value={fx} onChange={(_, v) => setFx(v.value)} resize="vertical" rows={4} />
              </Field>
              <details className="ut-details" open={!!(um || us.length)}>
                <summary>What to tell the user (optional) – Business Ops wording</summary>
                <p className="muted small">Left empty, users get the plain text of the error type plus “This problem has been solved before”.
                  The fix above is never shown to users.</p>
                <UserTextEditor message={um} steps={us} onChange={(m, st) => { setUm(m); setUs(st); }}
                  sourceText={[rc && `Cause: ${rc}`, fx && `Fix: ${fx}`].filter(Boolean).join("\n")} refKey={d.jira_key} />
              </details>
              <div className="row" style={{ marginTop: 8 }}>
                <Button appearance="primary" disabled={act.isPending || !(rc.trim() || fx.trim())} onClick={() => act.mutate("approve")}>
                  {d.review_status === "approved" ? "Save" : "Approve"}
                </Button>
                <Button disabled={act.isPending || d.review_status === "rejected"} onClick={() => act.mutate("reject")}>Reject (not useful)</Button>
                {d.review_status && d.review_status !== "pending" &&
                  <Button appearance="subtle" disabled={act.isPending} onClick={() => act.mutate("reset")}>Undo review</Button>}
              </div>
              <p className="muted">Anything personal you type is masked before it is saved.</p>
              <ErrorBar error={act.error} />
            </div>
          </div>
          {d.sections && <DescriptionSections s={d.sections} usedFix={d.fix_source === "description"}
                                              flags={d.evidence.find((e) => e.section)?.labels ?? []} />}
          <h4 style={{ margin: "12px 0 4px" }}>Comments ({d.comments.length}) – the ones used as evidence are highlighted</h4>
          {d.comments.length === 0 && <p className="muted">No comments on this ticket.</p>}
          {d.comments.map((cm) => (
            <div key={cm.n} className="mono" style={{ padding: "6px 8px", marginBottom: 4, borderLeft: `3px solid ${used.has(cm.n) ? "#107c10" : "#e0e0e0"}`,
                                                    background: used.has(cm.n) ? "#f1faf1" : undefined }}>
              <span className="muted">#{cm.n} · {cm.role} · {cm.at.slice(0, 10)} · score {cm.score}{cm.labels.length ? ` · ${cm.labels.join(", ")}` : ""}</span>
              {"\n"}<Masked text={cm.text} />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function AiExtract({ onDone }: { onDone: () => void }) {
  const est = useQuery({ queryKey: ["kb-ai-est"], queryFn: () => api.post<Estimate>("/kb/ai-extract/estimate", {}) });
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);
  const run = useMutation({ mutationFn: () => api.post<{ job_id: number }>("/kb/ai-extract", {}), onSuccess: (r) => setJobId(r.job_id) });
  useEffect(() => {
    if (job.data && ["succeeded", "failed"].includes(job.data.status)) { onDone(); est.refetch(); }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const e = est.data;
  const r = job.data?.result as Record<string, any> | undefined;
  return (
    <div className="card">
      <div className="card-head"><h2>Optional: let the AI read the comments</h2></div>
      <p className="muted">
        For tickets where the rules found no clear fix, the AI reads the masked comments and writes down the cause and fix,
        citing the comments it used. Results are Tier B (L2 only) until approved, and a ticket is never sent twice.
      </p>
      {e && (
        <div className="row">
          <span>{e.tickets} tickets to read{e.tickets >= e.max_per_click ? ` (max ${e.max_per_click} per click)` : ""} ·
            ~{e.est_tokens_in.toLocaleString()} tokens in · at most <strong>${e.est_cost_usd_max < 0.01 ? e.est_cost_usd_max.toFixed(4) : e.est_cost_usd_max.toFixed(2)}</strong> · {e.model}</span>
          <span className="muted">used today {e.used_today.toLocaleString()} / {e.daily_cap.toLocaleString()} tokens</span>
          <Button appearance="primary" disabled={!e.enabled || !e.tickets || run.isPending || job.data?.status === "running"}
                  onClick={() => run.mutate()}>Read {e.tickets} tickets with AI</Button>
        </div>
      )}
      {e && !e.enabled && <MessageBar intent="info"><MessageBarBody>The AI model is switched off (GENIE_LLM_PROVIDER=none).</MessageBarBody></MessageBar>}
      <ErrorBar error={est.error || run.error} />
      <JobStatus job={job.data} />
      {r && job.data?.status === "succeeded" && (
        <p className="muted">Read {r.tickets} · fix found {r.fix_found} · no fix {r.no_fix} · answers rejected {r.rejected_answer} ·
          blocked by masking check {r.blocked} · {r.tokens} tokens · ${Number(r.cost_usd).toFixed(4)}{r.stopped ? ` · stopped: ${r.stopped}` : ""}</p>
      )}
    </div>
  );
}

function DescriptionSections({ s, usedFix, flags }: {
  s: NonNullable<ReviewDoc["sections"]>; usedFix: boolean; flags: string[] }) {
  const part = (title: string, text: string, used: boolean) => (
    <div className="mono" style={{ padding: "6px 8px", marginBottom: 4, borderLeft: `3px solid ${used ? "#107c10" : "#e0e0e0"}`,
                                   background: used ? "#f1faf1" : undefined }}>
      <span className="muted">{title}{used ? " · used as the fix" : ""}</span>
      {"\n"}{text ? <Masked text={text} /> : <span className="muted">(empty)</span>}
    </div>
  );
  return (
    <>
      <h4 style={{ margin: "12px 0 4px" }}>Description, split by its headings</h4>
      <p className="muted" style={{ margin: "0 0 6px" }}>
        Headings found: {s.found.join(" · ") || "none"}.
        {flags.includes("contradicted") && " A later comment says this fix did not work, so it needs review."}
        {flags.includes("not resolved") && " The ticket is not resolved yet, so this fix needs review."}
      </p>
      {part("Problem statement", s.problem, false)}
      {s.cause && part("Root cause", s.cause, false)}
      {part("Resolution description", s.resolution, usedFix)}
    </>
  );
}
