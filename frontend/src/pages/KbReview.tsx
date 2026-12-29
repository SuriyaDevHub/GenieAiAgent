// Knowledge → Review: one queue in three buckets per bot. Ready → read and publish (several at once, with undo).
// Needs a fix → draft with the AI on click (cost first, cost limit) or write it. One-offs → publish, keep for
// reference or archive. Open any card to edit it.
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Input, Tab, TabList } from "@fluentui/react-components";
import { api } from "../api/client";
import { useCan } from "../api/auth";
import { useJob } from "../api/useJob";
import { Empty, ErrorBar, JobStatus, Masked } from "./common";
import { ArticleView, KbFigures, STATUS } from "./Knowledge";
import { DuplicatesBanner } from "./KbMerge";

type Bucket = "ready" | "fix" | "oneoff";
type Counts = Record<Bucket, number>;
interface Check { key: string; label: string; ok: boolean; must: boolean }
interface Quality { checks: Check[]; score: number; can_approve: boolean }
interface Item {
  id: number; key: string; title: string; bot: string; status: keyof typeof STATUS; rca_status: string; tickets: number;
  fixes: number; workarounds: number; needs_check: boolean; conflicts: number; bucket: Bucket; quality: Quality;
  ai_draft: boolean; ai_cause?: boolean; saved?: boolean; root_cause: string; first_solution: string; revalidate_reason: string;
}
interface Queue { bots: { bot: string; buckets: Counts; open: number }[]; totals: Counts; items: Item[]; total: number }
interface Est { will_ask?: number; tokens: number; cost_usd: number; ai_enabled: boolean; daily_share_tokens?: number;
  used_today?: number; fits_today?: number; days_needed?: number; per_article_usd?: number }

const BUCKET: Record<Bucket, { label: string; hint: string }> = {
  ready: { label: "Ready to publish", hint: "A cause and a fix from Jira or L2, seen in 2+ tickets or confirmed. Read, edit if needed, then publish – tick several to publish them at once (you can undo)." },
  fix: { label: "Needs a fix", hint: "Several tickets, but the cause or the fix is missing. Draft one with the AI (cost shown first) or write it. AI drafts stay L2-only until a user's rerun proves them." },
  oneoff: { label: "One-offs", hint: "A single ticket that is not ready. Review it and Save (the AI can draft the cause and fix), then publish the saved ones together – or keep it for reference, or archive it." },
};
const usd = (n: number) => `$${n.toFixed(n < 0.01 ? 4 : 2)}`;

export default function KbReview() {
  const qc = useQueryClient();
  const canAct = useCan("admin");
  const [sp, setSp] = useSearchParams();
  const bot = sp.get("bot") ?? "";
  const bucket = (sp.get("bucket") as Bucket) || "ready";
  const sel = Number(sp.get("a")) || null;
  const [q, setQ] = useState("");
  const [ticked, setTicked] = useState<number[]>([]);
  const set = (p: Record<string, string | null>) => {
    const n = new URLSearchParams(sp);
    Object.entries(p).forEach(([k, v]) => (v == null || v === "" ? n.delete(k) : n.set(k, v)));
    setSp(n, { replace: true });
  };
  const queue = useQuery({ queryKey: ["kb-queue", bot, bucket, q],
    queryFn: () => api.get<Queue>(`/kb/queue?bot=${encodeURIComponent(bot)}&bucket=${bucket}&q=${encodeURIComponent(q)}`) });
  const d = queue.data;
  const refresh = () => ["kb-queue", "kb-article", "kb-articles", "kb-overview"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
  const counts: Counts = (bot ? d?.bots.find((x) => x.bot === bot)?.buckets : d?.totals) ?? { ready: 0, fix: 0, oneoff: 0 };
  useEffect(() => setTicked([]), [bot, bucket]);
  useEffect(() => { if (d && !sel && d.items.length && window.innerWidth > 1300) set({ a: String(d.items[0].id) }); }, [d?.items.length, bucket, bot]); // eslint-disable-line react-hooks/exhaustive-deps
  const canPick = (x: Item) => x.quality.can_approve && (x.bucket === "ready" || (x.bucket === "oneoff" && !!x.saved));
  const publishable = (d?.items ?? []).filter(canPick);

  return (
    <div className="kb-board">
      <KbFigures />
      <div className="card board-head">
        <div className="chip-row">
          <button className={`fchip${!bot ? " on" : ""}`} onClick={() => set({ bot: null, a: null })}>All bots <span className="pill">{Object.values(d?.totals ?? {}).reduce((a, b) => a + b, 0)}</span></button>
          {(d?.bots ?? []).map((x) => (
            <button key={x.bot || "-"} className={`fchip${x.bot === bot ? " on" : ""}`} onClick={() => set({ bot: x.bot, a: null })}>
              {x.bot || "Bot unknown"} <span className="pill">{x.open}</span></button>))}
        </div>
        <Input size="small" placeholder="Find: title, KB-12 or a Jira key" value={q} onChange={(_, v) => setQ(v.value)} style={{ minWidth: 220 }} />
      </div>
      <ErrorBar error={queue.error} />
      <DuplicatesBanner bot={bot} onOpen={(id) => set({ a: String(id) })} />
      {d && !d.bots.length && !q && <Empty title="Nothing to review">Import Jira tickets under Import &amp; settings. Articles appear after the grouping run; published ones are under Published.</Empty>}
      {d && (d.bots.length > 0 || q) && (
        <div className="board-grid two">
          <div className="card lane-list">
            <TabList size="small" selectedValue={bucket} onTabSelect={(_, v) => set({ bucket: String(v.value), a: null })}>
              {(Object.keys(BUCKET) as Bucket[]).map((k) => <Tab key={k} value={k}>{BUCKET[k].label} ({counts[k] ?? 0})</Tab>)}
            </TabList>
            <p className="muted small">{BUCKET[bucket].hint}</p>
            {canAct && bucket !== "fix" && publishable.length > 0 && (
              <PublishMany ids={ticked.length ? ticked : publishable.map((x) => x.id)} all={!ticked.length} oneoff={bucket === "oneoff"}
                           onDone={() => { setTicked([]); refresh(); }} />)}
            {canAct && bucket === "oneoff" && !publishable.length && d.items.length > 0 && (
              <p className="muted small">Open a one-off, check the cause and fix (Use as draft fills them from the AI), then Save. Saved one-offs can be published together here.</p>)}
            {canAct && bucket !== "ready" && d.items.some((x) => !x.ai_draft) && <DraftBucket bot={bot} bucket={bucket} onDone={refresh} />}
            {!d.items.length && <Empty title="Nothing here">{bucket === "ready" ? "Nothing is ready to publish in this view." : "This bucket is empty."}</Empty>}
            <ul className="kb-items">
              {d.items.map((a) => (
                <li key={a.id} className={a.id === sel ? "on" : ""} onClick={() => set({ a: String(a.id) })}>
                  <div className="row">
                    {canAct && canPick(a) && (
                      <Checkbox aria-label={`Select ${a.key}`} checked={ticked.includes(a.id)} onClick={(e) => e.stopPropagation()}
                                onChange={(_, v) => setTicked(v.checked ? [...ticked, a.id] : ticked.filter((x) => x !== a.id))} />)}
                    <span className="mono small">{a.key}</span>
                    {a.bucket === "oneoff" && a.saved && <Badge size="small" appearance="tint" color={a.quality.can_approve ? "success" : "warning"}
                      title={a.quality.can_approve ? "Reviewed and saved by L2 – can be published with the others" : "Saved, but it still needs a fix or workaround"}>
                      {a.quality.can_approve ? "Saved – ready" : "Saved – needs a fix"}</Badge>}
                    {a.status === "revalidate" && <Badge size="small" appearance="tint" color="important" title={a.revalidate_reason}>Revalidate</Badge>}
                    {a.ai_cause ? <Badge size="small" appearance="outline" color="brand">AI cause ready</Badge>
                      : a.ai_draft && <Badge size="small" appearance="outline" color="brand">AI draft ready</Badge>}
                    {a.needs_check && <Badge size="small" appearance="outline" color="warning">grouped by meaning</Badge>}
                    {a.conflicts > 0 && <Badge size="small" appearance="outline" color="danger">conflict</Badge>}
                    {!bot && a.bot && <span className="muted small">{a.bot}</span>}
                  </div>
                  <div className="t1"><Masked text={a.title || "(no title)"} /></div>
                  <div className="muted small">{a.tickets} ticket{a.tickets === 1 ? "" : "s"} · {a.workarounds} workaround · {a.fixes} fix</div>
                  {a.bucket === "ready" && a.root_cause && <div className="small clamp2"><b>Cause:</b> <Masked text={a.root_cause} /></div>}
                  {a.bucket === "ready" && a.first_solution && <div className="small clamp2"><b>Fix:</b> <Masked text={a.first_solution} /></div>}
                  <QualityBar q={a.quality} />
                </li>))}
            </ul>
          </div>
          <div className="board-article">
            {sel ? <ArticleView id={sel} onGone={() => set({ a: null })} onOpen={(id) => set({ a: String(id) })} />
              : <div className="card"><p className="muted">Pick a card to see its tickets, checklist, cause, workaround and fix.</p></div>}
          </div>
        </div>
      )}
    </div>
  );
}

function QualityBar({ q }: { q: Quality }) {
  const miss = q.checks.filter((c) => !c.ok);
  return (
    <div className="qbar" title={miss.length ? `Missing: ${miss.map((c) => c.label).join(" · ")}` : "All checks met"}>
      <span className="qfill" style={{ width: `${Math.round(q.score * 100)}%` }} data-ok={q.can_approve ? "1" : "0"} />
      <span className="qtxt small">{Math.round(q.score * 100)}% complete{q.can_approve ? "" : " · cannot publish yet"}</span>
    </div>
  );
}

function PublishMany({ ids, all, oneoff, onDone }: { ids: number[]; all: boolean; oneoff?: boolean; onDone: () => void }) {
  const [done, setDone] = useState<{ batch: string; published: number; skipped: number[] } | null>(null);
  const pub = useMutation({ mutationFn: () => api.post<{ batch: string; published: number; skipped: number[] }>("/kb/articles/publish-many", { ids }),
    onSuccess: (r) => { setDone(r); onDone(); } });
  const undo = useMutation({ mutationFn: () => api.post(`/kb/publish-batches/${done!.batch}/undo`), onSuccess: () => { setDone(null); onDone(); } });
  return (
    <div className="approve-box">
      {done ? <>
        <span>Published {done.published} article(s){done.skipped.length ? ` (${done.skipped.length} not ready, left in review)` : ""}. They answer users from now on.</span>
        <Button size="small" disabled={undo.isPending} onClick={() => undo.mutate()}>Undo</Button>
      </> : <>
        <Button appearance="primary" disabled={!ids.length || pub.isPending} onClick={() => pub.mutate()}>
          {all ? (oneoff ? `Publish all ${ids.length} saved one-offs` : `Publish all ${ids.length} ready`) : `Publish ${ids.length} selected`}</Button>
        <span className="muted small">{oneoff ? "Only one-offs you reviewed and saved, with a fix or workaround. " : ""}Tick cards to publish only some. You can undo it.</span>
      </>}
      <ErrorBar error={pub.error ?? undo.error} />
    </div>
  );
}

function DraftBucket({ bot, bucket, onDone }: { bot: string; bucket: Bucket; onDone: () => void }) {
  const body = { bot, bucket };
  const est = useQuery({ queryKey: ["kb-draft-est", bot, bucket], queryFn: () => api.post<Est>("/kb/drafts/estimate", body) });
  const [cap, setCap] = useState("");
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);
  useEffect(() => { if (est.data) setCap((Math.max(est.data.cost_usd * 1.2, 0.01)).toFixed(2)); }, [est.data?.cost_usd]);
  useEffect(() => { if (job.data && ["succeeded", "failed"].includes(job.data.status)) { onDone(); est.refetch(); } }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const run = useMutation({ mutationFn: () => api.post<{ job_id: number }>("/kb/drafts", { ...body, max_cost: Number(cap) || 0 }), onSuccess: (r) => setJobId(r.job_id) });
  const e = est.data;
  const running = !!job.data && !["succeeded", "failed"].includes(job.data.status);
  if (!e || !e.will_ask) return null;
  return (
    <div className="approve-box">
      <Button appearance="primary" disabled={!e.ai_enabled || running || run.isPending || !(Number(cap) > 0)} onClick={() => run.mutate()}>
        {e.ai_enabled ? `Suggest cause & fix with AI for ${e.will_ask} · ~${e.tokens.toLocaleString()} tokens · ${usd(e.cost_usd)}` : "AI model switched off"}</Button>
      {e.ai_enabled === false && <span className="small">Estimate for all {e.will_ask}: ~{e.tokens.toLocaleString()} tokens · {usd(e.cost_usd)}</span>}
      <label className="small">Stop at $<Input size="small" value={cap} onChange={(_, d) => setCap(d.value)} style={{ width: 70 }} aria-label="Cost limit in dollars" /></label>
      {e.days_needed != null && <span className="small">
        About {usd(e.per_article_usd ?? 0)} per article{bot ? "" : ", all bots"}. {e.fits_today ?? 0} of {e.will_ask} fit in today's AI share for L2 advice
        ({(e.used_today ?? 0).toLocaleString()} of {(e.daily_share_tokens ?? 0).toLocaleString()} tokens used){(e.days_needed ?? 0) > 1
          ? ` – the whole run takes about ${e.days_needed} days: it stops at the share and the next click continues.` : "."}</span>}
      <span className="muted small">The AI reads each article's tickets and suggests up to 3 likely root causes (with evidence and how to confirm) and a workaround and fix, labelled “AI suggestion – not from Jira”. Use it as a draft on the card, then publish.</span>
      <JobStatus job={job.data} />
      {job.data?.status === "succeeded" && job.data.result && (() => {
        const r = job.data.result as { done?: number; failed?: unknown[]; cost_usd?: number; stopped?: string };
        return <span className="small">Drafted {r.done ?? 0} · failed {r.failed?.length ?? 0} · cost {usd(r.cost_usd ?? 0)}{r.stopped ? ` · ${r.stopped}` : ""}</span>;
      })()}
      <ErrorBar error={est.error ?? run.error} />
    </div>
  );
}
