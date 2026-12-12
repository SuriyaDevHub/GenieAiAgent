import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Link } from "react-router-dom";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Badge, Checkbox, Tab, TabList } from "@fluentui/react-components";
import { api, QueueItem } from "../api/client";
import { CATEGORY, SOURCE, STATE } from "./catalog";
import { ErrorBar, Masked } from "./common";

interface Queue { kind: string; label: string; count: number }

const HELP: Record<string, string> = {
  tickets: "Ticket requests not yet in Jira: waiting for approval (approve mode), still retrying, or Jira refused them. Open one to create it or record a key raised by hand.",
  fix_failed: "The rerun after our advice failed again. Check the advice and, if it is a verified answer, correct it.",
  ai: "Answers written by the AI. Mark each as correct or wrong – this is the POC accuracy measure. Approve good ones as verified answers.",
  unknown: "Failures nobody could identify. Set the right category; add a rule or a verified answer so it is recognised next time.",
};

export default function ReviewQueue() {
  const [sp] = useSearchParams();
  const [kind, setKind] = useState(sp.get("kind") ?? "tickets");
  const [replays, setReplays] = useState(false);
  const q = useQuery({
    queryKey: ["review", kind, replays],
    queryFn: () => api.get<{ queues: Queue[]; items: QueueItem[] }>(`/review/queue?kind=${kind}&include_replays=${replays}`),
    placeholderData: keepPreviousData,
    refetchInterval: 15000,
  });
  return (
    <div className="card">
      <div className="row">
        <h2 style={{ margin: 0 }}>Review queue</h2>
        <Checkbox checked={replays} onChange={(_, d) => setReplays(!!d.checked)} label="Include replays" />
      </div>
      <TabList selectedValue={kind} onTabSelect={(_, d) => setKind(String(d.value))} style={{ marginTop: 8 }}>
        {(q.data?.queues ?? [{ kind: "tickets", label: "Tickets to raise", count: 0 }]).map((x) => (
          <Tab key={x.kind} value={x.kind}>{x.label} <Badge appearance={x.count ? "filled" : "outline"} size="small">{x.count}</Badge></Tab>
        ))}
      </TabList>
      <p className="muted">{HELP[kind]}</p>
      <ErrorBar error={q.error} />
      <table className="t">
        <thead><tr><th>#</th><th>When</th><th>Bot</th><th>Category</th><th>Title</th><th>State</th>
          {kind === "tickets" ? <th>Request</th> : <th>Answer</th>}</tr></thead>
        <tbody>
          {q.data?.items.map((i) => (
            <tr key={i.id}>
              <td><Link to={`/incidents/${i.id}`}>{i.id}</Link></td>
              <td>{new Date(i.created_at).toLocaleString()}<div className="muted">{i.origin} · {i.mode}</div></td>
              <td>{i.bot || "–"}</td>
              <td><Badge color={CATEGORY[i.category].color}>{CATEGORY[i.category].label}</Badge></td>
              <td><Link to={`/incidents/${i.id}`}>{i.title}</Link><div className="muted mono">{i.exception_type}</div></td>
              <td><Badge appearance="tint" color={STATE[i.state]?.color ?? "subtle"}>{STATE[i.state]?.label ?? i.state}</Badge></td>
              {kind === "tickets"
                ? <td>{i.ticket_request && <>
                    {i.ticket_request.urgency === "urgent" && <Badge color="danger">urgent</Badge>}{" "}
                    {i.ticket_request.source === "auto" ? "Automatic (unattended)" : "User"}
                    {i.ticket_request.status === "failed" && <Badge color="danger">Jira failed</Badge>}
                    {i.ticket_request.jira_error && <div className="muted">{i.ticket_request.jira_error}</div>}
                    {i.ticket_request.comments && <div className="muted"><Masked text={i.ticket_request.comments} /></div>}
                  </>}</td>
                : <td>{SOURCE[i.source] ?? i.source}{i.outcome?.result && <div className="muted">rerun: {i.outcome.result}</div>}</td>}
            </tr>
          ))}
          {q.data && q.data.items.length === 0 && <tr><td colSpan={7} className="muted">Nothing waiting – queue is empty.</td></tr>}
        </tbody>
      </table>
    </div>
  );
}
