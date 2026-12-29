import { fmt } from "../time";
// Knowledge: one article per problem, built from Jira tickets. Review · Published (with Ask) · Import & settings.
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Dropdown, Field, Input, Option, Switch, Textarea } from "@fluentui/react-components";
import { api, type KbImport } from "../api/client";
import { useCan } from "../api/auth";
import { useJob } from "../api/useJob";
import { BotTaskPicker, Empty, ErrorBar, Hint, JiraLink, JobStatus, Kpi, Masked } from "./common";
import { UserTextEditor } from "./PlainText";
import { RelatedMerge } from "./KbMerge";
import KbImports from "./KbImports";
import KbIndex from "./KbIndex";

// ── types ─────────────────────────────────────────────────────────────────────────────
type Status = "draft" | "review" | "published" | "revalidate" | "reference" | "retired" | "rejected";
interface Sol { kind: "fix" | "workaround"; text: string; source: string; proven?: boolean; proven_incident?: number; proven_by?: string }
interface AiCause { cause: string; confidence: number; evidence: string[]; how_to_confirm: string; used?: boolean }
interface AiFix { possible_causes?: AiCause[]; enough_evidence_for_cause?: boolean; asked_for?: string[];
  cause_used_at?: string; causes_dismissed_at?: string; enough_evidence: boolean; fix: string; workaround: string; user_message: string; user_steps: string[];
  verification: string[]; confidence: number; based_on: string[]; model: string; at: string; by: string; tokens: number; cost_usd: number;
  user_check?: { ok: boolean } }
interface Row {
  id: number; key: string; title: string; bot: string; status: Status; rca_status: string; tickets: number;
  solutions: number; fixes: number; workarounds: number; confidence: number; needs_check: boolean; check_reason: string;
  revalidate_reason: string; auto_published: boolean; edited: boolean; conflicts: number; version: number;
  answers_users: boolean; published_by: string; published_at: string | null; updated_at: string | null;
  proven_runs: number; validated: boolean;
}
interface Ticket {
  jira_key: string; how: string; score: number; locked: boolean; doc_id: number | null; summary: string; status: string;
  resolved: string; task: string; tier: string | null; fix_source: string | null; problem: string; symptoms: string[];
  root_cause: string; rca_status: string; resolution: string; workaround: string[]; extracted_by: string;
  ai_extracted: boolean; reopened: number; evidence: { where: string; type: string; statement: string }[];
}
interface Detail extends Omit<Row, "conflicts"> {
  problem: string; symptoms: string[]; error_signatures: string[]; root_cause: string;
  other_causes: { jira_key: string; text: string; status: string }[]; investigation: string[];
  validation: string[]; prevention: string[]; user_text: { message: string; steps: string[] } | null;
  evidence: { jira_key: string; where: string; type: string; statement: string }[];
  conflicts: { kind: string; text: string; items: string[] }[];
  related: { id: number; key: string; score: number; title: string; status: Status }[];
  tickets_detail: Ticket[]; versions: { version: number; action: string; by: string; at: string | null }[]; why: string[];
  ai_fix: AiFix | null; users_see_solutions: boolean;
}
type DetailOut = Omit<Detail, "solutions"> & { solutions: Sol[];
  quality?: { checks: { key: string; label: string; ok: boolean; must: boolean }[]; score: number; can_approve: boolean };
  bucket?: string };
interface Overview {
  tickets: number; in_articles: number; ai_extracted: number; articles: number; by_status: Record<string, number>;
  published: number; to_review: number; gaps: number; needs_check: number; multi_ticket: number; exact_duplicates: number;
  answering: number; rca_confirmed_pct: number | null; tickets_with_cause_pct: number | null; last_sync: string; sources: number;
  metrics: Metrics; settings: Settings; validated: number; proven_this_month: number; filtered_out: number;
  queue: { ready: number; fix: number; oneoff: number };
  ai_causes?: { accepted: number; dismissed: number; waiting: number; accepted_then_confirmed: number };
}
interface Metrics { labelled: number; by_l2: number; same: number; different: number; precision: number | null; recall: number | null; note: string }
interface Settings { group: number; strong: number; related: number; duplicate: number; auto_publish: boolean; sync_every_hours: number }
interface Pair { a: string; b: string; score: number; how: string; together: boolean; a_summary: string; b_summary: string;
  a_problem: string; b_problem: string; a_cause: string; b_cause: string }
interface Estimate { tickets: number; waiting: number; max_per_click: number; est_tokens_in: number; est_tokens_out_max: number;
  est_cost_usd_max: number; used_today: number; daily_cap: number; fits_today: boolean; model: string; enabled: boolean; per_call?: number; calls?: number }

export const STATUS: Record<Status, { label: string; color: "warning" | "success" | "subtle" | "informative" | "danger" | "important" }> = {
  draft: { label: "Gap – no fix yet", color: "subtle" }, review: { label: "To review", color: "warning" },
  published: { label: "Published", color: "success" }, revalidate: { label: "Revalidate", color: "important" },
  reference: { label: "Kept for reference", color: "informative" },
  retired: { label: "Retired", color: "informative" }, rejected: { label: "Archived", color: "danger" },
};
const RCA: Record<string, string> = { confirmed: "Cause confirmed", unconfirmed: "Cause suspected", unknown: "Cause unknown" };
const usd = (n: number) => `$${n.toFixed(n < 0.01 ? 4 : 2)}`;
const pct = (n: number | null | undefined) => (n == null ? "–" : `${Math.round(n * 100)}%`);

// ── Figures on top of Review ──────────────────────────────────────────────────────────
export function KbFigures() {
  const ov = useQuery({ queryKey: ["kb-overview"], queryFn: () => api.get<Overview>("/kb/overview") });
  const o = ov.data;
  if (!o) return <ErrorBar error={ov.error} />;
  return (
    <div className="kpis kb-figures">
      <Kpi label="Jira tickets" value={o.tickets} />
      <Kpi label="Left out (no value)" value={<Link to="/kb/sources#filtered">{o.filtered_out}</Link>} />
      <Kpi label="Ready to publish" value={o.queue.ready} />
      <Kpi label="Need a fix" value={o.queue.fix} />
      <Kpi label="One-offs" value={o.queue.oneoff} />
      <Kpi label="Published · answer users" value={`${o.published} · ${o.answering}`} />
      <Kpi label="Proven by reruns this month" value={o.proven_this_month} />
      {o.ai_causes && o.ai_causes.accepted + o.ai_causes.dismissed + o.ai_causes.waiting > 0 &&
        <Kpi label="AI causes accepted · dismissed" value={`${o.ai_causes.accepted} · ${o.ai_causes.dismissed}`} />}
    </div>
  );
}

function GroupingQuality({ m, s }: { m: Metrics; s: Settings }) {
  return (
    <div className="card">
      <div className="card-head"><h2>Grouping quality</h2><Hint text="Measured against L2's answers to “same problem?” and their splits / merges. Optional: grouping works without them." /></div>
      <p className="muted small">First, tickets of the same bot with the same error, title or problem text (or a Jira “Duplicate” link)
        share an article. Then a ticket with no such match joins the most similar article of its bot when they are similar on
        average ≥ {s.group.toFixed(2)}; otherwise it stays on its own. {s.related.toFixed(2)}–{s.group.toFixed(2)} is shown as related only.</p>
      <div className="kpis">
        <Kpi label="Answers from L2" value={m.by_l2} />
        <Kpi label="Precision" value={pct(m.precision)} />
        <Kpi label="Recall" value={pct(m.recall)} />
      </div>
      {m.note && <p className="muted small">{m.note}</p>}
      <p className="muted small">Different bots, two confirmed causes that disagree, and pairs L2 marked “different” are never grouped.</p>
    </div>
  );
}

function PairCheck() {
  const qc = useQueryClient();
  const canAct = useCan("admin");
  const q = useQuery({ queryKey: ["kb-pairs"], queryFn: () => api.get<{ items: Pair[]; waiting: number }>("/kb/pairs?limit=1") });
  const label = useMutation({
    mutationFn: (v: { a: string; b: string; label: string }) => api.post("/kb/pairs/label", v),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["kb-pairs"] }); qc.invalidateQueries({ queryKey: ["kb-overview"] }); },
  });
  const p = q.data?.items[0];
  return (
    <div className="card">
      <div className="card-head"><h2>Spot check <span className="muted small">optional · {q.data?.waiting ?? 0} pairs grouped by meaning</span></h2>
        <Hint text="A few pairs a month is enough: they measure how well grouping by meaning works and become rules for the next grouping." /></div>
      {!p && <p className="muted">Nothing to check. Pairs that were grouped by meaning (not by the same error or title) appear here.</p>}
      {p && <>
        <p className="muted small">Similarity {p.score.toFixed(2)} – {p.how}. Now {p.together ? "in the same article" : "in different articles"}.
          Your answer is kept as a rule for the next grouping.</p>
        <div className="grid2 pair">
          {(["a", "b"] as const).map((x) => (
            <div key={x} className="pair-side">
              <JiraLink k={p[x]} /> <span className="small"><Masked text={p[`${x}_summary`]} /></span>
              <p className="small"><Masked text={p[`${x}_problem`]} /></p>
              {p[`${x}_cause`] && <p className="small muted">Cause: <Masked text={p[`${x}_cause`]} /></p>}
            </div>))}
        </div>
        {canAct && <div className="row">
          <Button appearance="primary" disabled={label.isPending} onClick={() => label.mutate({ a: p.a, b: p.b, label: "same" })}>Same problem</Button>
          <Button disabled={label.isPending} onClick={() => label.mutate({ a: p.a, b: p.b, label: "different" })}>Different problems</Button>
          <Button appearance="subtle" onClick={() => qc.invalidateQueries({ queryKey: ["kb-pairs"] })}>Skip</Button>
        </div>}
      </>}
      <ErrorBar error={q.error ?? label.error} />
    </div>
  );
}

// ── Review / Articles: list + article ─────────────────────────────────────────────────
const REVIEW_VIEWS: Record<string, { label: string; params: string }> = {
  review: { label: "To review", params: "view=to_review" },
  check: { label: "Check grouping", params: "view=to_review" },
  gaps: { label: "Gaps (no fix)", params: "view=gaps" },
  auto: { label: "Auto-published", params: "view=auto" },
};

export function KbArticlesPage() {
  const [ask, setAsk] = useState(false);
  return (
    <>
      <div className="row"><Button size="small" appearance={ask ? "primary" : "secondary"} onClick={() => setAsk(!ask)}>{ask ? "Hide" : "Try a question (what would a user get?)"}</Button></div>
      {ask && <KbAsk />}
      <ArticleWorkspace mode="all" />
    </>
  );
}

function ArticleWorkspace({ mode }: { mode: "review" | "all" }) {
  const [sp, setSp] = useSearchParams();
  const view = sp.get("view") || "review";
  const sel = Number(sp.get("a")) || null;
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("published,revalidate");
  const [bot, setBot] = useState("");
  const params = mode === "review" ? REVIEW_VIEWS[view]?.params ?? "view=to_review"
    : new URLSearchParams({ q, status, bot }).toString();
  const list = useQuery({ queryKey: ["kb-articles", mode, params], queryFn: () => api.get<{ total: number; bots: string[]; items: Row[] }>(`/kb/articles?${params}&limit=200`) });
  let items = list.data?.items ?? [];
  if (mode === "review" && view === "check") items = items.filter((x) => x.needs_check);
  const pick = (id: number | null) => { const n = new URLSearchParams(sp); if (id) n.set("a", String(id)); else n.delete("a"); setSp(n, { replace: true }); };
  useEffect(() => { if (!sel && items.length && window.innerWidth > 1100) pick(items[0].id); }, [items.length]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="workspace kb-ws">
      <div className="card kb-list">
        {mode === "review" ? (
          <div className="chip-row">
            {Object.entries(REVIEW_VIEWS).map(([k, v]) => (
              <button key={k} className={`fchip${view === k ? " on" : ""}`} onClick={() => { const n = new URLSearchParams(); n.set("view", k); setSp(n); }}>{v.label}</button>))}
            <Link className="small" to="/incidents/suggestions">AI answers that worked →</Link>
          </div>
        ) : (
          <div className="row wrap">
            <Input placeholder="Search title, problem, error, KB-12 or a Jira key" value={q} onChange={(_, d) => setQ(d.value)} style={{ flex: 1, minWidth: 200 }} />
            <Dropdown value={status === "published,revalidate" ? "Published" : status ? STATUS[status as Status].label : "Any status"} selectedOptions={[status]} onOptionSelect={(_, d) => setStatus(d.optionValue ?? "")}>
              <Option value="published,revalidate">Published</Option><Option value="">Any status</Option>
              {Object.entries(STATUS).map(([k, v]) => <Option key={k} value={k}>{v.label}</Option>)}
            </Dropdown>
            <Dropdown value={bot || "Any bot"} selectedOptions={[bot]} onOptionSelect={(_, d) => setBot(d.optionValue ?? "")}>
              <Option value="">Any bot</Option>{(list.data?.bots ?? []).map((b) => <Option key={b} value={b}>{b}</Option>)}
            </Dropdown>
          </div>
        )}
        <p className="muted small">{items.length} article(s)</p>
        <ErrorBar error={list.error} />
        {list.isSuccess && !items.length && <Empty title={mode === "review" ? "Nothing to review" : "No articles"}>
          {mode === "review" ? "New and changed articles appear here after a Jira sync." : "Import Jira tickets under Sources."}</Empty>}
        <ul className="kb-items">
          {items.map((a) => (
            <li key={a.id} className={a.id === sel ? "on" : ""} onClick={() => pick(a.id)}>
              <div className="row"><span className="mono small">{a.key}</span><Badge size="small" appearance="tint" color={STATUS[a.status].color}>{STATUS[a.status].label}</Badge>
                {a.validated && <Badge size="small" appearance="tint" color="success" title={`${a.proven_runs} real rerun(s) worked`}>Validated</Badge>}
                {a.needs_check && <Badge size="small" appearance="outline" color="warning">check grouping</Badge>}
                {a.conflicts > 0 && <Badge size="small" appearance="outline" color="danger">conflict</Badge>}</div>
              <div className="t1"><Masked text={a.title || "(no title)"} /></div>
              <div className="muted small">{a.bot || "bot unknown"} · {a.tickets} ticket{a.tickets === 1 ? "" : "s"} · {a.fixes} fix · {a.workarounds} workaround · {RCA[a.rca_status]}</div>
            </li>))}
        </ul>
      </div>
      <div>{sel ? <ArticleView id={sel} onGone={() => pick(null)} onOpen={pick} /> : <div className="card"><p className="muted">Pick an article.</p></div>}</div>
    </div>
  );
}

export function ArticleView({ id, onGone, onOpen }: { id: number; onGone: () => void; onOpen: (id: number) => void }) {
  const qc = useQueryClient();
  const canAct = useCan("admin");
  const q = useQuery({ queryKey: ["kb-article", id], queryFn: () => api.get<DetailOut>(`/kb/articles/${id}`) });
  const a = q.data;
  const [title, setTitle] = useState(""); const [problem, setProblem] = useState(""); const [rc, setRc] = useState("");
  const [rcs, setRcs] = useState("unknown"); const [sols, setSols] = useState<Sol[]>([]);
  const [um, setUm] = useState(""); const [us, setUs] = useState<string[]>([]);
  const [picked, setPicked] = useState<string[]>([]); const [reason, setReason] = useState("");
  const [aiCause, setAiCause] = useState<number | null>(null); const [draftNote, setDraftNote] = useState("");
  useEffect(() => {
    if (!a) return;
    setTitle(a.title); setProblem(a.problem); setRc(a.root_cause); setRcs(a.rca_status);
    setSols(a.solutions.length ? a.solutions : [{ kind: "fix", text: "", source: "L2" }]);
    setUm(a.user_text?.message ?? ""); setUs(a.user_text?.steps ?? []); setPicked([]); setReason(""); setAiCause(null); setDraftNote("");
  }, [a?.id, a?.version]); // eslint-disable-line react-hooks/exhaustive-deps
  const refresh = () => ["kb-article", "kb-articles", "kb-overview", "kb-pairs"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
  const body = () => ({ title, problem, root_cause: rc, rca_status: rcs, solutions: sols.filter((x) => x.text.trim()), user_message: um, user_steps: us,
    ai_cause_used: aiCause != null && rc.trim() === (a?.ai_fix?.possible_causes?.[aiCause]?.cause ?? "").trim() ? aiCause : undefined });
  const save = useMutation({ mutationFn: (publish: boolean) => api[publish ? "post" : "put"](`/kb/articles/${id}${publish ? "/publish" : ""}`, body()), onSuccess: refresh });
  const setStatus = useMutation({ mutationFn: (status: string) => api.post(`/kb/articles/${id}/status`, { status, reason }), onSuccess: refresh });
  const groupingOk = useMutation({ mutationFn: () => api.post(`/kb/articles/${id}/grouping-ok`), onSuccess: refresh });
  const split = useMutation({ mutationFn: () => api.post<{ new: number }>(`/kb/articles/${id}/split`, { keys: picked }), onSuccess: refresh });
  const restore = useMutation({ mutationFn: (version: number) => api.post(`/kb/articles/${id}/restore`, { version }), onSuccess: refresh });
  const busy = [save, setStatus, groupingOk, split, restore].some((m) => m.isPending);
  const err = save.error ?? setStatus.error ?? groupingOk.error ?? split.error ?? restore.error ?? q.error;
  useEffect(() => { if (q.error && (q.error as { status?: number }).status === 400) onGone(); }, [q.error]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!a) return <div className="card"><ErrorBar error={q.error} />{!q.error && <p className="muted">Loading…</p>}</div>;
  const setSol = (n: number, p: Partial<Sol>) => setSols(sols.map((x, i) => (i === n ? { ...x, ...p } : x)));
  const editable = canAct && !["retired", "rejected"].includes(a.status);

  return (
    <div className="detail-grid">
      <div>
        <div className="card">
          <div className="row wrap">
            <strong className="mono">{a.key}</strong>
            <Badge appearance="filled" color={STATUS[a.status].color}>{STATUS[a.status].label}</Badge>
            <Badge appearance="tint" color={a.rca_status === "confirmed" ? "success" : a.rca_status === "unconfirmed" ? "warning" : "subtle"}>{RCA[a.rca_status]}</Badge>
            {a.answers_users ? <Badge appearance="tint" color="brand">Answers users</Badge> : <Badge appearance="outline" color="subtle">L2 only</Badge>}
            {a.auto_published && <Badge appearance="outline" color="informative" title={a.published_by}>auto-published from Jira's Resolution description</Badge>}
            <span className="muted small">{a.bot || "bot unknown"} · {a.tickets} Jira ticket{a.tickets === 1 ? "" : "s"} · v{a.version}</span>
          </div>
          {a.validated && <p className="ok-line small">Validated – {a.proven_runs} real rerun{a.proven_runs === 1 ? "" : "s"} worked with this answer.</p>}
          {!a.validated && a.proven_runs > 0 && <p className="muted small">{a.proven_runs} real rerun{a.proven_runs === 1 ? "" : "s"} worked with this answer.</p>}
          {a.quality && (
            <ul className="qchecks" aria-label="Quality checklist">
              {a.quality.checks.map((c) => (
                <li key={c.key} className={c.ok ? "ok" : c.must ? "must" : "miss"}>{c.ok ? "✓" : c.must ? "✗" : "○"} {c.label}{!c.ok && c.must ? " (needed to approve)" : ""}</li>))}
            </ul>)}
          {a.status === "revalidate" && <p className="warn-line">Revalidate: {a.revalidate_reason}</p>}
          {a.needs_check && <p className="warn-line">Check grouping: {a.check_reason}</p>}
          {a.conflicts.map((c, i) => <p key={i} className="warn-line">{c.text}{c.items.length ? `: ${c.items.join(" · ")}` : ""}</p>)}

          {editable ? <>
            <Field label="Title"><Input value={title} onChange={(_, d) => setTitle(d.value)} /></Field>
            <Field label="Problem"><Textarea value={problem} onChange={(_, d) => setProblem(d.value)} resize="vertical" rows={3} /></Field>
            <div className="row wrap">
              <Field label="Root cause" style={{ flex: 1, minWidth: 260 }}><Textarea value={rc} onChange={(_, d) => setRc(d.value)} resize="vertical" /></Field>
              <Field label="Cause is">
                <Dropdown value={RCA[rcs]} selectedOptions={[rcs]} onOptionSelect={(_, d) => setRcs(d.optionValue ?? "unknown")}>
                  {Object.entries(RCA).map(([k, v]) => <Option key={k} value={k}>{v}</Option>)}
                </Dropdown>
              </Field>
            </div>
            <div className="lbl">Fixes and workarounds <span className="muted small">(for L2 – users get the plain text below)</span></div>
            {sols.map((x, n) => (
              <div key={n} className="sol-row">
                <Dropdown className="sol-kind" value={x.kind === "fix" ? "Fix" : "Workaround"} selectedOptions={[x.kind]}
                          onOptionSelect={(_, d) => setSol(n, { kind: (d.optionValue as Sol["kind"]) ?? "fix" })}>
                  <Option value="fix">Fix</Option><Option value="workaround">Workaround</Option>
                </Dropdown>
                <Textarea className="sol-text" value={x.text} onChange={(_, d) => setSol(n, { text: d.value })} resize="vertical" />
                <div className="sol-meta">
                  {x.source === "AI" ? (x.proven
                    ? <Badge size="small" color="success" appearance="tint">AI – proven by #{x.proven_incident}</Badge>
                    : <Badge size="small" color="warning" appearance="tint" title="Not shown to users until a user's rerun worked with it">AI – L2 only until proven</Badge>)
                    : x.source && x.source !== "L2" && <span className="muted small">from <JiraLink k={x.source} /></span>}
                  {x.source === "AI" && !x.proven && a.solutions[n]?.text === x.text && <ProveButton id={id} index={n} onDone={refresh} />}
                  <Button size="small" appearance="subtle" onClick={() => setSols(sols.filter((_, i) => i !== n))}>Remove</Button>
                </div>
              </div>))}
            <Button size="small" onClick={() => setSols([...sols, { kind: "workaround", text: "", source: "L2" }])}>+ Add fix or workaround</Button>
            <AiFixCard id={id} saved={a.ai_fix} onDraft={(f) => {
              const add: Sol[] = [];
              if (f.fix) add.push({ kind: "fix", text: f.fix, source: "AI" });
              if (f.workaround) add.push({ kind: "workaround", text: f.workaround, source: "AI" });
              setSols([...sols.filter((x) => x.text.trim()), ...add]);
              if (!um && f.user_message && f.user_check?.ok !== false) { setUm(f.user_message); setUs(f.user_steps); }
              const top = f.causes_dismissed_at ? undefined : f.possible_causes?.[0];
              if (top && (!rc.trim() || rcs === "unknown")) {
                setRc(top.cause); setRcs("unconfirmed"); setAiCause(0);
                setDraftNote("Cause, fix and workaround copied from the AI. The cause is marked suspected – nothing is saved until you click Save or Publish.");
              } else if (top) {
                setDraftNote("Fix and workaround copied. The cause field already had text, so it was kept – use “Use this cause” on another AI cause to replace it.");
              } else setDraftNote("Fix and workaround copied – nothing is saved until you click Save or Publish.");
            }} />
            {draftNote && <div className="ok-line small">{draftNote}</div>}
            <details className="ut-details" open={!!(um || us.length)}>
              <summary>What to tell the user (optional) – Business Ops wording</summary>
              <UserTextEditor message={um} steps={us} onChange={(m, st) => { setUm(m); setUs(st); }} refKey={a.key}
                sourceText={[rc && `Cause: ${rc}`, ...sols.filter((x) => x.text.trim()).map((x) => `${x.kind}: ${x.text}`)].filter(Boolean).join("\n")} />
            </details>
            <div className="row wrap" style={{ marginTop: 10 }}>
              <Button appearance="primary" disabled={busy || !sols.some((x) => x.text.trim())} onClick={() => save.mutate(true)}>
                {a.status === "published" ? "Save and keep published" : "Publish"}</Button>
              <Button disabled={busy} onClick={() => save.mutate(false)}>Save draft</Button>
              {a.status === "revalidate" && <Button disabled={busy} onClick={() => setStatus.mutate("confirm")}>Still correct – confirm</Button>}
            </div>
            <p className="muted small">Publish = L2 approves: the article answers users{rcs === "unconfirmed" ? " – not while the cause is only suspected (L2 only)" : ""}.
              {sols.some((x) => x.source === "AI" && !x.proven) && " AI fixes are not shown to users until a user's rerun proved them."}
              Anything personal you type is masked before it is saved.</p>
          </> : <ReadOnly a={a} />}
          <ErrorBar error={err} />
        </div>

        <div className="card">
          <div className="card-head"><h2>Jira tickets behind this article</h2></div>
          <div className="table-wrap">
            <table className="t small kb-tickets"><thead><tr>{canAct && <th />}<th>Ticket</th><th>Problem</th><th>Cause</th><th>Fix / workaround</th><th>Why here</th>{canAct && <th />}</tr></thead>
              <tbody>{a.tickets_detail.map((t) => (
                <tr key={t.jira_key}>
                  {canAct && <td><Checkbox checked={picked.includes(t.jira_key)} onChange={(_, d) => setPicked(d.checked ? [...picked, t.jira_key] : picked.filter((k) => k !== t.jira_key))} /></td>}
                  <td><JiraLink k={t.jira_key} /><div className="muted">{t.status}{t.task ? ` · ${t.task}` : ""}</div>
                    {t.reopened > 0 && <Badge size="small" color="important" appearance="outline">reopened</Badge>}</td>
                  <td><Masked text={(t.problem || t.summary).slice(0, 300)} /></td>
                  <td>{t.root_cause ? <><Masked text={t.root_cause.slice(0, 220)} /><div className="muted">{RCA[t.rca_status]}</div></> : <span className="muted">–</span>}</td>
                  <td>{t.resolution ? <Masked text={t.resolution.slice(0, 240)} /> : <span className="muted">–</span>}
                    {t.workaround.slice(0, 2).map((w, i) => <div key={i} className="muted">Workaround: <Masked text={w.slice(0, 160)} /></div>)}
                    {t.fix_source && <div className="muted">from {t.fix_source === "description" ? "Resolution description" : t.fix_source}</div>}
                    {t.evidence.length > 0 && <details><summary className="small">Evidence ({t.evidence.length})</summary>
                      <ul className="small">{t.evidence.map((e, i) => <li key={i}><strong>{e.type.replace("_", " ").toLowerCase()}</strong> · {e.where}: <Masked text={e.statement} /></li>)}</ul></details>}</td>
                  <td className="muted">{t.how}{t.locked ? " · placed by L2" : ""}</td>
                  {canAct && <td><TicketActions t={t} articleId={a.id} onDone={refresh} /></td>}
                </tr>))}</tbody></table>
          </div>
        </div>
      </div>

      <aside>
        <div className="card">
          <div className="card-head"><h2>Why these tickets are together</h2></div>
          <ul className="small">{a.why.map((w, i) => <li key={i}>{w}</li>)}</ul>
          {canAct && a.tickets > 1 && <div className="col">
            {a.needs_check && <Button disabled={busy} onClick={() => groupingOk.mutate()}>Grouping is right</Button>}
            <Button disabled={busy || !picked.length || picked.length === a.tickets} onClick={() => split.mutate()}
                    title="The ticked tickets move to a new article and never rejoin these">Not the same problem – split ticked ({picked.length})</Button>
          </div>}
        </div>
        {a.other_causes.length > 0 && <div className="card">
          <div className="card-head"><h2>Other causes mentioned</h2></div>
          <ul className="small">{a.other_causes.map((c, i) => <li key={i}><JiraLink k={c.jira_key} /> ({c.status}): <Masked text={c.text.slice(0, 200)} /></li>)}</ul>
        </div>}
        <RelatedMerge id={id} related={a.related} onOpen={onOpen} />
        {canAct && <div className="card">
          <div className="card-head"><h2>More actions</h2></div>
          <Field label="Reason (optional)"><Input value={reason} onChange={(_, d) => setReason(d.value)} /></Field>
          <div className="row wrap">
            {["draft", "review"].includes(a.status) && <Button size="small" disabled={busy} title="L2 can still find it; it never answers users" onClick={() => setStatus.mutate("reference")}>Keep for reference</Button>}
            {a.status !== "retired" && a.status !== "reference" && ["published", "revalidate"].includes(a.status) && <Button size="small" disabled={busy} onClick={() => setStatus.mutate("retired")}>Retire (out of date)</Button>}
            {a.status !== "rejected" && <Button size="small" disabled={busy} onClick={() => setStatus.mutate("rejected")}>Archive (not useful)</Button>}
            {["retired", "rejected", "published", "reference"].includes(a.status) && <Button size="small" disabled={busy} onClick={() => setStatus.mutate("review")}>Back to review</Button>}
          </div>
        </div>}
        <div className="card">
          <div className="card-head"><h2>History</h2></div>
          <ul className="small versions">{a.versions.map((v) => (
            <li key={v.version}>v{v.version} · {v.action} · {v.by} · {fmt(v.at)}
              {canAct && v.version !== a.version && <Button size="small" appearance="subtle" disabled={busy} onClick={() => restore.mutate(v.version)}>Restore</Button>}</li>))}</ul>
        </div>
      </aside>
    </div>
  );
}

function ReadOnly({ a }: { a: DetailOut }) {
  return (
    <div className="kb-read">
      <h3><Masked text={a.title} /></h3>
      <p><Masked text={a.problem} /></p>
      <p><strong>Root cause:</strong> {a.root_cause ? <Masked text={a.root_cause} /> : <span className="muted">not known</span>}</p>
      <ul>{a.solutions.map((s, i) => <li key={i}><strong>{s.kind === "fix" ? "Fix" : "Workaround"}:</strong> <Masked text={s.text} /> {s.source !== "L2" && <JiraLink k={s.source} />}</li>)}</ul>
    </div>
  );
}

function TicketActions({ t, articleId, onDone }: { t: Ticket; articleId: number; onDone: () => void }) {
  const [open, setOpen] = useState(false);
  const [target, setTarget] = useState("");
  const est = useQuery({ queryKey: ["kb-doc-est", t.doc_id], enabled: open && !!t.doc_id,
    queryFn: () => api.post<Estimate>(`/kb/documents/${t.doc_id}/extract/estimate`) });
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);
  useEffect(() => { if (job.data?.status === "succeeded") onDone(); }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const extract = useMutation({ mutationFn: () => api.post<{ job_id: number }>(`/kb/documents/${t.doc_id}/extract`), onSuccess: (r) => setJobId(r.job_id) });
  const move = useMutation({ mutationFn: () => api.post("/kb/articles/move", { jira_key: t.jira_key, target: target ? Number(target.replace(/\D/g, "")) : null }), onSuccess: onDone });
  if (!open) return <Button size="small" appearance="subtle" onClick={() => setOpen(true)}>Actions</Button>;
  return (
    <div className="col tight">
      <div className="row"><Input size="small" placeholder="KB-n or empty" value={target} onChange={(_, d) => setTarget(d.value)} style={{ width: 110 }} />
        <Button size="small" disabled={move.isPending || target === `KB-${articleId}`} onClick={() => move.mutate()}
                title="Empty = the ticket gets an article of its own">Move</Button></div>
      {t.doc_id && <Button size="small" disabled={!est.data?.enabled || extract.isPending || !!(job.data && !["succeeded", "failed"].includes(job.data.status))}
                           onClick={() => extract.mutate()} title={est.data && !est.data.enabled ? "The AI model is switched off" : "Reads description and comments; result shown to L2"}>
        {t.ai_extracted ? "Read again with AI" : "Extract with AI"}{est.data ? ` · ~${usd(est.data.est_cost_usd_max)}` : ""}</Button>}
      <JobStatus job={job.data} />
      <ErrorBar error={move.error ?? extract.error} />
    </div>
  );
}

// ── Ask ───────────────────────────────────────────────────────────────────────────────
interface AskHit { id: number; key: string; title: string; bot: string; status: Status; rca_status: string; score: number;
  parts: { vector: number; keyword: number; meta: number }; root_cause: string; solutions: Sol[]; tickets: number;
  answers_users: boolean; matched_words: string[] }
interface Explained { answer: string; unconfirmed: string; cites: string[]; dropped_cites: string[]; confidence: number; label: string; cost_usd: number }

export function KbAsk() {
  const [text, setText] = useState("");
  const [bot, setBot] = useState(""); const [task, setTask] = useState("");
  const search = useMutation({ mutationFn: () => api.post<{ masked_question: string; note: string; results: AskHit[]; weights: Record<string, number> }>("/kb/ask", { text, bot, task }) });
  const hits = search.data?.results ?? [];
  const ids = useMemo(() => hits.slice(0, 3).map((h) => h.id), [hits]);
  const est = useQuery({ queryKey: ["kb-explain-est", search.data?.masked_question, ids.join(",")], enabled: ids.length > 0,
    queryFn: () => api.post<{ tokens: number; cost_usd: number; enabled: boolean }>("/kb/ask/explain/estimate", { text, ids }) });
  const explain = useMutation({ mutationFn: () => api.post<Explained>("/kb/ask/explain", { text, ids }) });
  useEffect(() => { explain.reset(); }, [search.data]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <>
      <div className="card">
        <div className="card-head"><h2>Ask the knowledge base</h2></div>
        <p className="muted small">Paste an error or describe the problem. Search combines meaning (vector), exact words such as error codes
          (keyword) and bot / task. It is free; only “Explain with AI” calls the AI, and shows the cost first.</p>
        <Textarea value={text} onChange={(_, d) => setText(d.value)} rows={3} resize="vertical" placeholder="e.g. MT540 rejected with K47" style={{ width: "100%" }} />
        <div className="row wrap" style={{ marginTop: 8 }}>
          <BotTaskPicker bot={bot} task={task} onChange={(b, t) => { setBot(b); setTask(t); }} allLabel="Any" />
          <Button appearance="primary" disabled={!text.trim() || search.isPending} onClick={() => search.mutate()}>Search</Button>
        </div>
        {search.data?.note && <p className="muted small">{search.data.note}</p>}
        {search.data && <p className="muted small">Sent (masked): <Masked text={search.data.masked_question.slice(0, 200)} /></p>}
        <ErrorBar error={search.error} />
      </div>
      {search.isSuccess && !hits.length && <div className="card"><Empty title="Nothing found">No article matches. Try other words or the exact error text.</Empty></div>}
      {hits.length > 0 && <div className="card">
        <div className="row"><h2 style={{ margin: 0 }}>Articles found</h2>
          <Button disabled={!est.data?.enabled || explain.isPending} onClick={() => explain.mutate()}>
            Explain with AI{est.data ? ` · ~${est.data.tokens} tokens · ${usd(est.data.cost_usd)}` : ""}</Button>
          <Hint text="Sends the masked question and the top 3 articles. The answer cites them by KB key; citations of anything else are dropped." /></div>
        {explain.data && <div className="ai-answer">
          <Badge appearance="outline" color="warning">{explain.data.label}</Badge>
          <p><Masked text={explain.data.answer} /></p>
          {explain.data.unconfirmed && <p className="muted small">Not confirmed by the articles: <Masked text={explain.data.unconfirmed} /></p>}
          <p className="muted small">Cites {explain.data.cites.join(", ") || "nothing"} · confidence {Math.round(explain.data.confidence * 100)}% · {usd(explain.data.cost_usd)}
            {explain.data.dropped_cites.length > 0 && ` · dropped: ${explain.data.dropped_cites.join(", ")}`}</p>
        </div>}
        <ErrorBar error={explain.error} />
        <ul className="kb-hits">{hits.map((h) => (
          <li key={h.id}>
            <div className="row wrap">
              <Link className="mono" to={`/kb/articles?a=${h.id}`}>{h.key}</Link>
              <Badge size="small" appearance="tint" color={STATUS[h.status].color}>{STATUS[h.status].label}</Badge>
              {h.answers_users ? <Badge size="small" color="brand" appearance="tint">answers users</Badge> : <Badge size="small" appearance="outline">L2 only</Badge>}
              <strong><Masked text={h.title} /></strong>
              <span className="muted small">score {h.score.toFixed(2)} = vector {h.parts.vector.toFixed(2)} · keyword {h.parts.keyword.toFixed(2)} · bot/status {h.parts.meta.toFixed(2)}</span>
            </div>
            {h.root_cause && <div className="small">Cause ({RCA[h.rca_status].toLowerCase()}): <Masked text={h.root_cause.slice(0, 240)} /></div>}
            <ul className="small">{h.solutions.map((s, i) => <li key={i}>{s.kind === "fix" ? "Fix" : "Workaround"}: <Masked text={s.text.slice(0, 220)} /></li>)}</ul>
            <div className="muted small">{h.tickets} Jira ticket(s){h.matched_words.length ? ` · matched: ${h.matched_words.join(", ")}` : ""}</div>
          </li>))}</ul>
      </div>}
    </>
  );
}

// ── Sources (managers) ────────────────────────────────────────────────────────────────
export function KbSources() {
  const isManager = useCan("manager");
  return (
    <>
      {isManager && <div className="grid2">
        <JiraSync />
        <BulkExtract />
        <BulkAiFix />
      </div>}
      {isManager && <GroupingSettings />}
      <div className="grid2">
        {isManager && <CompareCard />}
        <FilteredCard />
      </div>
      <div className="grid2"><GroupingCard /><PairCheck /></div>
      {isManager && <KbImports />}
      {isManager && <KbIndex />}
      {!isManager && <p className="muted small">Importing from Jira, AI reading, grouping settings and the index are for managers.</p>}
    </>
  );
}

function GroupingCard() {
  const ov = useQuery({ queryKey: ["kb-overview"], queryFn: () => api.get<Overview>("/kb/overview") });
  return ov.data ? <GroupingQuality m={ov.data.metrics} s={ov.data.settings} /> : <ErrorBar error={ov.error} />;
}

interface Side { groups: number; multi: number; single: number; agreement: { precision: number | null; recall: number | null; labelled: number } }
interface Compare { tickets: number; filtered_out: number; tickets_with_fix: number; now: Side & { joined_by: Record<string, number> }; stored: Side }

function CompareCard() {
  const [go, setGo] = useState(false);
  const q = useQuery({ queryKey: ["kb-compare"], queryFn: () => api.get<Compare>("/kb/compare"), enabled: go });
  const c = q.data;
  const row = (label: string, a: string | number, b: string | number) => <tr><td>{label}</td><td>{a}</td><td>{b}</td></tr>;
  return (
    <div className="card">
      <div className="card-head"><h2>Check before regrouping</h2><Hint text="A dry run of the grouping on today's tickets, next to the articles stored now. Nothing is written; embeddings already paid for are reused." /></div>
      {!c && <Button disabled={q.isFetching} onClick={() => (go ? q.refetch() : setGo(true))}>{q.isFetching ? "Working…" : "Run the check"}</Button>}
      {c && <>
        <p className="small">{c.tickets} tickets in the KB · {c.filtered_out} left out as not useful · {c.tickets_with_fix} with a fix</p>
        <table className="tbl small"><thead><tr><th></th><th>Grouping now</th><th>Stored articles</th></tr></thead><tbody>
          {row("Articles", c.now.groups, c.stored.groups)}
          {row("With 2+ tickets", c.now.multi, c.stored.multi)}
          {row("Single tickets", c.now.single, c.stored.single)}
          {row("Agrees with L2 (precision)", pct(c.now.agreement.precision), pct(c.stored.agreement.precision))}
          {row("Agrees with L2 (recall)", pct(c.now.agreement.recall), pct(c.stored.agreement.recall))}
        </tbody></table>
        <p className="muted small">Joined by: {Object.entries(c.now.joined_by).map(([k, v]) => `${k} ${v}`).join(" · ") || "–"}.
          {c.now.agreement.labelled ? ` ${c.now.agreement.labelled} L2 answers compared.` : " No L2 answers yet – use the spot check to measure."}</p>
        <Button size="small" appearance="subtle" onClick={() => q.refetch()}>Run again</Button>
      </>}
      <ErrorBar error={q.error} />
    </div>
  );
}

interface FilteredRow { id: number; jira_key: string; summary: string; status: string; reason: string; kept: boolean }

function FilteredCard() {
  const qc = useQueryClient();
  const canAct = useCan("admin");
  const q = useQuery({ queryKey: ["kb-filtered"], queryFn: () => api.get<{ total: number; by_reason: Record<string, number>; items: FilteredRow[] }>("/kb/filtered?limit=100") });
  const keep = useMutation({ mutationFn: (v: { id: number; keep: boolean }) => api.post(`/kb/documents/${v.id}/keep`, { keep: v.keep }),
    onSuccess: () => ["kb-filtered", "kb-overview", "kb-queue"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })) });
  const d = q.data;
  return (
    <div className="card" id="filtered">
      <div className="card-head"><h2>Left out – not useful for the KB</h2><Hint text="Access requests, “how do I” questions, tickets closed as duplicate / won't fix with no cause, and tickets whose comments are only chasers or automatic messages. Bring one back if it is useful after all." /></div>
      {d && <p className="small">{Object.entries(d.by_reason).map(([k, v]) => `${v} ${k}`).join(" · ") || "Nothing left out."}</p>}
      <ul className="kb-items compact">{(d?.items ?? []).map((x) => (
        <li key={x.id}><div className="row"><JiraLink k={x.jira_key} /><span className="small"><Masked text={x.summary} /></span></div>
          <div className="row"><span className="muted small">{x.kept ? "brought back by L2" : x.reason}</span>
            {canAct && <Button size="small" appearance="subtle" disabled={keep.isPending} onClick={() => keep.mutate({ id: x.id, keep: !x.kept })}>{x.kept ? "Leave out again" : "Bring back"}</Button>}</div>
        </li>))}</ul>
      <ErrorBar error={q.error ?? keep.error} />
    </div>
  );
}

function JiraSync() {
  const qc = useQueryClient();
  const imports = useQuery({ queryKey: ["imports"], queryFn: () => api.get<KbImport[]>("/kb/imports") });
  const jira = (imports.data ?? []).filter((i) => i.source === "jira");
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);
  useEffect(() => { if (job.data?.status === "succeeded") ["imports", "kb-overview", "kb-articles"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })); }, [job.data?.status, qc]);
  const sync = useMutation({ mutationFn: (v: { id: number; full: boolean }) => api.post<{ job_id: number }>(`/kb/imports/${v.id}/sync`, { full: v.full }), onSuccess: (r) => setJobId(r.job_id) });
  const regroup = useMutation({ mutationFn: () => api.post<{ job_id: number }>("/kb/articles-regroup"), onSuccess: (r) => setJobId(r.job_id) });
  const running = !!job.data && !["succeeded", "failed"].includes(job.data.status);
  return (
    <div className="card">
      <div className="card-head"><h2>Keep in sync with Jira</h2></div>
      <p className="muted small">“Sync” reads only tickets changed since the last sync (with a day of overlap), their comments, links and
        history, plus Genie Pulse's own tickets that reached Done. Articles are regrouped and the index is updated automatically.</p>
      {!jira.length && <p className="muted">No Jira source yet – import from Jira epics below.</p>}
      <ul className="kb-sources">{jira.map((i) => {
        const j = i.stats?.jira ?? {};
        const last = (j.history ?? []).slice(-1)[0];
        return (
          <li key={i.id}>
            <strong>{i.filename}</strong> <span className="muted small">{i.row_count} tickets · last sync {j.last_sync ? fmt(j.last_sync) : "never"}
              {last ? ` · ${last.read} read, ${last.new} new, ${last.changed} changed` : ""}</span>
            <div className="row">
              <Button size="small" appearance="primary" disabled={running || sync.isPending} onClick={() => sync.mutate({ id: i.id, full: false })}>Sync now</Button>
              <Button size="small" disabled={running || sync.isPending} onClick={() => sync.mutate({ id: i.id, full: true })}>Full sync</Button>
            </div>
          </li>);
      })}</ul>
      <Button size="small" disabled={running || regroup.isPending} onClick={() => regroup.mutate()}>Regroup now</Button>
      <JobStatus job={job.data} />
      <ErrorBar error={imports.error ?? sync.error ?? regroup.error} />
    </div>
  );
}

function BulkExtract() {
  const qc = useQueryClient();
  const est = useQuery({ queryKey: ["kb-ai-est"], queryFn: () => api.post<Estimate>("/kb/ai-extract/estimate", {}) });
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);
  useEffect(() => { if (job.data && ["succeeded", "failed"].includes(job.data.status)) ["kb-ai-est", "kb-overview", "kb-articles"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })); }, [job.data?.status, qc]); // eslint-disable-line react-hooks/exhaustive-deps
  const run = useMutation({ mutationFn: () => api.post<{ job_id: number }>("/kb/ai-extract", {}), onSuccess: (r) => setJobId(r.job_id) });
  const e = est.data;
  const running = !!job.data && !["succeeded", "failed"].includes(job.data.status);
  return (
    <div className="card">
      <div className="card-head"><h2>Read tickets with AI</h2><Hint text="The AI reads description and comments in order and writes down problem, symptoms, confirmed vs suspected cause, fix, workaround and evidence. Masked first; never paid twice for the same ticket." /></div>
      {e && <>
        <p className="small">{e.waiting} ticket(s) where the rules found no fix or no cause, not read by the AI yet. Next click reads {e.tickets} (max {e.max_per_click} per click,
          {" "}{e.per_call ?? 5} per AI call): ~{e.est_tokens_in + e.est_tokens_out_max} tokens, at most {usd(e.est_cost_usd_max)} on {e.model}.</p>
        <p className="muted small">Used today {e.used_today} of {e.daily_cap} tokens.{!e.fits_today && " This click would pass today's cap – it stops at the cap and continues next time."}</p>
        <Button appearance="primary" disabled={!e.enabled || !e.tickets || running || run.isPending} onClick={() => run.mutate()}>
          {e.enabled ? `Read ${e.tickets} ticket(s) with AI` : "AI model switched off"}</Button>
        <p className="muted small">Tickets the rules already read (fix and cause found) are not sent. L2 can also read a single ticket from its article (Review → ticket → Actions).</p>
      </>}
      <JobStatus job={job.data} />
      {job.data?.status === "succeeded" && job.data.result && (() => {
        const r = job.data.result as { tickets?: number; fix_found?: number; no_fix?: number; cost_usd?: number; stopped?: string };
        return <p className="small">Read {r.tickets ?? 0} · fix found {r.fix_found ?? 0} · no fix {r.no_fix ?? 0} · cost {usd(r.cost_usd ?? 0)}{r.stopped ? ` · stopped: ${r.stopped}` : ""}</p>;
      })()}
      <ErrorBar error={est.error ?? run.error} />
    </div>
  );
}

function GroupingSettings() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["kb-art-settings"], queryFn: () => api.get<Settings>("/kb/articles-settings") });
  const [v, setV] = useState<Settings | null>(null);
  useEffect(() => { if (q.data) setV(q.data); }, [q.data]);
  const save = useMutation({ mutationFn: () => api.put<Settings>("/kb/articles-settings", v), onSuccess: () => qc.invalidateQueries({ queryKey: ["kb-art-settings"] }) });
  if (!v) return null;
  const num = (k: "group" | "strong" | "related" | "duplicate", label: string) => (
    <Field label={label}><Input type="number" step="0.01" min="0.3" max="1" value={String(v[k])} onChange={(_, d) => setV({ ...v, [k]: Number(d.value) })} style={{ width: 100 }} /></Field>);
  return (
    <div className="card">
      <div className="card-head"><h2>Grouping and schedule</h2></div>
      <div className="row wrap">
        {num("group", "Group at")}{num("strong", "No check needed from")}{num("related", "Related from")}{num("duplicate", "Suggest merging from")}
        <Field label="Sync Jira every">
          <Dropdown value={v.sync_every_hours ? `${v.sync_every_hours} h` : "Off (manual)"} selectedOptions={[String(v.sync_every_hours)]}
                    onOptionSelect={(_, d) => setV({ ...v, sync_every_hours: Number(d.optionValue) })}>
            {[0, 1, 2, 4, 6, 12, 24].map((h) => <Option key={h} value={String(h)}>{h ? `${h} h` : "Off (manual)"}</Option>)}
          </Dropdown>
        </Field>
        <Switch checked={v.auto_publish} label="Publish articles whose fix is in Jira's Resolution description" onChange={(_, d) => setV({ ...v, auto_publish: d.checked })} />
        <Button appearance="primary" disabled={save.isPending} onClick={() => save.mutate()}>Save</Button>
      </div>
      <p className="muted small">Changes apply at the next grouping (“Regroup now” or the next sync). Published articles and tickets L2 moved are never regrouped.</p>
      <ErrorBar error={save.error ?? q.error} />
    </div>
  );
}

// ── AI fix suggestion (on click, cost first; L2 only until a user's rerun proves it) ──────────────
function AiFixCard({ id, saved, onDraft }: { id: number; saved: AiFix | null; onDraft: (f: AiFix) => void }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(!!saved);
  const est = useQuery({ queryKey: ["kb-aifix-est", id], enabled: open,
    queryFn: () => api.post<{ tokens: number; cost_usd: number; ai_enabled: boolean; saved: boolean }>(`/kb/articles/${id}/ai-fix/estimate`) });
  const ask = useMutation({ mutationFn: (force: boolean) => api.post<AiFix>(`/kb/articles/${id}/ai-fix`, { force }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["kb-article", id] }) });
  const f = ask.data ?? saved;
  if (!open) return <div style={{ marginTop: 8 }}><Button size="small" onClick={() => setOpen(true)}>Suggest cause &amp; fix (AI)…</Button></div>;
  const e = est.data;
  return (
    <div className="ai-fix card-inner">
      <div className="row wrap">
        <strong>AI cause &amp; fix suggestion</strong>
        <Badge size="small" appearance="outline" color="warning">AI suggestion – not verified</Badge>
        {!f && e && <Button size="small" appearance="primary" disabled={!e.ai_enabled || ask.isPending} onClick={() => ask.mutate(false)}>
          {e.ai_enabled ? `Suggest cause & fix · ~${e.tokens} tokens · ${usd(e.cost_usd)}` : "AI model switched off"}</Button>}
        {f && <Button size="small" disabled={ask.isPending} onClick={() => ask.mutate(true)}>Ask again{e ? ` · ${usd(e.cost_usd)}` : ""}</Button>}
      </div>
      <p className="muted small">Uses the article's problem, error, its tickets and comments, the Genie exception glossary, the systems the bot
        uses and similar articles with a confirmed cause – masked first. Nothing is sent until you click.</p>
      {f && <AiCauses id={id} f={f} />}
      {f && <>
        {!f.enough_evidence && <p className="warn-line">Not enough evidence for a confident fix – check the points below first.</p>}
        {f.fix && <p><strong>Fix:</strong> <Masked text={f.fix} /></p>}
        {f.workaround && <p><strong>Workaround:</strong> <Masked text={f.workaround} /></p>}
        {f.user_message && <p><strong>For the user:</strong> {f.user_message}{f.user_steps.length ? ` – ${f.user_steps.join(" · ")}` : ""}</p>}
        {f.verification.length > 0 && <div><strong>Check that it worked:</strong><ul className="small">{f.verification.map((x, i) => <li key={i}>{x}</li>)}</ul></div>}
        <p className="muted small">Confidence {Math.round(f.confidence * 100)}% · based on {f.based_on.join(", ") || "the article only"} · {f.model} · {usd(f.cost_usd)}</p>
        {(f.fix || f.workaround) && <Button size="small" onClick={() => onDraft(f)}>Use as draft</Button>}
        <span className="muted small"> Adds it as a solution marked AI. Users never see it until you link an incident where a user's rerun worked with it.</span>
      </>}
      <ErrorBar error={est.error ?? ask.error} />
    </div>
  );
}

function AiCauses({ id, f }: { id: number; f: AiFix }) {
  const qc = useQueryClient();
  const canAct = useCan("admin");
  const done = () => ["kb-article", "kb-queue", "kb-overview", "kb-articles"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
  const use = useMutation({ mutationFn: (index: number) => api.post(`/kb/articles/${id}/ai-cause/use`, { index }), onSuccess: done });
  const dismiss = useMutation({ mutationFn: () => api.post(`/kb/articles/${id}/ai-cause/dismiss`), onSuccess: done });
  const cs = f.possible_causes ?? [];
  if (!f.asked_for?.includes("cause") && !cs.length) return null;
  return (
    <div className="ai-causes">
      <div className="row wrap"><strong>Possible root causes</strong>
        <Badge size="small" appearance="outline" color="warning">AI – not verified</Badge>
        {f.cause_used_at && <span className="muted small">one was accepted by L2</span>}
        {f.causes_dismissed_at && <span className="muted small">dismissed</span>}</div>
      {!cs.length && <p className="warn-line">Not enough evidence for a cause – the AI did not guess. Check the tickets' comments, or ask the reporter's team.</p>}
      <ol className="small">{cs.map((c, i) => (
        <li key={i} className={c.used ? "used" : ""}>
          <div><Masked text={c.cause} /> <span className="muted">· {Math.round(c.confidence * 100)}%</span>{c.used && <Badge size="small" appearance="tint" color="success"> in use</Badge>}</div>
          {c.evidence.length > 0 && <div className="muted">Evidence: {c.evidence.map((e, n) => <span key={n}><Masked text={e} />{n < c.evidence.length - 1 ? " · " : ""}</span>)}</div>}
          {c.how_to_confirm && <div className="muted">How to confirm: <Masked text={c.how_to_confirm} /></div>}
          {canAct && !c.used && !f.causes_dismissed_at && <Button size="small" appearance="subtle" disabled={use.isPending} onClick={() => use.mutate(i)}>Use this cause</Button>}
        </li>))}</ol>
      {canAct && cs.length > 0 && !f.cause_used_at && !f.causes_dismissed_at && <Button size="small" appearance="subtle" disabled={dismiss.isPending} onClick={() => dismiss.mutate()}>Dismiss these causes</Button>}
      <p className="muted small">“Use this cause” sets it as the article's cause, marked <b>Cause suspected</b>. Change it to confirmed once you have checked it – the AI never confirms a cause.</p>
      <ErrorBar error={use.error ?? dismiss.error} />
    </div>
  );
}

function ProveButton({ id, index, onDone }: { id: number; index: number; onDone: () => void }) {
  const [inc, setInc] = useState("");
  const [open, setOpen] = useState(false);
  const prove = useMutation({ mutationFn: () => api.post(`/kb/articles/${id}/ai-fix-proven`, { index, incident_id: Number(inc.replace(/\D/g, "")) }),
    onSuccess: () => { setOpen(false); onDone(); } });
  if (!open) return <Button size="small" appearance="subtle" onClick={() => setOpen(true)}>Mark proven…</Button>;
  return (
    <span className="row">
      <Input size="small" placeholder="Incident #" value={inc} onChange={(_, d) => setInc(d.value)} style={{ width: 100 }} aria-label="Incident number" />
      <Button size="small" disabled={!inc.trim() || prove.isPending} onClick={() => prove.mutate()}>Proven</Button>
      <ErrorBar error={prove.error} />
    </span>
  );
}

export function BulkAiFix() {
  const qc = useQueryClient();
  const est = useQuery({ queryKey: ["kb-aifix-bulk-est"], queryFn: () => api.post<{ articles: number; will_ask: number; tokens: number; cost_usd: number; ai_enabled: boolean }>("/kb/ai-fix-bulk/estimate", { limit: 50, what: "any" }) });
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);
  useEffect(() => { if (job.data && ["succeeded", "failed"].includes(job.data.status)) ["kb-aifix-bulk-est", "kb-overview", "kb-articles", "kb-article"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })); }, [job.data?.status, qc]); // eslint-disable-line react-hooks/exhaustive-deps
  const run = useMutation({ mutationFn: () => api.post<{ job_id: number }>("/kb/ai-fix-bulk", { limit: 50, what: "any" }), onSuccess: (r) => setJobId(r.job_id) });
  const e = est.data;
  const running = !!job.data && !["succeeded", "failed"].includes(job.data.status);
  return (
    <div className="card">
      <div className="card-head"><h2>Suggest causes &amp; fixes for knowledge gaps</h2><Hint text="Asks the AI, in one call per article, for the likely root causes and a fix for every article without a cause or a fix and no suggestion yet. Each suggestion is advice for L2 on the article page; nothing reaches users." /></div>
      {e && <>
        <p className="small">{e.articles} article(s) without a cause or a fix. Next click asks for {e.will_ask} (max 50): ~{e.tokens} tokens, about {usd(e.cost_usd)}.</p>
        <Button appearance="primary" disabled={!e.ai_enabled || !e.will_ask || running || run.isPending} onClick={() => run.mutate()}>
          {e.ai_enabled ? `Suggest causes & fixes for ${e.will_ask} article(s)` : "AI model switched off"}</Button>
        <p className="muted small">Stops at today's AI share for L2 advice and continues next time.</p>
      </>}
      <JobStatus job={job.data} />
      {job.data?.status === "succeeded" && job.data.result && (() => {
        const r = job.data.result as { asked?: number; done?: number; failed?: unknown[]; cost_usd?: number; stopped?: string };
        return <p className="small">Asked {r.asked ?? 0} · suggested {r.done ?? 0} · failed {r.failed?.length ?? 0} · cost {usd(r.cost_usd ?? 0)}{r.stopped ? ` · stopped: ${r.stopped}` : ""}</p>;
      })()}
      <ErrorBar error={est.error ?? run.error} />
    </div>
  );
}
