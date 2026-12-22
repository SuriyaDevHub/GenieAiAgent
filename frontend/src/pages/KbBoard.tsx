// Knowledge → Review: problem families per bot, in lanes. Approve a whole family, draft missing fixes with the AI
// (cost shown first, with a cost limit), and open any article to edit it.
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Input, Tab, TabList } from "@fluentui/react-components";
import { api } from "../api/client";
import { useCan } from "../api/auth";
import { useJob } from "../api/useJob";
import { Empty, ErrorBar, Hint, JobStatus, Masked } from "./common";
import { ArticleView, STATUS } from "./Knowledge";

type Lane = "ready" | "decision" | "fix" | "oneoff" | "done";
type Lanes = Record<Lane, number>;
interface Check { key: string; label: string; ok: boolean; must: boolean }
interface Quality { checks: Check[]; score: number; can_approve: boolean }
interface Item {
  id: number; key: string; title: string; bot: string; status: keyof typeof STATUS; rca_status: string; tickets: number;
  fixes: number; workarounds: number; needs_check: boolean; conflicts: number; lane: Lane; family_id: number | null;
  quality: Quality; ai_draft: boolean;
}
interface Fam { id: number | null; name: string; named_by: string; keywords: string[]; articles: number; tickets: number; lanes: Lanes }
interface Board { family_size: string; bot: string; bots: { bot: string; lanes: Lanes; open: number }[]; families: Fam[]; items: Item[]; total: number }
interface Est { will_ask?: number; families?: number; tokens: number; cost_usd: number; ai_enabled: boolean }

const LANE: Record<Lane, { label: string; hint: string }> = {
  ready: { label: "Ready to approve", hint: "Grouped with confidence and a workaround or fix from Jira or L2. Approve them all at once." },
  decision: { label: "Needs a decision", hint: "The grouping or the cause needs a person: tickets that may not belong together, causes that disagree, or an article to revalidate." },
  fix: { label: "Needs a fix", hint: "No workaround or fix in Jira yet. Draft one with the AI (cost shown first) or write it." },
  oneoff: { label: "One-offs", hint: "A single ticket nothing else matched. Approve it when it has a fix, or reject it." },
  done: { label: "Done", hint: "Published, retired or rejected articles." },
};
const usd = (n: number) => `$${n.toFixed(n < 0.01 ? 4 : 2)}`;

export default function ReviewBoard() {
  const qc = useQueryClient();
  const canAct = useCan("admin");
  const [sp, setSp] = useSearchParams();
  const bot = sp.get("bot") ?? "";
  const fam = sp.get("family");
  const lane = (sp.get("lane") as Lane) || "ready";
  const sel = Number(sp.get("a")) || null;
  const set = (p: Record<string, string | null>) => {
    const n = new URLSearchParams(sp);
    Object.entries(p).forEach(([k, v]) => (v == null ? n.delete(k) : n.set(k, v)));
    setSp(n, { replace: true });
  };
  const famQ = fam ? `&family=${fam}` : "";
  const board = useQuery({ queryKey: ["kb-board", bot, fam, lane], queryFn: () => api.get<Board>(`/kb/board?bot=${encodeURIComponent(bot)}${famQ}&lane=${lane}`) });
  const b = board.data;
  const refresh = () => ["kb-board", "kb-article", "kb-articles", "kb-overview"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
  const famRow = b?.families.find((f) => String(f.id ?? 0) === (fam ?? "x"));
  const counts: Lanes = famRow?.lanes ?? (b?.bots.find((x) => x.bot === b.bot)?.lanes ?? { ready: 0, decision: 0, fix: 0, oneoff: 0, done: 0 });
  useEffect(() => { if (b && !sel && b.items.length && window.innerWidth > 1300) set({ a: String(b.items[0].id) }); }, [b?.items.length, lane, fam]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="kb-board">
      <div className="card board-head">
        <div className="chip-row">
          {(b?.bots ?? []).map((x) => (
            <button key={x.bot || "-"} className={`fchip${x.bot === b?.bot ? " on" : ""}`} onClick={() => set({ bot: x.bot, family: null, a: null })}>
              {x.bot || "Bot unknown"} <span className="pill">{x.open}</span></button>))}
        </div>
        {canAct && b && <FamilyTools bot={b.bot} size={b.family_size} onDone={refresh} />}
      </div>
      <ErrorBar error={board.error} />
      {b && !b.bots.length && <Empty title="No articles yet">Import Jira tickets under Sources; articles and families appear after the grouping run.</Empty>}
      {b && b.bots.length > 0 && (
        <div className="board-grid">
          <div className="card fam-list">
            <div className="card-head"><h2>Problem families</h2><Hint text="Articles of this bot about the same kind of problem. Inside a family, articles stay split by root cause." /></div>
            <ul className="fams">
              <li className={!fam ? "on" : ""} onClick={() => set({ family: null, a: null })}><b>All families</b>
                <LaneDots l={b.bots.find((x) => x.bot === b.bot)?.lanes} /></li>
              {b.families.map((f) => (
                <li key={f.id ?? 0} className={String(f.id ?? 0) === fam ? "on" : ""} onClick={() => set({ family: String(f.id ?? 0), a: null })}>
                  <div className="row"><b className="fam-name"><Masked text={f.name} /></b>{f.named_by !== "auto" && <span className="muted small">{f.named_by === "ai" ? "AI name" : "L2 name"}</span>}</div>
                  <div className="muted small">{f.articles} article(s) · {f.tickets} ticket(s){f.keywords.length ? ` · ${f.keywords.slice(0, 4).join(", ")}` : ""}</div>
                  <LaneDots l={f.lanes} />
                </li>))}
            </ul>
          </div>

          <div className="card lane-list">
            {famRow && famRow.id && canAct && <FamilyName f={famRow} onDone={refresh} />}
            <TabList size="small" selectedValue={lane} onTabSelect={(_, d) => set({ lane: String(d.value), a: null })}>
              {(Object.keys(LANE) as Lane[]).map((k) => <Tab key={k} value={k}>{LANE[k].label} ({counts[k] ?? 0})</Tab>)}
            </TabList>
            <p className="muted small">{LANE[lane].hint}</p>
            {canAct && lane === "ready" && famRow?.id && counts.ready > 0 && <ApproveFamily fid={famRow.id} name={famRow.name} n={b.items.filter((x) => x.quality.can_approve).length} onDone={refresh} />}
            {canAct && lane === "ready" && !famRow?.id && counts.ready > 0 && <p className="muted small">Pick a family on the left to approve all its ready articles at once.</p>}
            {canAct && lane === "fix" && b.items.some((x) => !x.ai_draft) && <DraftLane family={famRow?.id ?? null} bot={b.bot} onDone={refresh} />}
            {!b.items.length && <Empty title="Nothing here">{lane === "ready" ? "No article is ready to approve in this view." : "This lane is empty."}</Empty>}
            <ul className="kb-items">
              {b.items.map((a) => (
                <li key={a.id} className={a.id === sel ? "on" : ""} onClick={() => set({ a: String(a.id) })}>
                  <div className="row"><span className="mono small">{a.key}</span>
                    <Badge size="small" appearance="tint" color={STATUS[a.status].color}>{STATUS[a.status].label}</Badge>
                    {a.ai_draft && <Badge size="small" appearance="outline" color="brand">AI draft ready</Badge>}
                    {a.needs_check && <Badge size="small" appearance="outline" color="warning">check grouping</Badge>}
                    {a.conflicts > 0 && <Badge size="small" appearance="outline" color="danger">conflict</Badge>}</div>
                  <div className="t1"><Masked text={a.title || "(no title)"} /></div>
                  <div className="muted small">{a.tickets} ticket(s) · {a.workarounds} workaround · {a.fixes} fix</div>
                  <QualityBar q={a.quality} />
                </li>))}
            </ul>
          </div>

          <div className="board-article">
            {sel ? <ArticleView id={sel} onGone={() => set({ a: null })} onOpen={(id) => set({ a: String(id) })} />
              : <div className="card"><p className="muted">Pick an article to see its tickets, quality checklist, workaround and fix.</p></div>}
          </div>
        </div>
      )}
    </div>
  );
}

function LaneDots({ l }: { l?: Lanes }) {
  if (!l) return null;
  return (
    <div className="lane-dots">
      {l.ready > 0 && <span className="ld ready" title="Ready to approve">{l.ready} ready</span>}
      {l.decision > 0 && <span className="ld decision" title="Needs a decision">{l.decision} decide</span>}
      {l.fix > 0 && <span className="ld fix" title="Needs a fix">{l.fix} no fix</span>}
      {l.oneoff > 0 && <span className="ld oneoff" title="One-offs">{l.oneoff} one-off</span>}
    </div>
  );
}

function QualityBar({ q }: { q: Quality }) {
  const miss = q.checks.filter((c) => !c.ok);
  return (
    <div className="qbar" title={miss.length ? `Missing: ${miss.map((c) => c.label).join(" · ")}` : "All checks met"}>
      <span className="qfill" style={{ width: `${Math.round(q.score * 100)}%` }} data-ok={q.can_approve ? "1" : "0"} />
      <span className="qtxt small">{Math.round(q.score * 100)}% complete{q.can_approve ? "" : " · cannot approve yet"}</span>
    </div>
  );
}

function FamilyName({ f, onDone }: { f: Fam; onDone: () => void }) {
  const [edit, setEdit] = useState(false);
  const [name, setName] = useState(f.name);
  useEffect(() => setName(f.name), [f.name]);
  const save = useMutation({ mutationFn: () => api.put(`/kb/families/${f.id}`, { name }), onSuccess: () => { setEdit(false); onDone(); } });
  if (!edit) return <div className="row"><h2 className="fam-title"><Masked text={f.name} /></h2><Button size="small" appearance="subtle" onClick={() => setEdit(true)}>Rename</Button></div>;
  return (
    <div className="row">
      <Input value={name} onChange={(_, d) => setName(d.value)} style={{ flex: 1 }} aria-label="Family name" />
      <Button size="small" appearance="primary" disabled={!name.trim() || save.isPending} onClick={() => save.mutate()}>Save</Button>
      <Button size="small" onClick={() => setEdit(false)}>Cancel</Button>
      <ErrorBar error={save.error} />
    </div>
  );
}

function ApproveFamily({ fid, name, n, onDone }: { fid: number; name: string; n: number; onDone: () => void }) {
  const [done, setDone] = useState<{ batch: string; approved: number } | null>(null);
  const approve = useMutation({ mutationFn: () => api.post<{ batch: string; approved: number }>(`/kb/families/${fid}/approve`), onSuccess: (r) => { setDone(r); onDone(); } });
  const undo = useMutation({ mutationFn: () => api.post(`/kb/approve-batches/${done!.batch}/undo`), onSuccess: () => { setDone(null); onDone(); } });
  return (
    <div className="approve-box">
      {done ? <>
        <span>Approved {done.approved} article(s) of “{name}”. They answer users from now on.</span>
        <Button size="small" disabled={undo.isPending} onClick={() => undo.mutate()}>Undo</Button>
      </> : <>
        <Button appearance="primary" disabled={!n || approve.isPending} onClick={() => approve.mutate()}>Approve all {n} in this family</Button>
        <span className="muted small">Only articles that meet the must-haves (problem, a workaround or fix). You can undo it.</span>
      </>}
      <ErrorBar error={approve.error ?? undo.error} />
    </div>
  );
}

function DraftLane({ family, bot, onDone }: { family: number | null; bot: string; onDone: () => void }) {
  const body = { family, bot, lane: "fix" };
  const est = useQuery({ queryKey: ["kb-draft-est", family, bot], queryFn: () => api.post<Est>("/kb/families/draft/estimate", body) });
  const [cap, setCap] = useState("");
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);
  useEffect(() => { if (est.data) setCap((Math.max(est.data.cost_usd * 1.2, 0.01)).toFixed(2)); }, [est.data?.cost_usd]);
  useEffect(() => { if (job.data && ["succeeded", "failed"].includes(job.data.status)) { onDone(); est.refetch(); } }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const run = useMutation({ mutationFn: () => api.post<{ job_id: number }>("/kb/families/draft", { ...body, max_cost: Number(cap) || 0 }), onSuccess: (r) => setJobId(r.job_id) });
  const e = est.data;
  const running = !!job.data && !["succeeded", "failed"].includes(job.data.status);
  if (!e || !e.will_ask) return null;
  return (
    <div className="approve-box">
      <Button appearance="primary" disabled={!e.ai_enabled || running || run.isPending || !(Number(cap) > 0)} onClick={() => run.mutate()}>
        {e.ai_enabled ? `Draft ${e.will_ask} with AI · ~${e.tokens.toLocaleString()} tokens · ${usd(e.cost_usd)}` : "AI model switched off"}</Button>
      <label className="small">Stop at $<Input size="small" value={cap} onChange={(_, d) => setCap(d.value)} style={{ width: 70 }} aria-label="Cost limit in dollars" /></label>
      <span className="muted small">The AI reads each article's tickets – the Resolution description and the comments – and drafts a workaround and a fix with the tickets it used. Drafts are for L2: “Use as draft” on the article, then publish.</span>
      <JobStatus job={job.data} />
      {job.data?.status === "succeeded" && job.data.result && (() => {
        const r = job.data.result as { done?: number; failed?: unknown[]; cost_usd?: number; stopped?: string };
        return <span className="small">Drafted {r.done ?? 0} · failed {r.failed?.length ?? 0} · cost {usd(r.cost_usd ?? 0)}{r.stopped ? ` · ${r.stopped}` : ""}</span>;
      })()}
      <ErrorBar error={est.error ?? run.error} />
    </div>
  );
}

function FamilyTools({ bot, size, onDone }: { bot: string; size: string; onDone: () => void }) {
  const [ask, setAsk] = useState(false);
  const est = useQuery({ queryKey: ["kb-name-est", bot], queryFn: () => api.post<Est>("/kb/families/name/estimate", { bot }), enabled: ask });
  const name = useMutation({ mutationFn: () => api.post<{ named: number; cost_usd: number }>("/kb/families/name", { bot }), onSuccess: () => { setAsk(false); onDone(); } });
  const rebuild = useMutation({ mutationFn: (sz?: string) => api.post("/kb/families/rebuild", sz ? { size: sz } : {}), onSuccess: onDone });
  return (
    <div className="row wrap">
      {!ask ? <Button size="small" onClick={() => setAsk(true)}>Name families with AI…</Button> : est.data && (
        <>
          <Button size="small" appearance="primary" disabled={!est.data.ai_enabled || !est.data.families || name.isPending} onClick={() => name.mutate()}>
            {est.data.families ? `Name ${est.data.families} famil${est.data.families === 1 ? "y" : "ies"} · ~${est.data.tokens.toLocaleString()} tokens · ${usd(est.data.cost_usd)}` : "Nothing to name"}</Button>
          <Button size="small" appearance="subtle" onClick={() => setAsk(false)}>Cancel</Button>
        </>)}
      <label className="small row" title="How alike articles must be to share a family. Broad = fewer, bigger families.">Families
        <select className="mini-select" value={size} disabled={rebuild.isPending} onChange={(e) => rebuild.mutate(e.target.value)}>
          <option value="tight">Tight</option><option value="normal">Normal</option><option value="broad">Broad</option>
        </select></label>
      <Button size="small" appearance="subtle" disabled={rebuild.isPending} onClick={() => rebuild.mutate(undefined)}>Regroup families</Button>
      {name.data && <span className="muted small">Named {name.data.named} · {usd(name.data.cost_usd)}</span>}
      <ErrorBar error={est.error ?? name.error ?? rebuild.error} />
    </div>
  );
}
