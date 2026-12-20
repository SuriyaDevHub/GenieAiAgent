// Business-friendly wording: the free plain-language check, the four-part "as the user sees it" preview,
// the on-click AI rewrite, and an editor that puts the three together.
import { useEffect, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Badge, Button, Field, MessageBar, MessageBarBody, Textarea } from "@fluentui/react-components";
import { api } from "../api/client";

export interface PlainHint { kind: "word" | "code" | "long" | "steps"; word: string; suggest: string; hint: string }
export interface PlainCheckResult { ok: boolean; hints: PlainHint[] }
export interface UserView { what: string; who: string; steps: string[]; next: string }
interface RewriteResult { message: string; steps: string[]; check: PlainCheckResult; tokens: number; cost_usd: number }

const OWNER: Record<string, string> = {
  EXTERNAL_DEPENDENCY: "Nothing is wrong on your side – a system the bot uses is not working.",
  ENVIRONMENT: "Something on your PC needs a quick fix.",
  ACCESS: "Your login or access needs a quick fix.",
  DATA: "Something in your input needs a quick fix.",
  BOT_DEFECT: "Nothing is wrong on your side – the Genie team needs to fix the bot.",
  UNKNOWN: "Genie support will look into it.",
};
export const ownerText = (category?: string) => OWNER[category || "UNKNOWN"] || OWNER.UNKNOWN;

function useDebounced<T>(value: T, ms = 400): T {
  const [v, setV] = useState(value);
  useEffect(() => { const t = setTimeout(() => setV(value), ms); return () => clearTimeout(t); }, [value, ms]);
  return v;
}

/** Amber hints for words a Business Ops user would stumble on; green when the text is plain. Free – no AI. */
export function PlainCheck({ message, steps = [] }: { message: string; steps?: string[] }) {
  const body = useDebounced(JSON.stringify({ message, steps: steps.filter((s) => s.trim()) }));
  const q = useQuery({
    queryKey: ["plain-check", body],
    queryFn: () => api.post<PlainCheckResult>("/plain-language/check", JSON.parse(body)),
    enabled: !!(message.trim() || steps.some((s) => s.trim())),
    staleTime: 60_000,
  });
  if (!q.data) return null;
  if (q.data.ok) return <div className="plain-ok small"><Badge appearance="tint" color="success">Plain language ✓</Badge> Business Ops users can follow this.</div>;
  return (
    <div className="plain-hints small" role="status">
      <Badge appearance="tint" color="warning">Too technical for users</Badge>
      <ul>{q.data.hints.slice(0, 6).map((h, i) => <li key={i}>{h.hint}</li>)}</ul>
    </div>
  );
}

/** The four-part message exactly as the bot user sees it. */
export function UserPreview({ view, title = "As the user sees it" }: { view: UserView; title?: string }) {
  return (
    <div className="user-preview">
      <div className="up-head small">{title}</div>
      <dl>
        <dt>What happened</dt><dd>{view.what || <span className="muted">–</span>}</dd>
        <dt>Whose problem</dt><dd>{view.who}</dd>
        <dt>What to do</dt>
        <dd>{view.steps.length ? <ol>{view.steps.map((s, i) => <li key={i}>{s}</li>)}</ol> : <span className="muted">No steps</span>}</dd>
        <dt>What happens next</dt><dd>{view.next}</dd>
      </dl>
    </div>
  );
}

/** "Make it business-friendly": the AI rewrites technical text into the user layout. On click only, cost shown first. */
export function RewriteButton({ text, category, refKey, onResult }: {
  text: string; category?: string; refKey?: string; onResult: (message: string, steps: string[]) => void;
}) {
  const est = useQuery({
    queryKey: ["plain-est", Math.round(text.length / 200)],
    queryFn: () => api.get<{ tokens: number; cost_usd: number }>(`/plain-language/rewrite/estimate?chars=${text.length}`),
    enabled: !!text.trim(),
  });
  const run = useMutation({
    mutationFn: () => api.post<RewriteResult>("/plain-language/rewrite", { text, category: category || "", ref: refKey || "" }),
    onSuccess: (r) => onResult(r.message, r.steps),
  });
  return (
    <div className="rewrite-row">
      <Button size="small" disabled={!text.trim() || run.isPending} onClick={() => run.mutate()}>
        {run.isPending ? "Rewriting…" : "Make it business-friendly (AI)"}
      </Button>
      {est.data && <span className="muted small">About {est.data.tokens.toLocaleString()} tokens ≈ ${est.data.cost_usd.toFixed(4)} · you can edit the result before saving</span>}
      {run.isError && <span className="small" style={{ color: "var(--colorPaletteRedForeground1)" }}>{(run.error as Error).message}</span>}
    </div>
  );
}

const lines = (s: string) => s.split("\n").map((x) => x.trim()).filter(Boolean);

/** Message + steps for the user, with the free check, the AI rewrite and the preview. */
export function UserTextEditor({ message, steps, onChange, sourceText = "", category, next, refKey, label = "What to tell the user" }: {
  message: string; steps: string[]; onChange: (message: string, steps: string[]) => void;
  sourceText?: string; category?: string; next?: string; refKey?: string; label?: string;
}) {
  const [stepText, setStepText] = useState(steps.join("\n"));
  useEffect(() => { setStepText(steps.join("\n")); }, [steps.join("\n")]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="user-text-editor">
      <Field label={`${label} – what happened`} hint="One or two short sentences in everyday words. Application names like ICON or Excel are fine.">
        <Textarea value={message} onChange={(_, d) => onChange(d.value, lines(stepText))} resize="vertical" />
      </Field>
      <Field label="What to do – one step per line (up to 3)">
        <Textarea value={stepText} onChange={(_, d) => { setStepText(d.value); onChange(message, lines(d.value)); }} resize="vertical" />
      </Field>
      <PlainCheck message={message} steps={lines(stepText)} />
      <RewriteButton text={sourceText || [message, ...lines(stepText)].join("\n")} category={category} refKey={refKey}
        onResult={(m, s) => { setStepText(s.join("\n")); onChange(m, s); }} />
      <UserPreview view={{ what: message, who: ownerText(category), steps: lines(stepText),
        next: next || "Rerun the task. If it fails again, you can raise a ticket from this window." }} />
    </div>
  );
}

export function TechnicalNote() {
  return <MessageBar intent="info"><MessageBarBody>Technical wording is for L2 only. Users get the plain text above.</MessageBarBody></MessageBar>;
}
