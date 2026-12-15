import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Checkbox, Dropdown, Field, Input, MessageBar, MessageBarBody, Option, Textarea } from "@fluentui/react-components";
import { api, Category, IncidentDetail as Detail } from "../api/client";
import { CATEGORY, stepOf } from "./catalog";
import { ErrorBar } from "./common";

const STEPS = ["Detected", "Diagnosed", "L2 decision", "Rerun", "Resolved"];

/** Detected → Diagnosed → L2 decision → Rerun → Resolved, with the current step highlighted. */
export function Progress({ state, reviewed }: { state: string; reviewed: boolean }) {
  const failed = state === "FIX_FAILED";
  const cur = failed ? 3 : stepOf(state, reviewed);  // a failed rerun is the current step, not "Diagnosed"
  const finished = state === "RESOLVED" || state === "CLOSED";
  const labels = state === "CLOSED" ? [...STEPS.slice(0, 4), "Closed"] : STEPS;
  return (
    <div className="steps" aria-label="Progress">
      {labels.map((l, n) => {
        const bad = failed && n === 3;
        const skipped = failed && n === 2 && !reviewed;  // L2 has not decided yet
        const cls = bad ? "bad" : skipped ? "" : n < cur || (n === cur && finished) ? "done" : n === cur ? "cur" : "";
        return <div key={l} className={`s ${cls}`} aria-current={n === cur ? "step" : undefined}>{bad ? "Rerun failed" : l}</div>;
      })}
    </div>
  );
}

/** How much an approved answer has proven itself. */
export function AnswerProof({ va }: { va: NonNullable<Detail["verified_answer"]> }) {
  if (!va.enabled) return <Badge color="danger" appearance="tint">switched off after {va.failed} failed reruns</Badge>;
  return (
    <>
      {va.proven > 0
        ? <Badge color="success">proven by {va.proven} successful rerun{va.proven > 1 ? "s" : ""}</Badge>
        : <Badge color="warning" appearance="tint">approved – not yet proven</Badge>}
      <div className="muted">by {va.approved_by} · {new Date(va.approved_at).toLocaleDateString()} · used {va.hits}×{va.failed ? ` · ${va.failed} failed` : ""}</div>
    </>
  );
}

type Choice = "reuse" | "once" | "wrong";
const CHOICES: { k: Choice; title: string; text: string }[] = [
  { k: "reuse", title: "Correct – use it for everyone",
    text: "Saves this answer. Future runs with the same error get it instantly, with no AI cost." },
  { k: "once", title: "Correct – this case only",
    text: "The answer was right here, but is too specific to reuse." },
  { k: "wrong", title: "Wrong",
    text: "Pick the right category and, if you can, correct the answer so the next user gets the right one." },
];

/** One L2 click: review + (optionally) save the answer for everyone. The incident then waits for the rerun. */
export function Decision({ detail }: { detail: Detail }) {
  const qc = useQueryClient();
  const d = detail.decision;
  const base = detail.verified_answer?.answer;
  const [changing, setChanging] = useState(false);
  const [choice, setChoice] = useState<Choice | "">("");
  const [corrected, setCorrected] = useState<string>(detail.review.corrected_category || "");
  const [note, setNote] = useState(detail.review.note || "");
  const [title, setTitle] = useState(base?.title ?? d.title);
  const [message, setMessage] = useState(base?.message ?? d.message);
  const [steps, setSteps] = useState((base?.user_steps ?? d.user_steps).join("\n"));
  const [rerunSafe, setRerunSafe] = useState(base?.rerun_safe ?? false);
  const [saveFixed, setSaveFixed] = useState(true);
  const save = useMutation({
    mutationFn: () => {
      const withAnswer = choice === "reuse" || (choice === "wrong" && saveFixed && !!detail.signature);
      const answer = withAnswer ? {
        category: choice === "wrong" ? corrected : detail.category, title, message, rerun_safe: rerunSafe,
        user_steps: steps.split("\n").map((x) => x.trim()).filter(Boolean).slice(0, 5),
      } : null;
      return api.post(`/incidents/${detail.id}/decide`, { decision: choice, corrected_category: corrected, note, answer });
    },
    onSuccess: () => {
      setChanging(false); setChoice("");
      ["incident", "review", "incidents"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
    },
  });

  if (detail.review.verdict && !changing) {
    return (
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h3 style={{ margin: 0 }}>L2 decision</h3>
          <Button size="small" onClick={() => setChanging(true)}>Change decision</Button>
        </div>
        <MessageBar intent={detail.review.verdict === "correct" ? "success" : "warning"} style={{ marginTop: 8 }}>
          <MessageBarBody>
            <strong>{detail.review.verdict === "correct" ? "Correct" : "Wrong"}</strong>
            {detail.review.corrected_category ? ` → ${CATEGORY[detail.review.corrected_category as Category]?.label}` : ""}
            {detail.verified_answer ? " · answer saved for everyone" : ""} · by {detail.review.by}
            {detail.review.at ? ` on ${new Date(detail.review.at).toLocaleString()}` : ""}
            {detail.review.note ? ` · “${detail.review.note}”` : ""}
          </MessageBarBody>
        </MessageBar>
      </div>
    );
  }

  const edit = (
    <>
      <div className="grid2">
        <Field label="Title the user sees"><Input value={title} onChange={(_, o) => setTitle(o.value)} /></Field>
        <Checkbox checked={rerunSafe} onChange={(_, o) => setRerunSafe(!!o.checked)}
                  label="Automatic rerun is safe when no write step was reached" />
      </div>
      <Field label="Message to the user"><Textarea value={message} onChange={(_, o) => setMessage(o.value)} resize="vertical" /></Field>
      <Field label="Steps for the user (one per line, max 5)"><Textarea value={steps} onChange={(_, o) => setSteps(o.value)} resize="vertical" /></Field>
      <p className="muted">Use only text that is safe for any user to see – personal data is refused.</p>
    </>
  );
  const ready = !!choice && !(choice === "wrong" && !corrected) && !save.isPending;
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>L2 decision <span className="muted" style={{ fontWeight: "normal" }}>– was the answer above right?</span></h3>
      <p className="muted">
        One click records your review (the POC accuracy measure, target ≥ 80%). The incident is <b>not</b> closed: it waits up to
        2 days for the user's rerun, which confirms whether the advice worked.
      </p>
      <div className="decision" role="radiogroup" aria-label="L2 decision">
        {CHOICES.map((c) => {
          const blocked = c.k === "reuse" && !detail.signature;
          return (
            <button key={c.k} type="button" role="radio" aria-checked={choice === c.k} disabled={blocked}
                    className={`choice ${choice === c.k ? "sel" : ""}`} onClick={() => setChoice(c.k)}>
              <b>{c.title}</b><span className="muted">{blocked ? "Not possible: this run has no error signature." : c.text}</span>
            </button>
          );
        })}
      </div>
      {choice === "reuse" && (
        <details className="fold"><summary>Edit before saving <span className="muted">(optional)</span></summary>{edit}</details>
      )}
      {choice === "wrong" && (
        <>
          <Field label="The right category" required>
            <Dropdown placeholder="Choose" value={corrected ? CATEGORY[corrected as Category].label : ""} selectedOptions={[corrected]}
                      onOptionSelect={(_, o) => setCorrected(o.optionValue ?? "")}>
              {Object.entries(CATEGORY).map(([k, v]) => <Option key={k} value={k}>{v.label}</Option>)}
            </Dropdown>
          </Field>
          {detail.signature && (
            <Checkbox checked={saveFixed} onChange={(_, o) => setSaveFixed(!!o.checked)}
                      label="Save my corrected answer for everyone (recommended)" />
          )}
          {saveFixed && detail.signature && edit}
        </>
      )}
      {choice && <Field label="Note (optional, internal)"><Input value={note} onChange={(_, o) => setNote(o.value)} /></Field>}
      <div className="row" style={{ marginTop: 10 }}>
        <Button appearance="primary" disabled={!ready} onClick={() => save.mutate()}>
          {save.isPending ? "Saving…" : choice ? `Confirm: ${CHOICES.find((c) => c.k === choice)!.title}` : "Choose one of the above"}
        </Button>
        {changing && <Button onClick={() => setChanging(false)}>Cancel</Button>}
      </div>
      <ErrorBar error={save.error} />
    </div>
  );
}
