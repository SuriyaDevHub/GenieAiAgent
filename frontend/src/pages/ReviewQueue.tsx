import { When } from "../time";
import { useState } from "react";
import { StageBadge } from "./StageBadge";
import { useSearchParams } from "react-router-dom";
import { Link } from "react-router-dom";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Badge, Checkbox, Tab, TabList } from "@fluentui/react-components";
import { api, QueueItem } from "../api/client";
import { CATEGORY, SOURCE } from "./catalog";
import { ErrorBar, JiraLink, Masked } from "./common";
import { KI_STATUS } from "./KnownIssues";
import { KnownIssueStatus } from "../api/client";

interface KiToDecide { id: number; bot: string; title: string; status: KnownIssueStatus; jira_key: string; incidents: number; l1_checked: string; reruns_ok: boolean }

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
    queryFn: () => api.get<{ queues: Queue[]; items: QueueItem[]; known_issues: KiToDecide[] }>(`/review/queue?kind=${kind}&include_replays=${replays}`),
    placeholderData: keepPreviousData,
    refetchInterval: 15000,
  });
  return (
    <div className="card">
      <div className="row">
        <h2 style={{ margin: 0 }}>Review queue</h2>
        <Checkbox checked={replays} onChange={(_, d) => setReplays(!!d.checked)} label="Include replays" />
      </div>
      {!!q.data?.known_issues?.length && (
        <div style={{ margin: "10px 0" }}>
          <h3 style={{ margin: "4px 0" }}>Known issues to decide ({q.data.known_issues.length})</h3>
          <p className="muted small" style={{ marginTop: 0 }}>Runs grouped into a known issue are decided once, on the known issue – confirm it, and check the L1 answer users got. They are not listed below one by one.</p>
          <table className="t">
            <thead><tr><th>#</th><th>Status</th><th>Bot</th><th>Problem</th><th>L1 answer</th><th>Open runs</th><th>Jira</th></tr></thead>
            <tbody>{q.data.known_issues.map((k) => (
              <tr key={k.id}>
                <td><Link to={`/incidents/known/${k.id}`}>KI-{k.id}</Link></td>
                <td><Badge color={KI_STATUS[k.status]?.color}>{KI_STATUS[k.status]?.label ?? k.status}</Badge>
                  {k.reruns_ok && <> <Badge appearance="outline" color="success">All reruns OK</Badge></>}</td>
                <td>{k.bot}</td><td><Link to={`/incidents/known/${k.id}`}>{k.title}</Link></td>
                <td>{k.l1_checked ? <Badge appearance="outline" color={k.l1_checked === "wrong" ? "danger" : "success"}>{k.l1_checked === "wrong" ? "✗ wrong" : k.l1_checked === "partial" ? "partly right" : "✓ correct"}</Badge>
                  : <Badge color="warning">not checked</Badge>}</td>
                <td>{k.incidents}</td><td><JiraLink k={k.jira_key} /></td>
              </tr>))}
            </tbody>
          </table>
        </div>
      )}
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
              <td><When at={i.created_at} /><div className="muted">{i.origin} · {i.mode}</div></td>
              <td>{i.bot || "–"}</td>
              <td><Badge color={CATEGORY[i.category].color}>{CATEGORY[i.category].label}</Badge></td>
              <td><Link to={`/incidents/${i.id}`}>{i.title}</Link><div className="muted mono">{i.exception_type}</div></td>
              <td><StageBadge state={i.state} reviewed={!!i.review_verdict} detail /></td>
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
