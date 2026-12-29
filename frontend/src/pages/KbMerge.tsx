// Merging related knowledge articles: possible duplicates (banner + list), compare & merge with a preview,
// merge several at once, undo, "not the same", and an optional AI check (cost shown first, advice only).
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle,
  Radio, RadioGroup } from "@fluentui/react-components";
import { api } from "../api/client";
import { useCan } from "../api/auth";
import { fmt } from "../time";
import { ErrorBar, Masked } from "./common";

interface Mini { id: number; key: string; title: string; bot: string; status: string; tickets: number; rca_status: string;
  root_cause?: string; fixes: number; workarounds: number }
interface Pair { a: Mini; b: Mini; score: number; why: string[]; cause_conflict: boolean }
interface Dupes { min: number; total: number; per_bot: Record<string, number>; pairs: Pair[] }
interface Opt { id: number; key: string; text: string; status?: string }
interface Preview { target: Mini; sources: Mini[]; titles: Opt[]; problems: Opt[]; causes: Opt[]; cause_conflict: boolean;
  solutions: { kind: string; text: string; source: string }[]; duplicates_dropped: number; tickets: number;
  status_after: string; note: string }
interface Verdict { verdict: "same" | "different" | "not_sure"; reason: string; confidence: number; cost_usd: number }

const refreshKeys = ["kb-dupes", "kb-queue", "kb-article", "kb-articles", "kb-overview", "kb-merges"];
const usd = (n: number) => `$${n.toFixed(n < 0.01 ? 4 : 2)}`;
const STATUS: Record<string, string> = { draft: "Draft", review: "To review", published: "Published", revalidate: "Revalidate",
  reference: "Kept for reference", retired: "Retired", rejected: "Archived" };

// ── banner above the Review buckets ───────────────────────────────────────────────────
export function DuplicatesBanner({ bot, onOpen }: { bot: string; onOpen: (id: number) => void }) {
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: ["kb-dupes", bot], queryFn: () => api.get<Dupes>(`/kb/duplicates?bot=${encodeURIComponent(bot)}&limit=50`) });
  const d = q.data;
  if (!d || (!d.total && !open)) return <ErrorBar error={q.error} />;
  return (
    <div className="card dupes">
      <div className="row wrap">
        <strong>{d.total} possible duplicate{d.total === 1 ? "" : "s"}</strong>
        <span className="muted small">pairs of articles of the same bot that look like the same problem (similar ≥ {d.min.toFixed(2)})</span>
        <Button size="small" appearance={open ? "secondary" : "primary"} onClick={() => setOpen(!open)}>{open ? "Hide" : "Review them"}</Button>
      </div>
      {open && <ul className="dupe-list">{d.pairs.map((p) => <PairRow key={`${p.a.id}-${p.b.id}`} p={p} onOpen={onOpen} />)}</ul>}
      {open && !d.pairs.length && <p className="muted small">Nothing left – every pair was merged or marked “not the same”.</p>}
    </div>
  );
}

function Side({ m, onOpen }: { m: Mini; onOpen: (id: number) => void }) {
  return (
    <div className="dupe-side">
      <div className="row"><a href="#" className="mono small" onClick={(e) => { e.preventDefault(); onOpen(m.id); }}>{m.key}</a>
        <Badge size="small" appearance="tint">{STATUS[m.status] ?? m.status}</Badge></div>
      <div className="t1"><Masked text={m.title || "(no title)"} /></div>
      <div className="muted small">{m.tickets} ticket{m.tickets === 1 ? "" : "s"} · {m.fixes} fix · {m.workarounds} workaround</div>
      {m.root_cause && <div className="small clamp2"><b>Cause:</b> <Masked text={m.root_cause} /></div>}
    </div>
  );
}

function PairRow({ p, onOpen }: { p: Pair; onOpen: (id: number) => void }) {
  const qc = useQueryClient();
  const canAct = useCan("admin");
  const [merge, setMerge] = useState(false);
  const [ask, setAsk] = useState(false);
  const pair = { a: p.a.id, b: p.b.id };
  const notSame = useMutation({ mutationFn: () => api.post("/kb/duplicates/not-same", pair),
    onSuccess: () => refreshKeys.forEach((k) => qc.invalidateQueries({ queryKey: [k] })) });
  const est = useQuery({ queryKey: ["kb-ai-same-est", p.a.id, p.b.id], queryFn: () => api.post<{ tokens: number; cost_usd: number; ai_enabled: boolean }>("/kb/duplicates/ai-same/estimate", pair), enabled: ask });
  const ai = useMutation({ mutationFn: () => api.post<Verdict>("/kb/duplicates/ai-same", pair) });
  // keep the published one, then the one with more tickets
  const [t, sId] = p.b.status === "published" && p.a.status !== "published" || (p.a.status === p.b.status && p.b.tickets > p.a.tickets)
    ? [p.b.id, p.a.id] : [p.a.id, p.b.id];
  return (
    <li>
      <div className="dupe-pair"><Side m={p.a} onOpen={onOpen} /><Side m={p.b} onOpen={onOpen} /></div>
      <div className="row wrap">
        {p.why.map((w) => <Badge key={w} size="small" appearance="outline" color="informative">{w}</Badge>)}
        {p.cause_conflict && <Badge size="small" appearance="tint" color="danger">confirmed causes differ</Badge>}
      </div>
      {canAct && <div className="row wrap">
        <Button size="small" appearance="primary" onClick={() => setMerge(true)}>Compare &amp; merge</Button>
        <Button size="small" disabled={notSame.isPending} onClick={() => notSame.mutate()}>Not the same</Button>
        {!ask ? <Button size="small" appearance="subtle" onClick={() => setAsk(true)}>Ask AI: same problem?</Button>
          : est.data && !ai.data && <Button size="small" appearance="subtle" disabled={!est.data.ai_enabled || ai.isPending} onClick={() => ai.mutate()}>
            {est.data.ai_enabled ? `Ask AI · ~${est.data.tokens} tokens · ${usd(est.data.cost_usd)}` : "AI model switched off"}</Button>}
        {ai.data && <span className="small"><Badge size="small" appearance="filled" color={ai.data.verdict === "same" ? "success" : ai.data.verdict === "different" ? "danger" : "warning"}>
          AI: {ai.data.verdict === "not_sure" ? "not sure" : ai.data.verdict}</Badge> <Masked text={ai.data.reason} /> <span className="muted">(advice only · {usd(ai.data.cost_usd)})</span></span>}
      </div>}
      <ErrorBar error={notSame.error ?? est.error ?? ai.error} />
      {merge && <MergeDialog target={t} sources={[sId]} onClose={() => setMerge(false)} onDone={() => setMerge(false)} />}
    </li>
  );
}

// ── compare & merge dialog ────────────────────────────────────────────────────────────
export function MergeDialog({ target, sources, onClose, onDone }: { target: number; sources: number[]; onClose: () => void; onDone: (id: number) => void }) {
  const qc = useQueryClient();
  const [keep, setKeep] = useState(target);
  const all = [target, ...sources];
  const others = all.filter((x) => x !== keep);
  const pv = useQuery({ queryKey: ["kb-merge-pv", keep, others.join(",")], queryFn: () => api.post<Preview>("/kb/merge/preview", { target: keep, sources: others }) });
  const p = pv.data;
  const [title, setTitle] = useState<number | null>(null);
  const [problem, setProblem] = useState<number | null>(null);
  const [cause, setCause] = useState<number | null>(null);
  useEffect(() => { setTitle(keep); setProblem(keep); setCause(null); }, [keep]);
  const [done, setDone] = useState<{ merge_id: number; id: number } | null>(null);
  const merge = useMutation({ mutationFn: () => api.post<{ merge_id: number; id: number }>("/kb/merge", { target: keep, sources: others, title_from: title, problem_from: problem, cause_from: cause }),
    onSuccess: (r) => { setDone(r); refreshKeys.forEach((k) => qc.invalidateQueries({ queryKey: [k] })); } });
  const undo = useMutation({ mutationFn: () => api.post(`/kb/merges/${done!.merge_id}/undo`),
    onSuccess: () => { setDone(null); refreshKeys.forEach((k) => qc.invalidateQueries({ queryKey: [k] })); onClose(); } });
  const pick = (opts: Opt[], v: number | null, set: (n: number) => void, label: string) => opts.length > 1 && (
    <div className="merge-pick"><div className="lbl">{label}</div>
      <RadioGroup value={String(v ?? "")} onChange={(_, d) => set(Number(d.value))}>
        {opts.map((o) => <Radio key={o.id} value={String(o.id)} label={<span><span className="mono small">{o.key}</span>{o.status ? ` (${o.status})` : ""}: <Masked text={o.text.slice(0, 220)} /></span>} />)}
      </RadioGroup></div>);
  return (
    <Dialog open onOpenChange={(_, d) => { if (!d.open) onClose(); }}>
      <DialogSurface className="merge-dialog">
        <DialogBody>
          <DialogTitle>{done ? "Merged" : `Merge ${all.length} articles into one`}</DialogTitle>
          <DialogContent>
            {done ? <p>Merged into <b>KB-{done.id}</b>. The others are retired and point to it. You can undo this until KB-{done.id} is edited again.</p> : <>
              {!p && <p className="muted">Loading the preview…</p>}
              {p && <>
                <div className="merge-pick"><div className="lbl">Keep</div>
                  <RadioGroup value={String(keep)} onChange={(_, d) => setKeep(Number(d.value))}>
                    {[p.target, ...p.sources].sort((a, b) => a.id - b.id).map((m) => <Radio key={m.id} value={String(m.id)}
                      label={<span><span className="mono small">{m.key}</span> · {STATUS[m.status] ?? m.status} · {m.tickets} ticket(s) · <Masked text={m.title.slice(0, 80)} /></span>} />)}
                  </RadioGroup></div>
                {pick(p.titles, title, setTitle, "Title")}
                {pick(p.problems, problem, setProblem, "Problem")}
                {p.causes.length > 1 && <>
                  {p.cause_conflict && <p className="warn-line">The confirmed causes say different things. Choose the cause to keep – the others are kept as “other causes” for L2.</p>}
                  {pick(p.causes, cause, setCause, "Root cause")}
                </>}
                <div className="lbl">Fixes and workarounds after the merge ({p.solutions.length}{p.duplicates_dropped ? `, ${p.duplicates_dropped} duplicate(s) dropped` : ""})</div>
                <ul className="small">{p.solutions.map((x, i) => <li key={i}><b>{x.kind === "workaround" ? "Workaround" : "Fix"}:</b> <Masked text={x.text.slice(0, 240)} /> <span className="muted">– {x.source}</span></li>)}</ul>
                <p className="small"><b>{p.tickets}</b> Jira ticket(s) in one article · status after: <b>{STATUS[p.status_after] ?? p.status_after}</b>. {p.note}</p>
              </>}
            </>}
            <ErrorBar error={pv.error ?? merge.error ?? undo.error} />
          </DialogContent>
          <DialogActions>
            {done ? <>
              <Button disabled={undo.isPending} onClick={() => undo.mutate()}>Undo merge</Button>
              <Button appearance="primary" onClick={() => onDone(done.id)}>Open KB-{done.id}</Button>
            </> : <>
              <Button onClick={onClose}>Cancel</Button>
              <Button appearance="primary" disabled={!p || merge.isPending || (p.cause_conflict && cause == null)} onClick={() => merge.mutate()}>Merge</Button>
            </>}
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

// ── on the article: related (tick to merge several) and merge history with undo ─────────
export function RelatedMerge({ id, related, onOpen }: { id: number; related: { id: number; key: string; score: number; title: string; status: string }[]; onOpen: (id: number) => void }) {
  const canAct = useCan("admin");
  const qc = useQueryClient();
  const [ticked, setTicked] = useState<number[]>([]);
  const [into, setInto] = useState("");
  const [dialog, setDialog] = useState<number[] | null>(null);
  const hist = useQuery({ queryKey: ["kb-merges", id], queryFn: () => api.get<{ id: number; sources: string[]; by: string; at: string | null; undone: boolean; can_undo: boolean }[]>(`/kb/articles/${id}/merges`) });
  const undo = useMutation({ mutationFn: (mid: number) => api.post(`/kb/merges/${mid}/undo`), onSuccess: () => refreshKeys.forEach((k) => qc.invalidateQueries({ queryKey: [k] })) });
  useEffect(() => { setTicked([]); setInto(""); }, [id]);
  const live = related.filter((r) => !["retired", "rejected"].includes(r.status));
  return (
    <>
      {(live.length > 0 || canAct) && <div className="card">
        <div className="card-head"><h2>Related articles</h2></div>
        {live.length > 0 ? <ul className="small related-list">{live.map((r) => (
          <li key={r.id}>
            {canAct && <Checkbox aria-label={`Select ${r.key}`} checked={ticked.includes(r.id)} onChange={(_, d) => setTicked(d.checked ? [...ticked, r.id] : ticked.filter((x) => x !== r.id))} />}
            <a href="#" onClick={(e) => { e.preventDefault(); onOpen(r.id); }}>{r.key}</a> · {r.score.toFixed(2)} · {STATUS[r.status] ?? r.status} · <Masked text={r.title.slice(0, 80)} />
          </li>))}</ul> : <p className="muted small">No related articles of this bot.</p>}
        {canAct && <div className="row wrap">
          <Button size="small" appearance="primary" disabled={!ticked.length} onClick={() => setDialog(ticked)}>
            {ticked.length ? `Compare & merge ${ticked.length + 1}` : "Tick related articles to merge"}</Button>
          <span className="muted small">or another article:</span>
          <input className="mini-input" placeholder="KB-12" value={into} onChange={(e) => setInto(e.target.value)} aria-label="Article to merge with" />
          <Button size="small" disabled={!/\d/.test(into)} onClick={() => setDialog([Number(into.replace(/\D/g, ""))])}>Compare &amp; merge</Button>
        </div>}
      </div>}
      {(hist.data ?? []).length > 0 && <div className="card">
        <div className="card-head"><h2>Merges</h2></div>
        <ul className="small">{hist.data!.map((m) => (
          <li key={m.id}>{m.sources.join(", ")} merged in by {m.by} · {fmt(m.at)}{m.undone ? " · undone" : ""}
            {canAct && m.can_undo && <Button size="small" appearance="subtle" disabled={undo.isPending} onClick={() => undo.mutate(m.id)}>Undo merge</Button>}</li>))}</ul>
        <ErrorBar error={undo.error} />
      </div>}
      {dialog && <MergeDialog target={id} sources={dialog} onClose={() => setDialog(null)} onDone={(x) => { setDialog(null); onOpen(x); }} />}
    </>
  );
}
