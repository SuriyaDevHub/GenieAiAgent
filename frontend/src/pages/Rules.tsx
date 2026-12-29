import { useState } from "react";
import { PlainCheck, RewriteButton } from "./PlainText";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Combobox, Dropdown, Field, Input, Option, Radio, RadioGroup, Switch, Textarea } from "@fluentui/react-components";
import { useSearchParams } from "react-router-dom";
import { useCan } from "../api/auth";
import { api, Category } from "../api/client";
import { CATEGORY } from "./catalog";
import { Empty, ErrorBar, Hint, scrollOnce } from "./common";
import { Match, MatchEditor } from "./MatchEditor";
import { Versions } from "./Versions";

interface RuleData {
  description: string; category: Category; title: string; message: string; user_steps: string[]; rerun_safe: boolean;
  dependency: string; on_correlation: string; match: Match; action?: Action;
  meaning?: string; l2_notes?: string; access_needed?: string;
}
type Action = "answer" | "access" | "ai" | "warning";
interface Unexplained { type: string; full_type: string; count: number; bots: string[]; last_seen: string; example_incident: number }
interface RuleRow { id: string; position: number; active: boolean; version: number; updated_by: string; updated_at: string; data: RuleData; builtin?: boolean }
interface Rules {
  rules: RuleRow[]; systems: { id: string; name: string }[]; categories: Category[]; source: string;
  templates?: Record<string, { title: string; message: string; steps: string[] }>; common_exceptions?: { type: string; label: string }[];
}

const EMPTY: RuleData = { description: "", category: "ENVIRONMENT", title: "", message: "", user_steps: [], rerun_safe: false,
  dependency: "", on_correlation: "", match: { message_contains: [] }, action: "answer", meaning: "", l2_notes: "", access_needed: "" };

const ACTIONS: { value: Action; label: string; hint: string }[] = [
  { value: "answer", label: "Tell the user what to do", hint: "Plain steps the user can follow – or, for a fault in the bot, that Genie support is told" },
  { value: "access", label: "The user needs access – offer “Request access”", hint: "No access to a bot, task, business drive or application. The Genie team gets the request in Jira" },
  { value: "ai", label: "Let the AI answer, using the meaning above", hint: "It depends on the case. Costs AI tokens; the meaning makes the answer much better" },
  { value: "warning", label: "Expected by the developers – treat as a warning", hint: "No incident if the run finished; L2 sees it under Code findings" },
];
const ACTION_BADGE: Record<Action, { label: string; color: "brand" | "important" | "informative" | "subtle" }> = {
  answer: { label: "Tells the user", color: "brand" }, access: { label: "Request access", color: "important" },
  ai: { label: "AI answers with meaning", color: "informative" }, warning: { label: "Warning only", color: "subtle" },
};

/** The five plain choices for "It is…", plus the developers' "expected – treat as a warning". */
const KINDS: { value: string; label: string; hint: string }[] = [
  { value: "ENVIRONMENT", label: "Something on the user's PC", hint: "A file left open, Excel busy, disk full – the user can fix it" },
  { value: "DATA", label: "A problem in the user's input", hint: "A missing column, a wrong date, an empty sheet" },
  { value: "ACCESS", label: "A login or permission problem", hint: "Account locked, no access to a folder or system" },
  { value: "EXTERNAL_DEPENDENCY", label: "Another system is down or slow", hint: "ICON, a web service, the database" },
  { value: "BOT_DEFECT", label: "A fault in the bot", hint: "Needs a fix from the Genie team – the user cannot fix it" },
];
const ruleId = (title: string) => title.toUpperCase().replace(/[^A-Z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 60);

function summary(m: Match): string {
  const parts = [];
  if (m.exception_types?.length) parts.push(`type ${m.exception_types.join(" / ")}`);
  if (m.message_contains?.length) parts.push(`message has “${m.message_contains.join("” or “")}”`);
  if (m.message_regex) parts.push(`message ~ /${m.message_regex}/`);
  if (m.text_contains?.length) parts.push(`log has “${m.text_contains.join("” or “")}”`);
  if (m.text_regex) parts.push(`log ~ /${m.text_regex}/`);
  if (m.failure_type) parts.push(m.failure_type);
  if (m.bots?.length) parts.push(`bots: ${m.bots.join(", ")}`);
  if (m.tasks?.length) parts.push(`tasks: ${m.tasks.join(", ")}`);
  return parts.join(" · ");
}

export default function Rules() {
  const qc = useQueryClient();
  const canEdit = useCan("admin");
  const [params, setParams] = useSearchParams();
  const q = useQuery({ queryKey: ["rules-db"], queryFn: () => api.get<Rules>("/rules") });
  const [edit, setEdit] = useState<{ id: string; data: RuleData; active: boolean; isNew: boolean } | null>(null);
  const [filter, setFilter] = useState("");
  const fromIncident = params.get("from_incident");
  const draft = useQuery({ queryKey: ["rule-draft", fromIncident], enabled: !!fromIncident && !edit,
    queryFn: () => api.get<{ id: string; data: RuleData }>(`/rules/draft-from-incident/${fromIncident}`) });
  if (draft.data && !edit && fromIncident) {
    setEdit({ id: draft.data.id, data: { ...EMPTY, ...draft.data.data }, active: true, isNew: true });
    setParams({}, { replace: true });
  }
  const refresh = () => qc.invalidateQueries({ queryKey: ["rules-db"] });
  const save = useMutation({
    mutationFn: () => api.put(`/rules/${encodeURIComponent(edit!.id)}`, { data: edit!.data, active: edit!.active }),
    onSuccess: () => { setEdit(null); refresh(); } });
  const toggle = useMutation({ mutationFn: (r: RuleRow) => api.post(`/rules/${encodeURIComponent(r.id)}/active`, { active: !r.active }), onSuccess: refresh });
  const move = useMutation({
    mutationFn: ({ id, dir }: { id: string; dir: -1 | 1 }) => {
      const ids = (q.data?.rules ?? []).map((r) => r.id);
      const i = ids.indexOf(id), j = i + dir;
      if (j < 0 || j >= ids.length) return Promise.resolve({});
      [ids[i], ids[j]] = [ids[j], ids[i]];
      return api.post("/rules/reorder", { ids });
    }, onSuccess: refresh });
  const rows = (q.data?.rules ?? []).filter((r) => !filter || `${r.id} ${r.data.title} ${r.data.description}`.toLowerCase().includes(filter.toLowerCase()));
  const setD = (k: keyof RuleData, v: unknown) => setEdit((e) => {
    if (!e) return e;
    const next = { ...e, data: { ...e.data, [k]: v } };
    if (k === "title" && e.isNew && (e.id === "" || e.id === ruleId(e.data.title))) next.id = ruleId(String(v));
    return next;
  });
  const setMatch = (k: keyof Match, v: unknown) => setEdit((e) => e && { ...e, data: { ...e.data, match: { ...e.data.match, [k]: v } } });
  const action: Action = (edit?.data.action as Action) ?? "answer";
  const isWarning = action === "warning";
  const kind = edit?.data.category ?? "ENVIRONMENT";
  const setAction = (a: Action) => setEdit((e) => e && { ...e, data: { ...e.data, action: a,
    category: a === "access" ? "ACCESS" : a === "warning" ? "BOT_DEFECT" : a === "ai" && e.data.category === "ACCESS" ? "UNKNOWN" : e.data.category } });
  const unexplained = useQuery({ queryKey: ["known-unexplained"], queryFn: () => api.get<{ items: Unexplained[] }>("/known-errors/unexplained"), enabled: canEdit });
  const unused = useQuery({ queryKey: ["known-unused"], queryFn: () => api.get<{ items: { id: string; title: string; action: string }[] }>("/known-errors/unused"), enabled: canEdit });
  const newFor = (u: Unexplained) => setEdit({ id: ruleId(u.type), active: true, isNew: true,
    data: { ...EMPTY, description: `Seen ${u.count}× in ${u.bots.join(", ")}`, match: { exception_types: [u.type], message_contains: [] }, action: "ai" } });
  const setKind = (k: string) => setEdit((e) => {
    if (!e) return e;
    const tpl = q.data?.templates?.[k];
    const untouched = !e.data.message || Object.values(q.data?.templates ?? {}).some((t) => t.message === e.data.message);
    return { ...e, data: { ...e.data, action: "answer", category: k as Category,
      ...(untouched && tpl ? { message: tpl.message, user_steps: tpl.steps, title: e.data.title || tpl.title } : {}) } };
  });

  return (
    <>
      <div className="card">
        <div className="card-head">
          <h2>Known errors <Hint text="One card per error: when the log shows it, what it means, and what happens. Checked in this order after outages, known issues and approved answers; the first match wins. A card that tells the user answers without AI cost. The meaning is also given to the AI." /></h2>
          <div className="row">
            <Input placeholder="Filter cards" value={filter} onChange={(_, d) => setFilter(d.value)} />
            {canEdit && <Button appearance="primary" onClick={() => setEdit({ id: "", data: { ...EMPTY, ...(q.data?.templates?.ENVIRONMENT ? { message: q.data.templates.ENVIRONMENT.message, user_steps: q.data.templates.ENVIRONMENT.steps } : {}) }, active: true, isNew: true })}>New card</Button>}
          </div>
        </div>
        <p className="muted">Changes apply to the next failed run straight away – no restart. Every save is kept as a version you can go back to.
          The old exception glossary is part of these cards now (“What it means”).
          {q.data?.source === "yaml" && <b> The database could not be read – showing config/rules.yaml.</b>}</p>
        <ErrorBar error={q.error || toggle.error || move.error} />
        {rows.length === 0 && !q.isLoading && <Empty title="No rules yet">Create one, or open an incident and choose “Make a rule from this”.</Empty>}
        <div className="table-wrap"><table className="t">
          <thead><tr><th>#</th><th>When the log shows</th><th>What it means</th><th>What happens</th><th>On</th><th /></tr></thead>
          <tbody>{rows.map((r, n) => (
            <tr key={r.id} className={r.active ? "" : "off"}>
              <td className="n">{n + 1}</td>
              <td><b>{r.data.title || r.id}</b>{r.builtin && <> <Badge appearance="outline" size="small">Built-in</Badge></>}
                <div className="muted small">{summary(r.data.match)}</div></td>
              <td className="small">{r.data.meaning || <span className="muted">{r.data.description || "–"}</span>}</td>
              <td><Badge color={ACTION_BADGE[(r.data.action as Action) ?? "answer"].color} appearance="tint">{ACTION_BADGE[(r.data.action as Action) ?? "answer"].label}</Badge>
                {(r.data.action ?? "answer") === "answer" && <div className="muted small">{CATEGORY[r.data.category]?.label ?? r.data.category}</div>}
                {r.data.action === "access" && <div className="muted small">{r.data.access_needed}</div>}
                {r.data.dependency && <div className="muted small">outage of {r.data.dependency}</div>}</td>
              <td>{canEdit ? <Switch checked={r.active} onChange={() => toggle.mutate(r)} aria-label={`Rule ${r.id} on`} /> : r.active ? "on" : "off"}</td>
              <td className="actions">
                {canEdit && !filter && <><Button size="small" appearance="subtle" onClick={() => move.mutate({ id: r.id, dir: -1 })} aria-label="Move up">↑</Button>
                  <Button size="small" appearance="subtle" onClick={() => move.mutate({ id: r.id, dir: 1 })} aria-label="Move down">↓</Button></>}
                <Button size="small" onClick={() => setEdit({ id: r.id, data: { ...EMPTY, ...r.data }, active: r.active, isNew: false })}>{canEdit ? "Edit" : "View"}</Button>
              </td>
            </tr>
          ))}</tbody>
        </table></div>
      </div>

      {edit && (
        <div className="card editor" ref={scrollOnce}>
          <div className="card-head"><h2>{edit.isNew ? "New card" : `Card ${edit.id}`}</h2>
            <Button appearance="subtle" onClick={() => setEdit(null)}>Close</Button></div>
          {canEdit && <AiDraft etype={(edit.data.match.exception_types ?? [])[0] ?? ""}
            onDraft={(d) => setEdit((e) => e && { ...e, data: { ...e.data, ...d, match: { ...e.data.match, ...(d.match ?? {}) } } })} />}
          <h3>1 · When the log shows…</h3>
          <div className="grid2">
            <Field label="Error type" hint="Pick a common one or type the exception name from the log">
              <Combobox freeform value={(edit.data.match.exception_types ?? [])[0] ?? ""} disabled={!canEdit}
                onOptionSelect={(_, d) => setMatch("exception_types", d.optionValue ? [d.optionValue] : [])}
                onChange={(e) => setMatch("exception_types", e.target.value.trim() ? [e.target.value.trim()] : [])}>
                {(unexplained.data?.items ?? []).map((x) => <Option key={`seen-${x.type}`} value={x.type} text={x.type}>{x.type} – seen {x.count}× in your logs</Option>)}
                {(q.data?.common_exceptions ?? []).map((x) => <Option key={x.type} value={x.type} text={x.type}>{x.type} – {x.label}</Option>)}
              </Combobox></Field>
            <Field label="…and the message contains (optional)" hint="Words from the error line, e.g. “being used by another process”">
              <Input value={(edit.data.match.message_contains ?? []).join(" | ")} disabled={!canEdit} placeholder="text | other text"
                onChange={(_, d) => setMatch("message_contains", d.value.split("|").map((x) => x.trim()).filter(Boolean))} /></Field>
          </div>
          <h3>2 · What it means</h3>
          <Field hint="One line for L2 and the AI, e.g. “The bot could not find the trade in ICON – usually the trade is not booked yet”">
            <Textarea rows={2} value={edit.data.meaning ?? ""} disabled={!canEdit} onChange={(_, d) => setD("meaning", d.value)} /></Field>
          <h3>3 · What happens</h3>
          <RadioGroup value={action} disabled={!canEdit} onChange={(_, d) => setAction(d.value as Action)}>
            {ACTIONS.map((k) => <Radio key={k.value} value={k.value} label={<span><b>{k.label}</b> <span className="muted">– {k.hint}</span></span>} />)}
          </RadioGroup>
          {action === "answer" && <Field label="Whose problem is it?" style={{ marginTop: 8 }}>
            <Dropdown value={KINDS.find((k) => k.value === kind)?.label ?? kind} selectedOptions={[kind]} disabled={!canEdit}
              onOptionSelect={(_, d) => d.optionValue && setKind(d.optionValue)}>
              {KINDS.map((k) => <Option key={k.value} value={k.value} text={k.label}>{k.label} – {k.hint}</Option>)}
            </Dropdown></Field>}
          {action === "access" && <Field label="Which access is needed" required style={{ marginTop: 8 }}
            hint="Shown to the user and put in the Jira request, e.g. “IM bot – MF Task”, “the Ops business drive”">
            <Input value={edit.data.access_needed ?? ""} disabled={!canEdit} onChange={(_, d) => setD("access_needed", d.value)} /></Field>}
          {action === "ai" ? (
            <p className="muted">The AI writes the user's answer each time, using the meaning above. Users get rules, past tickets and the AI as usual.</p>
          ) : isWarning ? (
            <p className="muted">When a run that <b>finished</b> logs only this error, Genie Pulse records it as a code warning for L2 and
              does not create an incident or tell the user anything. If the bot stopped, it is still an incident.</p>
          ) : (<>
            <h4>{action === "access" ? "Tell the user (optional – a standard access text is used when empty)" : "Tell the user"}</h4>
            <div className="grid2">
              <Field label="Title"><Input value={edit.data.title} disabled={!canEdit} onChange={(_, d) => setD("title", d.value)} /></Field>
              <span />
              <Field label="Message"><Textarea rows={3} value={edit.data.message} disabled={!canEdit} onChange={(_, d) => setD("message", d.value)} /></Field>
              <Field label="Steps for the user (one per line, max 3)">
                <Textarea rows={3} value={edit.data.user_steps.join("\n")} disabled={!canEdit}
                  onChange={(_, d) => setD("user_steps", d.value.split("\n").filter((x) => x.trim()))} /></Field>
              <PlainCheck message={`${edit.data.title}. ${edit.data.message}`} steps={edit.data.user_steps} />
              {canEdit && <RewriteButton text={[edit.data.message, ...edit.data.user_steps].join("\n")} category={edit.data.category}
                refKey={`rule:${edit.id || "new"}`} onResult={(m, st) => { setD("message", m); setD("user_steps", st); }} />}
            </div>
          </>)}
          {(isWarning || action === "ai") && <Field label="Name for this card"><Input value={edit.data.title} disabled={!canEdit} onChange={(_, d) => setD("title", d.value)} /></Field>}

          <h3>4 · What L2 does (optional, never shown to users)</h3>
          <Textarea rows={2} value={edit.data.l2_notes ?? ""} disabled={!canEdit} onChange={(_, d) => setD("l2_notes", d.value)}
            placeholder="e.g. Check the trade in ICON; if it is booked, the bot's search filter is wrong – raise a code finding" style={{ width: "100%" }} />
          <details className="advanced" style={{ marginTop: 12 }}>
            <summary>Advanced (optional)</summary>
            <div className="grid2">
              <Field label="Card ID" hint={edit.isNew ? "Made from the title – change it if you like" : "Cannot be changed"}>
                <Input value={edit.id} disabled={!edit.isNew || !canEdit} onChange={(_, d) => setEdit({ ...edit, id: d.value.replace(/\s/g, "_").toUpperCase() })} /></Field>
              <Field label="Internal description (L2 only)"><Input value={edit.data.description} disabled={!canEdit} onChange={(_, d) => setD("description", d.value)} /></Field>
            </div>
            <h4>All conditions</h4>
            <MatchEditor value={edit.data.match} onChange={(m) => setD("match", m)} readOnly={!canEdit} />
            {!isWarning && <div className="row">
              <Checkbox label="Safe to rerun automatically (nothing is created twice)" checked={edit.data.rerun_safe} disabled={!canEdit}
                onChange={(_, d) => setD("rerun_safe", !!d.checked)} />
              <Field label="Points at a system (for outage detection)" orientation="horizontal">
                <Dropdown value={edit.data.dependency || "none"} selectedOptions={[edit.data.dependency]} disabled={!canEdit}
                  onOptionSelect={(_, d) => setD("dependency", d.optionValue ?? "")}>
                  <Option value="">none</Option>
                  {(q.data?.systems ?? []).map((x) => <Option key={x.id} value={x.id}>{x.name}</Option>)}
                </Dropdown></Field>
              <Checkbox label="Several users at once = outage of that system" checked={edit.data.on_correlation === "EXTERNAL_DEPENDENCY"}
                disabled={!canEdit || !edit.data.dependency} onChange={(_, d) => setD("on_correlation", d.checked ? "EXTERNAL_DEPENDENCY" : "")} />
            </div>}
          </details>
          <ErrorBar error={save.error} />
          {canEdit && <div className="row" style={{ marginTop: 12 }}>
            <Switch label={edit.active ? "Card is on" : "Card is off"} checked={edit.active} onChange={(_, d) => setEdit({ ...edit, active: d.checked })} />
            <Button appearance="primary" disabled={!edit.id || save.isPending} onClick={() => save.mutate()}>Save – applies immediately</Button>
          </div>}
          {!edit.isNew && <Versions kind="rules" id={edit.id} canRestore={canEdit} onRestored={() => { setEdit(null); refresh(); }} />}
        </div>
      )}
      {canEdit && <SeenLists items={unexplained.data?.items ?? []} unused={unused.data?.items ?? []} onCreate={newFor}
        onOpen={(id) => { const r = q.data?.rules.find((x) => x.id === id); if (r) setEdit({ id: r.id, data: { ...EMPTY, ...r.data }, active: r.active, isNew: false }); }} />}
      <ExportImport />
    </>
  );
}

function ExportImport() {
  const canImport = useCan("manager");
  const qc = useQueryClient();
  const [doc, setDoc] = useState<unknown>(null);
  const exp = useMutation({ mutationFn: () => api.get<unknown>("/rules-export"), onSuccess: (d) => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(d, null, 1)], { type: "application/json" }));
    const a = document.createElement("a"); a.href = url; a.download = "genie-rules-and-systems.json"; a.click(); URL.revokeObjectURL(url);
  } });
  const imp = useMutation({ mutationFn: (apply: boolean) => api.post<{ applied: boolean; changes: { kind: string; id: string; change: string }[] }>("/rules-import", { doc, apply }),
    onSuccess: (r) => { if (r.applied) { setDoc(null); qc.invalidateQueries({ queryKey: ["rules-db"] }); qc.invalidateQueries({ queryKey: ["systems"] }); } } });
  return (
    <div className="card">
      <div className="card-head"><h2>Move rules between environments <Hint text="Export from UAT once rules are tested, import in PROD. Import shows the differences first." /></h2></div>
      <div className="row">
        <Button onClick={() => exp.mutate()}>Export rules &amp; systems</Button>
        {canImport && <input type="file" accept="application/json" aria-label="Import file"
          onChange={async (e) => { const f = e.target.files?.[0]; if (f) { setDoc(JSON.parse(await f.text())); imp.reset(); } }} />}
        {canImport && !!doc && <Button onClick={() => imp.mutate(false)}>Show differences</Button>}
        {canImport && imp.data && !imp.data.applied && imp.data.changes.length > 0 &&
          <Button appearance="primary" onClick={() => imp.mutate(true)}>Apply {imp.data.changes.length} changes</Button>}
      </div>
      <ErrorBar error={exp.error || imp.error} />
      {imp.data && <p className="muted">{imp.data.applied ? "Applied: " : "Would change: "}
        {imp.data.changes.length ? imp.data.changes.map((c) => `${c.kind} ${c.id} (${c.change})`).join(", ") : "nothing – already the same"}</p>}
    </div>
  );
}

function SeenLists({ items, unused, onCreate, onOpen }: { items: Unexplained[]; unused: { id: string; title: string }[];
  onCreate: (u: Unexplained) => void; onOpen: (id: string) => void }) {
  return (
    <div className="grid2">
      <div className="card">
        <div className="card-head"><h3 style={{ margin: 0 }}>Seen in logs but not explained ({items.length})</h3>
          <Hint text="Error types from real failures (last 90 days) that no card names – most frequent first. Simulated runs are left out." /></div>
        {!items.length ? <p className="muted small">Every error seen in the last 90 days has a card.</p> :
          <table className="t small"><tbody>{items.slice(0, 12).map((u) => (
            <tr key={u.type}><td className="mono">{u.type}</td><td>{u.count}×</td><td className="muted">{u.bots.join(", ")}</td>
              <td><Button size="small" onClick={() => onCreate(u)}>Create card</Button></td></tr>))}</tbody></table>}
      </div>
      <div className="card">
        <div className="card-head"><h3 style={{ margin: 0 }}>Not needed in 90 days ({unused.length})</h3>
          <Hint text="Cards that tell the user or offer access but answered no failure in 90 days. Switch them off if they are no longer useful – built-in .NET cards can stay." /></div>
        {!unused.length ? <p className="muted small">Every card answered something recently.</p> :
          <details><summary className="small">Show</summary><ul className="small">{unused.slice(0, 40).map((u) => (
            <li key={u.id}><button className="linklike" onClick={() => onOpen(u.id)}>{u.title}</button></li>))}</ul></details>}
      </div>
    </div>
  );
}

/** Draft the card with the AI on click (cost first); nothing is saved until L2 saves. */
function AiDraft({ etype, onDraft }: { etype: string; onDraft: (d: Partial<RuleData>) => void }) {
  const [open, setOpen] = useState(false);
  const est = useQuery({ queryKey: ["card-ai-est", etype], enabled: open && etype.length > 1,
    queryFn: () => api.post<{ tokens: number; cost_usd: number; ai_enabled: boolean }>("/known-errors/ai-draft/estimate", { exception_type: etype }) });
  const run = useMutation({ mutationFn: () => api.post<{ data: RuleData }>("/known-errors/ai-draft", { exception_type: etype }), onSuccess: (r) => onDraft(r.data) });
  if (!etype) return null;
  if (!open) return <Button size="small" onClick={() => setOpen(true)}>Draft this card with AI…</Button>;
  const e = est.data;
  return (
    <div className="row wrap">
      {e && <Button size="small" appearance="primary" disabled={!e.ai_enabled || run.isPending} onClick={() => run.mutate()}>
        {e.ai_enabled ? `Draft with AI · ~${e.tokens} tokens · $${e.cost_usd.toFixed(4)}` : "AI model switched off"}</Button>}
      <span className="muted small">Uses masked examples of {etype} from your logs. Fills the form – check it, then Save.</span>
      {run.isSuccess && <Badge appearance="tint" color="warning">AI draft – not verified</Badge>}
      <ErrorBar error={est.error ?? run.error} />
    </div>
  );
}
