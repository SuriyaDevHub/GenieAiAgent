import { useState } from "react";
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
      <div className="row wrap">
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
      {!incidentId && <p className="muted">Every email the service sends. In DEV users are never emailed: their emails go to the Genie team mailbox (GENIE_PROD_SUPPORT_EMAIL) instead, so you can check them. In UAT only allow-listed addresses receive mail; others are redirected to the test mailbox or blocked.</p>}
      <ErrorBar error={list.error} />
      <div className="mail-list">
        {list.data?.items.map((n) => {
          const st = NOTE_STATUS[n.status];
          const to = n.recipients.filter((r) => !r.startsWith("cc:"));
          const cc = n.recipients.filter((r) => r.startsWith("cc:")).map((r) => r.slice(3));
          return (
            <div key={n.id} className="mail-item">
              <div className="mail-head">
                <div className="mail-subject">{n.subject}</div>
                <Badge appearance="tint" color={st?.color ?? "subtle"}>{st?.label ?? n.status}</Badge>
              </div>
              <div className="mail-meta muted">
                <span>#{n.id}</span>
                <span>{new Date(n.created_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}</span>
                <span>{NOTE_KIND[n.kind] ?? n.kind}</span>
                {n.incident_id && !incidentId ? <Link to={`/incidents/${n.incident_id}`}>Incident {n.incident_id}</Link> : null}
              </div>
              <dl className="mail-addr">
                <dt>To</dt>
                <dd>{to.length ? to.join("; ") : <span className="muted">{n.targets.join(", ")}</span>}</dd>
                {cc.length > 0 && <><dt>Cc</dt><dd>{cc.join("; ")}</dd></>}
              </dl>
              {(n.error || n.redirected > 0) && (
                <div className="mail-note muted">
                  {n.redirected > 0 && <div>{n.redirected} address(es) redirected / blocked by the allow-list</div>}
                  {n.error && <div>{n.error}</div>}
                </div>
              )}
              <div className="row mail-actions">
                <Button size="small" onClick={() => setOpen(open === n.id ? null : n.id)}>{open === n.id ? "Hide email" : "Preview email"}</Button>
                {["failed", "skipped", "suppressed"].includes(n.status) &&
                  <Button size="small" disabled={resend.isPending} onClick={() => resend.mutate(n.id)}>Resend</Button>}
              </div>
              {open === n.id && <Preview id={n.id} />}
            </div>
          );
        })}
        {list.data && list.data.items.length === 0 && <p className="muted">No emails yet. They appear here when a ticket is raised, a known issue changes or an outage is detected.</p>}
      </div>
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
  return <iframe title="email preview" sandbox="" srcDoc={q.data.body_html} className="mail-preview" />;
}
