import { useState } from "react";
import { PlainCheck, RewriteButton } from "./PlainText";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Dropdown, Field, Input, Option, Switch, Textarea } from "@fluentui/react-components";
import { useSearchParams } from "react-router-dom";
import { useCan } from "../api/auth";
import { api, Category } from "../api/client";
import { CATEGORY } from "./catalog";
import { Empty, ErrorBar, Hint, scrollOnce } from "./common";
import { Match, MatchEditor } from "./MatchEditor";
import { Versions } from "./Versions";

interface RuleData {
  description: string; category: Category; title: string; message: string; user_steps: string[]; rerun_safe: boolean;
  dependency: string; on_correlation: string; match: Match;
}
interface RuleRow { id: string; position: number; active: boolean; version: number; updated_by: string; updated_at: string; data: RuleData }
interface Rules { rules: RuleRow[]; systems: { id: string; name: string }[]; categories: Category[]; source: string }

const EMPTY: RuleData = { description: "", category: "ENVIRONMENT", title: "", message: "", user_steps: [], rerun_safe: false,
  dependency: "", on_correlation: "", match: { message_contains: [] } };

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
  const setD = (k: keyof RuleData, v: unknown) => setEdit((e) => e && { ...e, data: { ...e.data, [k]: v } });

  return (
    <>
      <div className="card">
        <div className="card-head">
          <h2>Known-error rules <Hint text="Checked in this order after outages, known issues and approved answers; the first match wins. A matched rule answers without AI cost." /></h2>
          <div className="row">
            <Input placeholder="Filter rules" value={filter} onChange={(_, d) => setFilter(d.value)} />
            {canEdit && <Button appearance="primary" onClick={() => setEdit({ id: "", data: EMPTY, active: true, isNew: true })}>New rule</Button>}
          </div>
        </div>
        <p className="muted">Changes apply to the next failed run straight away – no restart. Every save is kept as a version you can go back to.
          {q.data?.source === "yaml" && <b> The database could not be read – showing config/rules.yaml.</b>}</p>
        <ErrorBar error={q.error || toggle.error || move.error} />
        {rows.length === 0 && !q.isLoading && <Empty title="No rules yet">Create one, or open an incident and choose “Make a rule from this”.</Empty>}
        <table className="t">
          <thead><tr><th>#</th><th>Rule</th><th>Answers with</th><th>When</th><th>Auto-rerun</th><th>On</th><th /></tr></thead>
          <tbody>{rows.map((r, n) => (
            <tr key={r.id} className={r.active ? "" : "off"}>
              <td className="n">{n + 1}</td>
              <td><b>{r.data.title || r.id}</b><div className="muted mono">{r.id} · v{r.version} · {r.updated_by}</div></td>
              <td><Badge color={CATEGORY[r.data.category]?.color}>{CATEGORY[r.data.category]?.label ?? r.data.category}</Badge>
                {r.data.dependency && <div className="muted">outage of {r.data.dependency}</div>}</td>
              <td className="muted">{summary(r.data.match)}</td>
              <td>{r.data.rerun_safe ? "safe" : "no"}</td>
              <td>{canEdit ? <Switch checked={r.active} onChange={() => toggle.mutate(r)} aria-label={`Rule ${r.id} on`} /> : r.active ? "on" : "off"}</td>
              <td className="actions">
                {canEdit && !filter && <><Button size="small" appearance="subtle" onClick={() => move.mutate({ id: r.id, dir: -1 })} aria-label="Move up">↑</Button>
                  <Button size="small" appearance="subtle" onClick={() => move.mutate({ id: r.id, dir: 1 })} aria-label="Move down">↓</Button></>}
                <Button size="small" onClick={() => setEdit({ id: r.id, data: { ...EMPTY, ...r.data }, active: r.active, isNew: false })}>{canEdit ? "Edit" : "View"}</Button>
              </td>
            </tr>
          ))}</tbody>
        </table>
      </div>

      {edit && (
        <div className="card editor" ref={scrollOnce}>
          <div className="card-head"><h2>{edit.isNew ? "New rule" : `Rule ${edit.id}`}</h2>
            <Button appearance="subtle" onClick={() => setEdit(null)}>Close</Button></div>
          <div className="grid2">
            <Field label="Rule ID" hint="Letters, digits, _ - . (cannot be changed later)">
              <Input value={edit.id} disabled={!edit.isNew || !canEdit} onChange={(_, d) => setEdit({ ...edit, id: d.value.replace(/\s/g, "_").toUpperCase() })} /></Field>
            <Field label="What kind of problem is it">
              <Dropdown value={CATEGORY[edit.data.category]?.label} selectedOptions={[edit.data.category]} disabled={!canEdit}
                onOptionSelect={(_, d) => setD("category", d.optionValue)}>
                {(q.data?.categories ?? []).map((c) => <Option key={c} value={c}>{CATEGORY[c]?.label ?? c}</Option>)}
              </Dropdown></Field>
          </div>
          <h3>1 · When does it apply</h3>
          <MatchEditor value={edit.data.match} onChange={(m) => setD("match", m)} readOnly={!canEdit} />
          <h3>2 · What the user is told</h3>
          <div className="grid2">
            <Field label="Title"><Input value={edit.data.title} disabled={!canEdit} onChange={(_, d) => setD("title", d.value)} /></Field>
            <Field label="Internal description (L2 only)"><Input value={edit.data.description} disabled={!canEdit} onChange={(_, d) => setD("description", d.value)} /></Field>
            <Field label="Message"><Textarea rows={3} value={edit.data.message} disabled={!canEdit} onChange={(_, d) => setD("message", d.value)} /></Field>
            <Field label="Steps for the user (one per line, max 5)">
              <Textarea rows={3} value={edit.data.user_steps.join("\n")} disabled={!canEdit}
                onChange={(_, d) => setD("user_steps", d.value.split("\n").filter((x) => x.trim()))} /></Field>
            <PlainCheck message={`${edit.data.title}. ${edit.data.message}`} steps={edit.data.user_steps} />
            {canEdit && <RewriteButton text={[edit.data.message, ...edit.data.user_steps].join("\n")} category={edit.data.category}
              refKey={`rule:${edit.id || "new"}`} onResult={(m, st) => { setD("message", m); setD("user_steps", st); }} />}
          </div>
          <h3>3 · What happens next</h3>
          <div className="row">
            <Checkbox label="Safe to rerun automatically (nothing is created twice)" checked={edit.data.rerun_safe} disabled={!canEdit}
              onChange={(_, d) => setD("rerun_safe", !!d.checked)} />
            <Field label="Points at a system (for outage detection)" orientation="horizontal">
              <Dropdown value={edit.data.dependency || "none"} selectedOptions={[edit.data.dependency]} disabled={!canEdit}
                onOptionSelect={(_, d) => setD("dependency", d.optionValue ?? "")}>
                <Option value="">none</Option>
                {(q.data?.systems ?? []).map((s) => <Option key={s.id} value={s.id}>{s.name}</Option>)}
              </Dropdown></Field>
            <Checkbox label="Several users at once = outage of that system" checked={edit.data.on_correlation === "EXTERNAL_DEPENDENCY"}
              disabled={!canEdit || !edit.data.dependency} onChange={(_, d) => setD("on_correlation", d.checked ? "EXTERNAL_DEPENDENCY" : "")} />
          </div>
          <ErrorBar error={save.error} />
          {canEdit && <div className="row" style={{ marginTop: 12 }}>
            <Switch label={edit.active ? "Rule is on" : "Rule is off"} checked={edit.active} onChange={(_, d) => setEdit({ ...edit, active: d.checked })} />
            <Button appearance="primary" disabled={!edit.id || save.isPending} onClick={() => save.mutate()}>Save – applies immediately</Button>
          </div>}
          {!edit.isNew && <Versions kind="rules" id={edit.id} canRestore={canEdit} onRestored={() => { setEdit(null); refresh(); }} />}
        </div>
      )}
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
