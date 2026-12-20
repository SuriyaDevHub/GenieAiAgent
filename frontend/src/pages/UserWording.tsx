// Runbooks → User wording: every built-in text a Business Ops user can receive, checked once by L2,
// plus the words the plain-language check allows (application names) or flags (extra technical words).
import { Fragment, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Field, Textarea } from "@fluentui/react-components";
import { api } from "../api/client";
import { useCan } from "../api/auth";
import { ErrorBar, Kpi } from "./common";
import { PlainCheckResult, UserPreview } from "./PlainText";

interface Item { kind: "rule" | "system" | "default"; id: string; title: string; message: string; steps: string[];
  edit: string; check: PlainCheckResult; who: string }
interface Review { items: Item[]; failing: number }
interface Config { allowed: string[]; terms: Record<string, string>; builtin_terms: Record<string, string>; max_words: number; max_steps: number }

const KIND = { rule: "Known-error rule", system: "Outage message", default: "Default for the error type" };

export default function UserWording() {
  const q = useQuery({ queryKey: ["plain-review"], queryFn: () => api.get<Review>("/plain-language/review") });
  const [open, setOpen] = useState<string | null>(null);
  const items = q.data?.items ?? [];
  return (
    <>
      <div className="card">
        <p className="muted" style={{ marginTop: 0 }}>
          Bot users work in Business Ops, not IT. Every message follows four parts – what happened, whose problem it is,
          what to do (up to 3 steps) and what happens next – and is checked for technical words for free, without AI.
          AI, knowledge-base and known-issue wording that fails the check is replaced by the plain default of its error
          type; the texts below are yours, so they are only flagged.
        </p>
        <div className="kpis">
          <Kpi label="Texts users can receive" value={items.length} />
          <Kpi label="Plain" value={items.length - (q.data?.failing ?? 0)} />
          <Kpi label="Need rewording" value={q.data?.failing ?? 0} />
        </div>
        <ErrorBar error={q.error} />
        <table className="t" style={{ marginTop: 12 }}>
          <thead><tr><th>Text</th><th>Message to the user</th><th>Check</th><th></th></tr></thead>
          <tbody>
            {items.map((it) => {
              const k = `${it.kind}:${it.id}`;
              return (
                <Fragment key={k}>
                  <tr>
                    <td><div className="small muted">{KIND[it.kind]}</div><b>{it.title}</b><div className="mono small muted">{it.id}</div></td>
                    <td>{it.message}{it.steps.length > 0 && <ol className="advice small">{it.steps.map((s, n) => <li key={n}>{s}</li>)}</ol>}</td>
                    <td className={it.check.ok ? "nowrap" : ""}>{it.check.ok ? <Badge appearance="tint" color="success">Plain ✓</Badge>
                      : <><Badge appearance="tint" color="warning">Too technical</Badge>
                        <ul className="small" style={{ margin: "4px 0 0", paddingLeft: 16 }}>{it.check.hints.slice(0, 3).map((h, n) => <li key={n}>{h.hint}</li>)}</ul></>}</td>
                    <td className="nowrap">
                      <Button size="small" appearance="subtle" onClick={() => setOpen(open === k ? null : k)}>{open === k ? "Hide" : "Preview"}</Button>
                      {it.edit && <Link to={it.edit} className="small">Edit</Link>}
                    </td>
                  </tr>
                  {open === k && <tr><td colSpan={4}>
                    <UserPreview view={{ what: it.message, who: it.who, steps: it.steps,
                      next: "Rerun the task. If it fails again, you can raise a ticket from this window." }} />
                  </td></tr>}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
      <Words />
    </>
  );
}

function Words() {
  const qc = useQueryClient();
  const canEdit = useCan("admin");
  const q = useQuery({ queryKey: ["plain-config"], queryFn: () => api.get<Config>("/plain-language/config") });
  const [allowed, setAllowed] = useState("");
  const [terms, setTerms] = useState("");
  useEffect(() => {
    if (!q.data) return;
    setAllowed(q.data.allowed.join(", "));
    setTerms(Object.entries(q.data.terms).map(([w, p]) => (p ? `${w} = ${p}` : w)).join("\n"));
  }, [q.data]);
  const save = useMutation({
    mutationFn: () => api.post("/plain-language/config", {
      allowed: allowed.split(",").map((x) => x.trim()).filter(Boolean),
      terms: Object.fromEntries(terms.split("\n").map((l) => l.trim()).filter(Boolean)
        .map((l) => { const [w, ...p] = l.split("="); return [w.trim(), p.join("=").trim()]; })),
    }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["plain-config"] }); qc.invalidateQueries({ queryKey: ["plain-review"] }); },
  });
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>Words the check allows and flags</h3>
      <div className="grid2">
        <Field label="Allowed words – names users know (comma-separated)" hint="Never flagged, e.g. ICON, Excel, Fidessa.">
          <Textarea rows={3} value={allowed} disabled={!canEdit} onChange={(_, d) => setAllowed(d.value)} />
        </Field>
        <Field label="Extra technical words – one per line, optional “= plain word”" hint="Added to the built-in list below.">
          <Textarea rows={3} value={terms} disabled={!canEdit} placeholder={"recon = check\nbatch job"} onChange={(_, d) => setTerms(d.value)} />
        </Field>
      </div>
      {canEdit && <Button appearance="primary" style={{ marginTop: 8 }} disabled={save.isPending} onClick={() => save.mutate()}>Save words</Button>}
      <ErrorBar error={save.error ?? q.error} />
      {q.data && <details style={{ marginTop: 10 }}><summary className="small">Built-in technical words ({Object.keys(q.data.builtin_terms).length})</summary>
        <p className="small muted">{Object.entries(q.data.builtin_terms).map(([w, p]) => (p ? `${w} → ${p}` : w)).join(" · ")}</p>
        <p className="small muted">Also flagged: sentences over {q.data.max_words} words, more than {q.data.max_steps} steps, error numbers, class and file names.</p>
      </details>}
    </div>
  );
}
