import { Fragment, ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Dropdown, Field, MessageBar, MessageBarBody, Option, ProgressBar, Text, Tooltip } from "@fluentui/react-components";
import { Info16Regular, Open12Regular } from "@fluentui/react-icons";
import { api, BotList, Job, Meta } from "../api/client";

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

/** Bot + task dropdowns from the discovered folders (GET /bots). Empty value = all / none. */
export function BotTaskPicker({ bot, task, onChange, allLabel = "All" }: {
  bot: string; task: string; onChange: (bot: string, task: string) => void; allLabel?: string;
}) {
  const bots = useQuery({ queryKey: ["bots"], queryFn: () => api.get<BotList>("/bots"), staleTime: 60_000 });
  const items = bots.data?.items ?? [];
  const botNames = [...new Set(items.map((b) => b.bot))];
  const tasks = items.filter((b) => b.bot === bot).map((b) => b.task);
  return (
    <>
      <Field label="Bot">
        <Dropdown value={bot || `${allLabel} bots`} selectedOptions={[bot]}
                  onOptionSelect={(_, d) => onChange(d.optionValue ?? "", "")}>
          <Option value="">{`${allLabel} bots`}</Option>
          {botNames.map((b) => <Option key={b} value={b}>{b}</Option>)}
        </Dropdown>
      </Field>
      <Field label="Task">
        <Dropdown disabled={!bot} value={task || `${allLabel} tasks`} selectedOptions={[task]}
                  onOptionSelect={(_, d) => onChange(bot, d.optionValue ?? "")}>
          <Option value="">{`${allLabel} tasks`}</Option>
          {tasks.map((t) => <Option key={t} value={t}>{t}</Option>)}
        </Dropdown>
      </Field>
    </>
  );
}

/** A Jira key that opens the ticket in Jira (new tab). Plain text when no Jira address is configured. */
export function JiraLink({ k, className = "mono" }: { k?: string | null; className?: string }) {
  const meta = useQuery({ queryKey: ["meta"], queryFn: () => api.get<Meta>("/meta"), staleTime: 300000 });
  if (!k) return <span className="muted">–</span>;
  const base = meta.data?.jira_browse_url;
  if (!base || /^(GRP|RUN)-/.test(k)) return <span className={className} title={k.startsWith("GRP-") ? "Grouped knowledge card" : undefined}>{k}</span>;
  return (
    <a className={`${className} jira-link`} href={`${base}/browse/${encodeURIComponent(k)}`} target="_blank" rel="noreferrer"
       title={`Open ${k} in Jira`}>{k}<Open12Regular /></a>
  );
}

/** A small ⓘ that explains a term on hover. */
export function Hint({ text }: { text: string }) {
  return (
    <Tooltip content={text} relationship="description" withArrow>
      <span className="hint" tabIndex={0} aria-label={text}><Info16Regular /></span>
    </Tooltip>
  );
}

/** A friendly empty state: what this list is and what to do next. */
export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <div className="empty-title">{title}</div>
      {children && <div className="muted">{children}</div>}
    </div>
  );
}

/** Callback ref: scroll an editor into view the first time it appears (not on every re-render). */
export function scrollOnce(el: HTMLElement | null) {
  if (el && !el.dataset.scrolled) { el.dataset.scrolled = "1"; el.scrollIntoView({ behavior: "smooth", block: "start" }); }
}
