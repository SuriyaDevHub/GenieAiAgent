import { Fragment, ReactNode } from "react";
import { MessageBar, MessageBarBody, ProgressBar, Text } from "@fluentui/react-components";
import { Job } from "../api/client";

/** Highlights masking placeholders like <ISIN_1> so reviewers can see what was hidden. */
export function Masked({ text }: { text: string }) {
  const parts = text.split(/(<[A-Z_]+(?:_\d+)?>)/g);
  return (
    <>
      {parts.map((p, i) =>
        /^<[A-Z_]+(?:_\d+)?>$/.test(p) ? <span key={i} className="ph">{p}</span> : <Fragment key={i}>{p}</Fragment>,
      )}
    </>
  );
}

export function Kpi({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="kpi">
      <div className="v">{value}</div>
      <div className="l">{label}</div>
    </div>
  );
}

export function ErrorBar({ error }: { error: unknown }) {
  if (!error) return null;
  return (
    <MessageBar intent="error">
      <MessageBarBody>{error instanceof Error ? error.message : String(error)}</MessageBarBody>
    </MessageBar>
  );
}

export function JobStatus({ job }: { job?: Job }) {
  if (!job) return null;
  return (
    <div style={{ marginTop: 8 }}>
      <ProgressBar value={job.status === "succeeded" ? 1 : job.progress} color={job.status === "failed" ? "error" : "brand"} />
      <Text size={200}>
        {job.status} – {job.message}
      </Text>
    </div>
  );
}

export function CountChips({ counts }: { counts: Record<string, number> }) {
  const entries = Object.entries(counts);
  if (!entries.length) return <span className="muted">none</span>;
  return <span>{entries.map(([k, v]) => `${k} ×${v}`).join(" · ")}</span>;
}
