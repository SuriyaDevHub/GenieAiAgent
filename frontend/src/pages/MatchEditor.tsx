import { fmtDate } from "../time";
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Badge, Button, Dropdown, Field, Input, Option, Textarea } from "@fluentui/react-components";
import { api } from "../api/client";
import { ErrorBar, Hint } from "./common";
import { SOURCE } from "./catalog";

/** A condition, as the server stores it (genie_ai/rules_store.py). Every part that is filled must match. */
export interface Match {
  exception_types?: string[]; message_contains?: string[]; message_regex?: string;
  text_contains?: string[]; text_regex?: string; failure_type?: string; bots?: string[]; tasks?: string[];
}
export const FAILURE_TYPES = ["", "ERROR_EXIT", "ERROR_LOOP", "HANG", "CRASH", "KILLED"];

const lines = (v?: string[]) => (v ?? []).join("\n");
const split = (v: string) => v.split("\n").map((x) => x.trim()).filter(Boolean);

interface TestResult {
  checked: number; matched: number; warning: string; by_source: Record<string, number>;
  incidents: { id: number; created_at: string; bot: string; task: string; title: string; answered_by: string; source: string }[];
}

/** Plain-language condition builder with an optional "advanced" regex part and a test against recent incidents. */
export function MatchEditor({ value, onChange, readOnly = false }: { value: Match; onChange: (m: Match) => void; readOnly?: boolean }) {
  const [advanced, setAdvanced] = useState(!!(value.message_regex || value.text_regex));
  const set = (k: keyof Match, v: unknown) => onChange({ ...value, [k]: v });
  const test = useMutation({ mutationFn: () => api.post<TestResult>("/rules/test", { match: value }) });
  return (
    <div className="match-editor">
      <div className="grid2">
        <Field label="The error message contains (one phrase per line, any of them)" hint="Not case-sensitive. No user IDs, names or e-mails.">
          <Textarea value={lines(value.message_contains)} disabled={readOnly} rows={3}
            onChange={(_, d) => set("message_contains", split(d.value))} />
        </Field>
        <Field label="Error type (one per line)" hint="e.g. IOException or System.Net.WebException">
          <Textarea value={lines(value.exception_types)} disabled={readOnly} rows={3}
            onChange={(_, d) => set("exception_types", split(d.value))} />
        </Field>
        <Field label="The log around the error contains (one per line)" hint="Includes the stack trace.">
          <Textarea value={lines(value.text_contains)} disabled={readOnly} rows={2}
            onChange={(_, d) => set("text_contains", split(d.value))} />
        </Field>
        <div>
          <Field label="How the run ended">
            <Dropdown value={value.failure_type || "any"} selectedOptions={[value.failure_type ?? ""]} disabled={readOnly}
              onOptionSelect={(_, d) => set("failure_type", d.optionValue ?? "")}>
              {FAILURE_TYPES.map((f) => <Option key={f || "any"} value={f}>{f || "any"}</Option>)}
            </Dropdown>
          </Field>
          <div className="row" style={{ marginTop: 8 }}>
            <Field label="Only for bots" hint="empty = all"><Input value={(value.bots ?? []).join(", ")} disabled={readOnly}
              onChange={(_, d) => set("bots", d.value.split(",").map((x) => x.trim()).filter(Boolean))} /></Field>
            <Field label="Only for tasks" hint="empty = all"><Input value={(value.tasks ?? []).join(", ")} disabled={readOnly}
              onChange={(_, d) => set("tasks", d.value.split(",").map((x) => x.trim()).filter(Boolean))} /></Field>
          </div>
        </div>
      </div>
      <Button appearance="transparent" size="small" onClick={() => setAdvanced(!advanced)}>
        {advanced ? "Hide" : "Show"} advanced (regular expressions)</Button>
      {advanced && (
        <div className="grid2">
          <Field label="Message regex"><Input className="mono" value={value.message_regex ?? ""} disabled={readOnly}
            onChange={(_, d) => set("message_regex", d.value)} /></Field>
          <Field label="Log regex"><Input className="mono" value={value.text_regex ?? ""} disabled={readOnly}
            onChange={(_, d) => set("text_regex", d.value)} /></Field>
        </div>
      )}
      <div className="row" style={{ marginTop: 8 }}>
        <Button size="small" onClick={() => test.mutate()} disabled={test.isPending}>Test on the last 30 days</Button>
        <Hint text="Shows which recent incidents this would have caught, and who answered them then. Nothing is changed." />
        {test.data && <span className="muted">matches <b>{test.data.matched}</b> of {test.data.checked} incidents</span>}
      </div>
      <ErrorBar error={test.error} />
      {test.data?.warning && <div className="warn-bar">{test.data.warning}</div>}
      {test.data && test.data.incidents.length > 0 && (
        <table className="t compact" style={{ marginTop: 6 }}>
          <thead><tr><th>#</th><th>When</th><th>Bot · task</th><th>Answered then by</th><th>Title</th></tr></thead>
          <tbody>{test.data.incidents.slice(0, 10).map((i) => (
            <tr key={i.id}><td><a href={`/incidents/${i.id}`} target="_blank" rel="noreferrer">#{i.id}</a></td>
              <td>{fmtDate(i.created_at)}</td><td>{i.bot}{i.task ? ` · ${i.task}` : ""}</td>
              <td><Badge appearance="outline">{i.answered_by || SOURCE[i.source] || "–"}</Badge></td><td>{i.title}</td></tr>
          ))}</tbody>
        </table>
      )}
    </div>
  );
}
