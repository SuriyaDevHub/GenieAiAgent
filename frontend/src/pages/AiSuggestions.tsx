import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Field, Input, Tab, TabList, Textarea } from "@fluentui/react-components";
import { Link } from "react-router-dom";
import { api, Category } from "../api/client";
import { CATEGORY } from "./catalog";
import { Empty, ErrorBar, Hint } from "./common";
import { Match, MatchEditor } from "./MatchEditor";

interface Answer { category: Category; title: string; message: string; user_steps: string[]; technical_summary: string }
interface Suggestion {
  id: number; signature: string; incident_id: number; bot: string; task: string; exception_type: string; error_message: string;
  answer: Answer; rule_id: string; rule: { match: Match; [k: string]: unknown }; kb_doc_id: number | null;
  kb: { jira_key: string; tier: string; root_cause: string; resolution: string; review_status: string } | null;
  proven_count: number; incident_ids: number[]; status: string; decided_by: string; decided_at: string | null; note: string; created_at: string;
}
interface Listing { items: Suggestion[]; counts: Record<string, number>; reused_answers: number }

const when = (t: string | null) => (t ? new Date(t).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false }) : "");

export default function AiSuggestions() {
  const [status, setStatus] = useState("pending");
  const q = useQuery({ queryKey: ["ai-suggestions", status], queryFn: () => api.get<Listing>(`/ai-suggestions?status=${status}`) });
  const c = q.data?.counts ?? {};
  return (
    <>
      <div className="explain card">
        <p><b>How the service learns.</b> When a user's rerun succeeds after an AI answer, that answer is proven once.
          It appears here as a <b>KB entry</b> (unverified, only L2 sees it) and a <b>rule draft</b>.
          One click makes it permanent: next time the same error is answered instantly by the rule – no AI cost, same answer for everyone.
          Nothing here goes live until you approve it.</p>
        <p className="muted">Meanwhile the same error is already answered again from the earlier AI answer at no cost
          ({q.data?.reused_answers ?? 0} so far), still marked “not verified”.</p>
      </div>
      <TabList selectedValue={status} onTabSelect={(_, d) => setStatus(String(d.value))}>
        <Tab value="pending">To approve ({c.pending ?? 0})</Tab>
        <Tab value="approved">Approved ({c.approved ?? 0})</Tab>
        <Tab value="rejected">Rejected ({c.rejected ?? 0})</Tab>
      </TabList>
      <ErrorBar error={q.error} />
      {q.data && !q.data.items.length && (
        <Empty title={status === "pending" ? "Nothing to approve" : "None yet"}>
          {status === "pending" ? "Suggestions appear when a rerun succeeds after an AI answer." : ""}
        </Empty>
      )}
      <div className="sugg-list">{q.data?.items.map((s) => <SuggestionCard key={s.id} s={s} />)}</div>
    </>
  );
}

function SuggestionCard({ s }: { s: Suggestion }) {
  const qc = useQueryClient();
  const [makeRule, setMakeRule] = useState(true);
  const [addKb, setAddKb] = useState(!!s.kb_doc_id);
  const [ruleId, setRuleId] = useState(s.rule_id);
  const [match, setMatch] = useState<Match>(s.rule.match);
  const [fix, setFix] = useState(s.kb?.resolution ?? "");
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const done = () => { qc.invalidateQueries({ queryKey: ["ai-suggestions"] }); qc.invalidateQueries({ queryKey: ["console-summary"] }); };
  const approve = useMutation({
    mutationFn: () => api.post(`/ai-suggestions/${s.id}/approve`, { make_rule: makeRule, add_kb: addKb, rule_id: ruleId,
      rule: { ...s.rule, match }, resolution: addKb && s.kb && fix !== s.kb.resolution ? fix : undefined, note }),
    onSuccess: done });
  const reject = useMutation({ mutationFn: () => api.post(`/ai-suggestions/${s.id}/reject`, { note }), onSuccess: done });
  const cat = CATEGORY[s.answer.category] ?? CATEGORY.UNKNOWN;
  const pending = s.status === "pending";
  return (
    <div className="card sugg">
      <div className="card-head">
        <h2>{s.answer.title || s.exception_type}</h2>
        <span className="chips">
          <Badge color={cat.color}>{cat.label}</Badge>
          <Badge appearance="tint" color="success">worked {s.proven_count}×</Badge>
          {!pending && <Badge appearance="outline">{s.status} by {s.decided_by} · {when(s.decided_at)}</Badge>}
        </span>
      </div>
      <div className="muted small">{s.bot}{s.task ? ` – ${s.task}` : ""} · <span className="mono">{s.exception_type}</span> ·
        first proven by <Link to={`/incidents/${s.incident_id}`}>incident #{s.incident_id}</Link>
        {s.incident_ids.length > 1 && <> and {s.incident_ids.length - 1} more</>}</div>
      <p className="mono small sugg-err">{s.error_message}</p>
      <div className="sugg-grid">
        <section>
          <h3>What users were told <Hint text="The AI's answer, exactly as the user got it. A rerun after it succeeded." /></h3>
          <p>{s.answer.message}</p>
          {!!s.answer.user_steps.length && <ol className="advice">{s.answer.user_steps.map((x, i) => <li key={i}>{x}</li>)}</ol>}
          {s.answer.technical_summary && <p className="muted small">{s.answer.technical_summary}</p>}
        </section>
        {pending && (
          <section>
            <h3>Make it permanent</h3>
            <Checkbox checked={makeRule} onChange={(_, d) => setMakeRule(!!d.checked)}
              label={<>Known-error rule <span className="mono">{ruleId}</span> <Hint text="Answers this error instantly from now on, for every user, without the AI. You can change it later under Runbooks → Known-error rules." /></>} />
            <Checkbox checked={addKb} disabled={!s.kb_doc_id} onChange={(_, d) => setAddKb(!!d.checked)}
              label={<>KB entry <span className="mono">{s.kb?.jira_key ?? "–"}</span> as verified (Tier A) <Hint text="Helps with similar – not only identical – errors. It is used in search after the next index build (Knowledge base → 3)." /></>} />
            <Button appearance="transparent" size="small" onClick={() => setOpen(!open)}>{open ? "Hide details" : "Check or edit before approving"}</Button>
            {open && (
              <div className="sugg-edit">
                {makeRule && <><Field label="Rule ID"><Input value={ruleId} onChange={(_, d) => setRuleId(d.value)} /></Field>
                  <MatchEditor value={match} onChange={setMatch} /></>}
                {addKb && s.kb && <Field label="Fix in the KB entry"><Textarea rows={4} value={fix} onChange={(_, d) => setFix(d.value)} /></Field>}
              </div>
            )}
            <Field label="Note (optional)"><Input value={note} onChange={(_, d) => setNote(d.value)} /></Field>
            <ErrorBar error={approve.error ?? reject.error} />
            <div className="row">
              <Button appearance="primary" disabled={approve.isPending || (!makeRule && !addKb)} onClick={() => approve.mutate()}>Approve</Button>
              <Button disabled={reject.isPending} onClick={() => reject.mutate()}>Reject – the AI answer was not right</Button>
            </div>
          </section>
        )}
        {!pending && s.note && <section><h3>Note</h3><p>{s.note}</p></section>}
      </div>
    </div>
  );
}
