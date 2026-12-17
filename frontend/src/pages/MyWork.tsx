import { useMemo, useState } from "react";
import { NavLink, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@fluentui/react-components";
import { api } from "../api/client";
import { useMe } from "../api/auth";
import { Empty, ErrorBar } from "./common";

export interface WorkItem {
  key: string; group: string; group_label: string; priority: number; urgent: boolean; title: string; why: string;
  action: string; to: string; since: string | null; due: string | null; ref: string;
  claimed_by: string; claimed_at: string | null; mine: boolean;
}
export interface WorkList {
  items: WorkItem[]; counts: Record<string, number>; urgent: number; mine: number; total: number; groups: Record<string, string>;
}

const ago = (iso: string | null) => {
  if (!iso) return "";
  const h = (Date.now() - new Date(iso).getTime()) / 3.6e6;
  return h < 1 ? `${Math.max(1, Math.round(h * 60))} min ago` : h < 48 ? `${Math.round(h)} h ago` : `${Math.round(h / 24)} days ago`;
};
const dueText = (iso: string | null) => {
  if (!iso) return "";
  const h = (new Date(iso).getTime() - Date.now()) / 3.6e6;
  return h < 0 ? `overdue by ${h > -48 ? `${Math.round(-h)} h` : `${Math.round(-h / 24)} days`}` : `due in ${h < 48 ? `${Math.max(1, Math.round(h))} h` : `${Math.round(h / 24)} days`}`;
};

/** L2's inbox: everything waiting for a person, most urgent first, one main action per card. */
export default function MyWork() {
  const me = useMe().data;
  const nav = useNavigate();
  const qc = useQueryClient();
  const [filter, setFilter] = useState("all");
  const q = useQuery({ queryKey: ["work"], queryFn: () => api.get<WorkList>("/work"), refetchInterval: 30000 });
  const done = () => { qc.invalidateQueries({ queryKey: ["work"] }); qc.invalidateQueries({ queryKey: ["console-summary"] }); };
  const claim = useMutation({ mutationFn: (b: { key: string; take_over?: boolean }) => api.post("/work/claim", b), onSuccess: done });
  const release = useMutation({ mutationFn: (key: string) => api.post("/work/release", { key }), onSuccess: done });
  const d = q.data;
  const shown = useMemo(() => (d?.items ?? []).filter((i) =>
    filter === "all" ? true : filter === "urgent" ? i.urgent : filter === "mine" ? i.mine : i.group === filter), [d, filter]);
  const chips: [string, string, number][] = d ? [
    ["all", "All", d.total], ["urgent", "Urgent", d.urgent], ["mine", "Assigned to me", d.mine],
    ...Object.entries(d.groups).map(([k, v]) => [k, v, d.counts[k] ?? 0] as [string, string, number]).filter(([, , n]) => n > 0),
  ] : [];
  return (
    <div className="work">
      <ErrorBar error={q.error ?? claim.error ?? release.error} />
      {d && (
        <div className="work-summary">
          <div className={`work-big ${d.urgent ? "warn" : "ok"}`}><b>{d.total}</b><span>waiting for L2</span></div>
          <div className="work-big"><b>{d.urgent}</b><span>urgent (SLA, regressions, outages)</span></div>
          <div className="work-big"><b>{d.mine}</b><span>assigned to you</span></div>
        </div>
      )}
      <div className="chip-row" role="tablist" aria-label="Filter">
        {chips.map(([k, label, n]) => (
          <button key={k} role="tab" aria-selected={filter === k} className={`fchip ${filter === k ? "on" : ""}`} onClick={() => setFilter(k)}>
            {label} <span className="n">{n}</span></button>
        ))}
      </div>
      {q.isLoading && <p className="muted">Loading…</p>}
      {d && shown.length === 0 && (
        <Empty title={filter === "all" ? "Nothing waiting – all caught up" : "Nothing in this filter"}>
          {filter === "all" ? "New items appear here as soon as something needs a person: answers to check, known issues to confirm, tickets close to their SLA, failed reruns." : "Choose “All” to see everything."}
        </Empty>
      )}
      <ul className="work-list">
        {shown.map((i) => (
          <li key={i.key} className={`work-card ${i.urgent ? "urgent" : ""}`}>
            <div className="work-main">
              <div className="work-tags">
                {i.urgent && <span className="tag urgent">Urgent</span>}
                <span className={`tag g-${i.group}`}>{i.group_label}</span>
                {i.due && <span className={`tag ${new Date(i.due).getTime() < Date.now() ? "late" : "soon"}`}>{dueText(i.due)}</span>}
                {i.since && <span className="muted small">{ago(i.since)}</span>}
              </div>
              <NavLink to={i.to} className="work-title">{i.title}</NavLink>
              <p className="work-why">{i.why}</p>
            </div>
            <div className="work-actions">
              <Button appearance="primary" onClick={() => nav(i.to)}>{i.action} →</Button>
              {i.mine ? <Button appearance="subtle" size="small" onClick={() => release.mutate(i.key)}>Release</Button>
                : i.claimed_by ? <Button appearance="subtle" size="small" title={`Taken by ${i.claimed_by}`}
                    onClick={() => { if (confirm(`${i.claimed_by} is working on this. Take it over?`)) claim.mutate({ key: i.key, take_over: true }); }}>
                    {i.claimed_by} · take over</Button>
                : <Button appearance="subtle" size="small" onClick={() => claim.mutate({ key: i.key })}>Assign to me</Button>}
            </div>
          </li>
        ))}
      </ul>
      {me && <p className="muted small">Refreshed every 30 seconds. Assigning only tells other L2 people you are on it – it changes nothing in Jira.</p>}
    </div>
  );
}
