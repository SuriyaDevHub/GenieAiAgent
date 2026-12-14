import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Dropdown, Field, Input, Option, Switch, Textarea } from "@fluentui/react-components";
import { api, Category } from "../api/client";
import { CATEGORY } from "./catalog";
import { Empty, ErrorBar, Hint, scrollOnce } from "./common";

interface Entry { id: number; name: string; meaning: string; usual_fix: string; category: string; active: boolean; used_count: number; updated_by: string; updated_at: string }
type Draft = { id: number | null; name: string; meaning: string; usual_fix: string; category: string; active: boolean };
const NEW: Draft = { id: null, name: "", meaning: "", usual_fix: "", category: "", active: true };

export default function Glossary() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["glossary"], queryFn: () => api.get<{ items: Entry[] }>("/glossary") });
  const [edit, setEdit] = useState<Draft | null>(null);
  const [filter, setFilter] = useState("");
  const refresh = () => qc.invalidateQueries({ queryKey: ["glossary"] });
  const save = useMutation({
    mutationFn: (d: Draft) => (d.id ? api.put(`/glossary/${d.id}`, d) : api.post("/glossary", d)),
    onSuccess: () => { setEdit(null); refresh(); } });
  const del = useMutation({ mutationFn: (id: number) => api.del(`/glossary/${id}`), onSuccess: () => { setEdit(null); refresh(); } });
  const items = (q.data?.items ?? []).filter((e) => !filter || `${e.name} ${e.meaning}`.toLowerCase().includes(filter.toLowerCase()));
  return (
    <>
      <div className="explain card">
        <p><b>Teach the AI the bot's own exceptions.</b> The AI knows standard .NET errors, but not the Genie team's own
          exception types. Add each one with a single line on what it means. When a failed run shows that exception, only the
          matching lines are given to the AI with the log – a few tokens, and a much better answer.</p>
        <p className="muted">No personal data: entries containing names, IDs or e-mail addresses are refused.</p>
      </div>
      <div className="card">
        <div className="card-head">
          <h2>Exception glossary ({q.data?.items.length ?? 0})</h2>
          <span className="chips"><Input placeholder="Filter" value={filter} onChange={(_, d) => setFilter(d.value)} />
            <Button appearance="primary" onClick={() => setEdit({ ...NEW })}>Add exception</Button></span>
        </div>
        <ErrorBar error={q.error ?? del.error} />
        {q.data && !q.data.items.length && <Empty title="No entries yet">Start with the 5–10 exceptions the bot throws most often.</Empty>}
        {!!items.length && (
          <table className="t">
            <thead><tr><th>Exception type</th><th>Meaning</th><th>Usual fix</th><th>Usually</th><th>Used <Hint text="How often this entry was given to the AI." /></th><th></th></tr></thead>
            <tbody>{items.map((e) => (
              <tr key={e.id} className={e.active ? "" : "muted"}>
                <td className="mono">{e.name}{!e.active && <> <Badge appearance="outline">off</Badge></>}</td>
                <td>{e.meaning}</td><td>{e.usual_fix || <span className="muted">–</span>}</td>
                <td>{e.category ? <Badge color={CATEGORY[e.category as Category]?.color}>{CATEGORY[e.category as Category]?.label}</Badge> : <span className="muted">–</span>}</td>
                <td>{e.used_count}</td>
                <td className="actions"><Button size="small" onClick={() => setEdit({ id: e.id, name: e.name, meaning: e.meaning, usual_fix: e.usual_fix, category: e.category, active: e.active })}>Edit</Button></td>
              </tr>))}</tbody>
          </table>
        )}
      </div>
      {edit && (
        <div className="card editor" ref={scrollOnce}>
          <div className="card-head"><h2>{edit.id ? edit.name : "New exception"}</h2></div>
          <div className="grid2">
            <Field label="Exception type, as in the log" required hint="Full name or the short name, e.g. Genie.Bot.CounterpartyException">
              <Input value={edit.name} onChange={(_, d) => setEdit({ ...edit, name: d.value })} />
            </Field>
            <Field label="Usually means (optional)">
              <Dropdown value={edit.category ? CATEGORY[edit.category as Category]?.label : "Let the AI decide"} selectedOptions={[edit.category]}
                onOptionSelect={(_, d) => setEdit({ ...edit, category: d.optionValue ?? "" })}>
                <Option value="">Let the AI decide</Option>
                {(Object.keys(CATEGORY) as Category[]).map((c) => <Option key={c} value={c}>{CATEGORY[c].label}</Option>)}
              </Dropdown>
            </Field>
          </div>
          <Field label="What it means" required hint="One line, 5–400 characters"><Textarea rows={2} value={edit.meaning} onChange={(_, d) => setEdit({ ...edit, meaning: d.value })} /></Field>
          <Field label="How it is usually fixed (optional)"><Textarea rows={2} value={edit.usual_fix} onChange={(_, d) => setEdit({ ...edit, usual_fix: d.value })} /></Field>
          <Switch checked={edit.active} onChange={(_, d) => setEdit({ ...edit, active: d.checked })} label="Give this to the AI" />
          <ErrorBar error={save.error} />
          <div className="row">
            <Button appearance="primary" disabled={save.isPending} onClick={() => save.mutate(edit)}>Save</Button>
            <Button onClick={() => setEdit(null)}>Cancel</Button>
            {edit.id && <Button appearance="subtle" onClick={() => del.mutate(edit.id!)}>Delete</Button>}
          </div>
        </div>
      )}
    </>
  );
}
