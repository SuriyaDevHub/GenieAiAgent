import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Dropdown, Field, Input, Option, Textarea } from "@fluentui/react-components";
import { api } from "../api/client";
import { UserTextEditor } from "./PlainText";
import { useCan } from "../api/auth";
import { useJob } from "../api/useJob";
import { ErrorBar, Hint, JiraLink, JobStatus, Kpi, Masked } from "./common";

interface Member {
  id: number; jira_key: string; status: string; created: string; resolved: string; summary: string; tier: string;
  fix_source: string; problem: string; root_cause: string; resolution: string; workaround: string;
  suggested_root_cause: string; locked: boolean;
}
interface Sol { kind: "fix" | "workaround"; text: string; source: string; added_by?: string }
interface Group {
  id: number; key: string; title: string; status: "proposed" | "approved" | "rejected"; size: number; first: string; last: string;
  tiers: Record<string, number>; new_members: number; root_cause: string; solutions: Sol[]; approved_by: string | null;
  members: Member[]; suggested: { root_cause: string; solutions: Sol[] }; user_text: { message: string; steps: string[] } | null;
}
interface GroupList { groups: Group[]; counts: Record<string, number>; tickets_in_groups: number; thresholds: Record<string, number> }

const SIM: Record<string, string> = {
  strict: "Strict – near-identical wording only",
  normal: "Normal – same problem, different words",
  loose: "Loose – related problems (check carefully)",
};
const STATUS: Record<string, { label: string; color: "warning" | "success" | "subtle" }> = {
  proposed: { label: "To decide", color: "warning" }, approved: { label: "Approved card", color: "success" },
  rejected: { label: "Not the same problem", color: "subtle" },
};

export default function KbGroups() {
  const qc = useQueryClient();
  const [status, setStatus] = useState("proposed");
  const [sim, setSim] = useState("normal");
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);
  const list = useQuery({ queryKey: ["kb-groups"], queryFn: () => api.get<GroupList>("/kb/groups") });
  const rebuild = useMutation({
    mutationFn: () => api.post<{ job_id: number }>("/kb/groups/rebuild", { similarity: sim }),
    onSuccess: (r) => setJobId(r.job_id),
  });
  useEffect(() => {
    if (job.data?.status === "succeeded") qc.invalidateQueries({ queryKey: ["kb-groups"] });
  }, [job.data?.status, qc]);
  const all = list.data?.groups ?? [];
  const shown = all.filter((g) => !status || g.status === status);
  const c = list.data?.counts ?? {};

  return (
    <>
      <div className="card">
        <div className="card-head"><h2>Problem groups</h2></div>
        <p className="muted">
          Tickets describing the same problem in different words are grouped by meaning (the embedding model compares their
          problem statements). Decide each group once: its root cause and one or more fixes or workarounds become a single
          verified card in the index, and the member tickets stay as evidence. Rebuild the index after approving.
        </p>
        <div className="kpis">
          <Kpi label="Groups to decide" value={c.proposed ?? 0} />
          <Kpi label="Approved cards" value={c.approved ?? 0} />
          <Kpi label="Tickets in groups" value={list.data?.tickets_in_groups ?? 0} />
        </div>
        <div className="row" style={{ marginTop: 8 }}>
          <Field label="How similar must tickets be?">
            <Dropdown value={SIM[sim]} selectedOptions={[sim]} onOptionSelect={(_, d) => setSim(d.optionValue ?? "normal")}>
              {Object.entries(SIM).map(([k, l]) => <Option key={k} value={k}>{l}</Option>)}
            </Dropdown>
          </Field>
          <Button appearance="primary" disabled={rebuild.isPending || (!!job.data && !["succeeded", "failed"].includes(job.data.status))}
                  onClick={() => rebuild.mutate()}>Find similar tickets</Button>
          <Hint text="Approved groups and tickets you split off are kept. Proposed groups are rebuilt. Embeddings are cached, so a rerun costs almost nothing." />
        </div>
        <JobStatus job={job.data} />
        <ErrorBar error={rebuild.error ?? list.error} />
      </div>

      <div className="card">
        <div className="row">
          <Dropdown value={status ? STATUS[status].label : "All groups"} selectedOptions={[status]}
                    onOptionSelect={(_, d) => setStatus(d.optionValue ?? "")}>
            <Option value="proposed">To decide</Option><Option value="approved">Approved card</Option>
            <Option value="rejected">Not the same problem</Option><Option value="">All groups</Option>
          </Dropdown>
          <span className="muted">{shown.length} groups</span>
        </div>
        {all.length === 0 && <p className="muted">No groups yet – click “Find similar tickets” after importing Jira tickets.</p>}
        {all.length > 0 && shown.length === 0 && <p className="muted">Nothing here – pick another filter.</p>}
        {shown.map((g) => <GroupCard key={g.id} g={g} others={all.filter((x) => x.id !== g.id && x.status !== "rejected")} />)}
      </div>
    </>
  );
}

function GroupCard({ g, others }: { g: Group; others: Group[] }) {
  const qc = useQueryClient();
  const canAct = useCan("admin");
  const [open, setOpen] = useState(g.status === "proposed" && g.size >= 3);
  const start = g.status === "approved" ? { rc: g.root_cause, sols: g.solutions } : { rc: g.suggested.root_cause, sols: g.suggested.solutions };
  const [title, setTitle] = useState(g.title);
  const [rc, setRc] = useState(start.rc);
  const [sols, setSols] = useState<Sol[]>(start.sols.length ? start.sols : [{ kind: "fix", text: "", source: "reviewer" }]);
  const [into, setInto] = useState<number | null>(null);
  const [um, setUm] = useState(g.user_text?.message ?? "");
  const [us, setUs] = useState<string[]>(g.user_text?.steps ?? []);
  const done = () => qc.invalidateQueries({ queryKey: ["kb-groups"] });
  const approve = useMutation({ mutationFn: () => api.post(`/kb/groups/${g.id}/approve`,
    { title, root_cause: rc, solutions: sols.filter((x) => x.text.trim()), user_message: um, user_steps: us }), onSuccess: done });
  const reject = useMutation({ mutationFn: () => api.post(`/kb/groups/${g.id}/reject`), onSuccess: done });
  const merge = useMutation({ mutationFn: () => api.post(`/kb/groups/${g.id}/merge`, { into }), onSuccess: done });
  const split = useMutation({ mutationFn: (docId: number) => api.post(`/kb/groups/split/${docId}`), onSuccess: done });
  const busy = approve.isPending || reject.isPending || merge.isPending || split.isPending;
  const set = (n: number, p: Partial<Sol>) => setSols(sols.map((x, i) => (i === n ? { ...x, ...p } : x)));
  const st = STATUS[g.status];

  return (
    <div className="grp">
      <div className="row grp-head" onClick={() => setOpen(!open)}>
        <strong className="mono">{g.key}</strong>
        <Badge color={st.color} appearance="filled">{st.label}</Badge>
        <Badge appearance="tint" color="brand">{g.size} tickets</Badge>
        {g.new_members > 0 && <Badge color="important" appearance="outline">{g.new_members} new since approval</Badge>}
        <span className="grp-title"><Masked text={g.title} /></span>
        <span className="muted small">{g.first.slice(0, 10)}{g.last && g.last !== g.first ? ` → ${g.last.slice(0, 10)}` : ""}</span>
        <span className="muted">{open ? "▲" : "▼"}</span>
      </div>
      {open && <div className="grp-body">
        <div className="grp-members">
          <div className="lbl">Tickets in this group</div>
          <table className="t small"><thead><tr><th>Ticket</th><th>Problem</th><th>Cause</th><th>Fix / workaround</th>{canAct && <th />}</tr></thead>
            <tbody>{g.members.map((m) => (
              <tr key={m.id}>
                <td><JiraLink k={m.jira_key} /><div className="muted">Tier {m.tier}</div></td>
                <td><Masked text={(m.problem || m.summary).slice(0, 260)} /></td>
                <td>{m.root_cause ? <Masked text={m.root_cause.slice(0, 200)} /> : m.suggested_root_cause
                  ? <span className="muted">AI: <Masked text={m.suggested_root_cause.slice(0, 200)} /></span> : <span className="muted">–</span>}</td>
                <td>{m.resolution ? <Masked text={m.resolution.slice(0, 220)} /> : <span className="muted">–</span>}
                  {m.workaround && m.workaround !== m.resolution && <div className="muted">Workaround: <Masked text={m.workaround.slice(0, 160)} /></div>}</td>
                {canAct && <td><Button size="small" appearance="subtle" disabled={busy} title="This ticket is a different problem"
                                       onClick={() => split.mutate(m.id)}>Split off</Button></td>}
              </tr>))}</tbody></table>
        </div>

        {canAct && g.status !== "rejected" && <div className="grp-decide">
          <div className="lbl">Decision for the whole group</div>
          <Field label="Card title"><Input value={title} onChange={(_, d) => setTitle(d.value)} /></Field>
          <Field label="Root cause" hint={!g.root_cause && g.suggested.root_cause && !g.members.some((m) => m.root_cause)
            ? "Pre-filled from the AI suggestion – check it before approving." : undefined}>
            <Textarea value={rc} onChange={(_, d) => setRc(d.value)} resize="vertical" />
          </Field>
          <div className="lbl" style={{ marginTop: 8 }}>Fixes and workarounds (for L2 – users get the plain text below)</div>
          {sols.map((x, n) => (
            <div key={n} className="sol-row">
              <Dropdown className="sol-kind" value={x.kind === "fix" ? "Fix" : "Workaround"} selectedOptions={[x.kind]}
                        onOptionSelect={(_, d) => set(n, { kind: (d.optionValue as Sol["kind"]) ?? "fix" })}>
                <Option value="fix">Fix</Option><Option value="workaround">Workaround</Option>
              </Dropdown>
              <Textarea className="sol-text" value={x.text} onChange={(_, d) => set(n, { text: d.value })} resize="vertical" />
              <div className="sol-meta">
                {x.source && x.source !== "reviewer" && <span className="muted small">from <JiraLink k={x.source} /></span>}
                <Button size="small" appearance="subtle" onClick={() => setSols(sols.filter((_, i) => i !== n))}>Remove</Button>
              </div>
            </div>
          ))}
          <Button size="small" onClick={() => setSols([...sols, { kind: "workaround", text: "", source: "reviewer" }])}>+ Add fix or workaround</Button>
          <details className="ut-details" open={!!(um || us.length)}>
            <summary>What to tell the user (optional) – Business Ops wording</summary>
            <p className="muted small">Left empty, users get the plain text of the error type plus “This problem has been solved before”.</p>
            <UserTextEditor message={um} steps={us} onChange={(m, st) => { setUm(m); setUs(st); }} refKey={g.key}
              sourceText={[rc && `Cause: ${rc}`, ...sols.filter((x) => x.text.trim()).map((x) => `${x.kind}: ${x.text}`)].filter(Boolean).join("\n")} />
          </details>
          <div className="row" style={{ marginTop: 10 }}>
            <Button appearance="primary" disabled={busy || !sols.some((x) => x.text.trim())} onClick={() => approve.mutate()}>
              {g.status === "approved" ? "Save card" : "Approve as one card"}</Button>
            {g.status === "proposed" && <Button disabled={busy} onClick={() => reject.mutate()}>Not the same problem</Button>}
            {others.length > 0 && <>
              <Dropdown placeholder="Merge into…" value={into ? others.find((o) => o.id === into)?.key ?? "" : ""}
                        selectedOptions={into ? [String(into)] : []} onOptionSelect={(_, d) => setInto(Number(d.optionValue))}>
                {others.map((o) => <Option key={o.id} value={String(o.id)} text={o.key}>{o.key} · {o.title.slice(0, 60)}</Option>)}
              </Dropdown>
              <Button disabled={busy || !into} onClick={() => merge.mutate()}>Merge</Button>
            </>}
          </div>
          <p className="muted small">Anything personal you type is masked before it is saved. Approve makes the card Tier A.</p>
          <ErrorBar error={approve.error ?? reject.error ?? merge.error ?? split.error} />
        </div>}
        {g.status === "approved" && g.approved_by && <p className="muted small">Approved by {g.approved_by}.</p>}
      </div>}
    </div>
  );
}
