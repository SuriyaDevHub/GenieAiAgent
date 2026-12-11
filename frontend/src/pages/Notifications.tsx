import { Fragment, useState } from "react";
import { Link } from "react-router-dom";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Dropdown, Option } from "@fluentui/react-components";
import { api, NotificationItem } from "../api/client";
import { NOTE_KIND, NOTE_STATUS } from "./catalog";
import { ErrorBar } from "./common";

const PAGE = 50;

export default function Notifications({ incidentId }: { incidentId?: number }) {
  const qc = useQueryClient();
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<number | null>(null);
  const params = new URLSearchParams({ offset: String(offset), limit: String(PAGE) });
  if (status) params.set("status", status);
  if (incidentId) params.set("incident_id", String(incidentId));
  const list = useQuery({
    queryKey: ["notifications", status, offset, incidentId],
    queryFn: () => api.get<{ total: number; items: NotificationItem[] }>(`/notifications?${params}`),
    placeholderData: keepPreviousData, refetchInterval: 15000,
  });
  const resend = useMutation({
    mutationFn: (id: number) => api.post(`/notifications/${id}/resend`, {}),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["notifications"] }),
  });
  const total = list.data?.total ?? 0;
  return (
    <div className="card">
      <div className="row">
        <h2 style={{ margin: 0 }}>{incidentId ? "Emails for this incident" : "Notifications"}</h2>
        {!incidentId && (
          <Dropdown value={status ? NOTE_STATUS[status].label : "All statuses"} selectedOptions={[status]}
                    onOptionSelect={(_, d) => { setStatus(d.optionValue ?? ""); setOffset(0); }}>
            <Option value="">All statuses</Option>
            {Object.entries(NOTE_STATUS).map(([k, v]) => <Option key={k} value={k}>{v.label}</Option>)}
          </Dropdown>
        )}
        <span className="muted">{total} emails</span>
      </div>
      {!incidentId && <p className="muted">Every email the service sends. Outside PROD only allow-listed addresses receive mail; others are redirected to the test mailbox or blocked.</p>}
      <ErrorBar error={list.error} />
      <table className="t" style={{ marginTop: 8 }}>
        <thead><tr><th>#</th><th>When</th><th>Type</th><th>Subject</th><th>To</th><th>Status</th><th></th></tr></thead>
        <tbody>
          {list.data?.items.map((n) => (
            <Fragment key={n.id}>
              <tr>
                <td>{n.id}</td>
                <td>{new Date(n.created_at).toLocaleString()}</td>
                <td>{NOTE_KIND[n.kind] ?? n.kind}{n.incident_id && !incidentId ? <div><Link to={`/incidents/${n.incident_id}`}>incident {n.incident_id}</Link></div> : null}</td>
                <td>{n.subject}</td>
                <td>{n.recipients.length ? n.recipients.join(", ") : <span className="muted">{n.targets.join(", ")}</span>}
                  {n.redirected > 0 && <div className="muted">{n.redirected} redirected / blocked by allow-list</div>}</td>
                <td style={{ whiteSpace: "nowrap" }}><Badge appearance="tint" color={NOTE_STATUS[n.status]?.color ?? "subtle"}>{NOTE_STATUS[n.status]?.label ?? n.status}</Badge>
                  {n.error && <div className="muted">{n.error}</div>}</td>
                <td className="row">
                  <Button size="small" onClick={() => setOpen(open === n.id ? null : n.id)}>{open === n.id ? "Hide" : "Preview"}</Button>
                  {["failed", "skipped", "suppressed"].includes(n.status) &&
                    <Button size="small" disabled={resend.isPending} onClick={() => resend.mutate(n.id)}>Resend</Button>}
                </td>
              </tr>
              {open === n.id && <tr><td colSpan={7}><Preview id={n.id} /></td></tr>}
            </Fragment>
          ))}
          {list.data && list.data.items.length === 0 && <tr><td colSpan={7} className="muted">No emails yet.</td></tr>}
        </tbody>
      </table>
      {!incidentId && (
        <div className="row" style={{ marginTop: 8 }}>
          <Button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button>
          <Button disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
        </div>
      )}
    </div>
  );
}

function Preview({ id }: { id: number }) {
  const q = useQuery({ queryKey: ["notification", id], queryFn: () => api.get<NotificationItem>(`/notifications/${id}`) });
  if (!q.data) return <ErrorBar error={q.error} />;
  // sandboxed: no scripts, no navigation from the preview
  return <iframe title="email preview" sandbox="" srcDoc={q.data.body_html} style={{ width: "100%", height: 320, border: "1px solid #ddd", background: "#fff" }} />;
}
