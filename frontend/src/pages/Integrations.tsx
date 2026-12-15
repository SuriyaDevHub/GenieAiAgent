import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Input, MessageBar, MessageBarBody } from "@fluentui/react-components";
import { api } from "../api/client";
import { ErrorBar, Kpi } from "./common";

interface Status {
  env: string;
  jira: { enabled: boolean; base_url: string; project: string; auth: string; credentials_set: boolean;
          epic: string; epic_link_field: string; username: string; create_mode: string;
          link_duplicates: boolean; attach_raw_log: boolean; add_watcher: boolean; sync_interval_s: number;
          tickets: Record<string, number>; failed_requests: number };
  email: { provider: string; sender: string; configured: boolean; env: string; test_users: string[]; prod_support_email: string; endpoint?: string; cc?: string[]; outbox: Record<string, number> };
  directory: { provider: string; cache_hours: number };
  worker: { running: boolean; last_run: string | null; last_error: string | null; last_sync: string | null };
  secrets: { source: "genie_auth" | "env"; url_set: boolean; psid_mode: "service" | "login_user"; psid_known: boolean;
             secrets: { setting: string; passkey: string; state: string; fetched_at: string | null; error: string }[] };
  storage: { backend: string; bucket: string; prefix: string; log_bucket: string; log_prefix: string;
             log_key_pattern: string; explicit_keys: boolean };
}

const STATE = { ok: "success", error: "danger", waiting: "warning" } as const;

const yes = (b: boolean) => (b ? <Badge color="success">on</Badge> : <Badge appearance="outline">off</Badge>);

export default function Integrations() {
  const qc = useQueryClient();
  const st = useQuery({ queryKey: ["integrations"], queryFn: () => api.get<Status>("/integrations/status"), refetchInterval: 15000 });
  const run = useMutation({ mutationFn: () => api.post("/integrations/run", {}), onSuccess: () => qc.invalidateQueries() });
  const jiraTest = useMutation({ mutationFn: () => api.post<{ ok: boolean; error?: string; account?: string; project?: string; issue_types?: string[];
    epic?: { key: string; summary: string; type: string; status: string } | null;
    fields_check?: { checked: boolean; problems: string[]; note?: string } }>("/integrations/jira/test", {}) });
  const [to, setTo] = useState("");
  const mail = useMutation({ mutationFn: () => api.post<{ status: string; recipients?: string[]; error?: string }>("/integrations/email/test", { to }),
                             onSuccess: () => qc.invalidateQueries({ queryKey: ["integrations"] }) });
  const [uid, setUid] = useState("");
  const dir = useMutation({ mutationFn: () => api.post<{ ok: boolean; found?: boolean; email?: string; name?: string; error?: string }>("/integrations/directory/test", { user_id: uid }) });
  const refresh = useMutation({ mutationFn: () => api.post("/integrations/secrets/refresh", {}),
                                onSuccess: () => qc.invalidateQueries({ queryKey: ["integrations"] }) });
  const s = st.data;
  if (!s) return <ErrorBar error={st.error} />;
  return (
    <>
      <div className="card">
        <div className="row">
          <h2 style={{ margin: 0 }}>Integrations</h2>
          <Badge appearance="outline">{s.worker.running ? "worker running" : "worker stopped – no Jira, e-mail or log intake configured"}</Badge>
          <Button onClick={() => run.mutate()} disabled={run.isPending}>Run now (tickets, Jira sync, emails)</Button>
        </div>
        <p className="muted">Last run {s.worker.last_run ? new Date(s.worker.last_run).toLocaleString() : "never"}
          {s.worker.last_sync ? ` · last Jira sync ${new Date(s.worker.last_sync).toLocaleString()}` : ""}</p>
        {s.worker.last_error && <MessageBar intent="warning"><MessageBarBody>{s.worker.last_error}</MessageBarBody></MessageBar>}
        <ErrorBar error={run.error} />
      </div>

      <div className="grid2">
        <div className="card">
          <div className="row">
            <h3 style={{ margin: 0 }}>Credentials (Genie Auth)</h3>
            {s.secrets.source === "genie_auth" &&
              <Button size="small" onClick={() => refresh.mutate()} disabled={refresh.isPending}>Fetch again</Button>}
          </div>
          {s.secrets.source === "env" ? (
            <p className="muted">No passkeys configured – secrets come from the service environment (GENIE_PASSKEYS not set).</p>
          ) : (
            <>
              <p className="muted">
                Secret settings are fetched by passkey with {s.secrets.psid_mode === "service"
                  ? "the service account PSID" : "the PSID of the user signed in to the console"}
                {s.secrets.psid_known ? "" : " – nobody has signed in yet"}. Values are never shown.
              </p>
              <table className="t">
                <thead><tr><th>Setting</th><th>Passkey</th><th>State</th><th>Fetched</th></tr></thead>
                <tbody>{s.secrets.secrets.map((x) => (
                  <tr key={x.setting}><td className="mono">{x.setting}</td><td className="mono">{x.passkey}</td>
                    <td><Badge color={STATE[x.state as keyof typeof STATE] ?? "subtle"}>{x.state}</Badge>
                      {x.error && <div className="muted small">{x.error}</div>}</td>
                    <td>{x.fetched_at ? new Date(x.fetched_at).toLocaleString() : "–"}</td></tr>))}
                </tbody>
              </table>
            </>
          )}
          <ErrorBar error={refresh.error} />
        </div>
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Storage (S3)</h3>
          <table className="t"><tbody>
            <tr><td>Service bucket</td><td className="mono">{s.storage.backend === "s3" ? `${s.storage.bucket}/${s.storage.prefix}` : "local folder (dev)"}</td></tr>
            <tr><td>Bot log bucket (read only)</td><td className="mono">{s.storage.backend === "s3" ? s.storage.log_bucket : "local folder (dev)"}</td></tr>
            <tr><td>Log path</td><td className="mono">{s.storage.log_prefix}{s.storage.log_key_pattern}</td></tr>
            <tr><td>Keys</td><td>{s.storage.explicit_keys ? "access key from settings / Genie Auth" : "default AWS chain (role / profile)"}</td></tr>
          </tbody></table>
        </div>
      </div>

      <div className="grid2">
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Jira (Genie L2 tickets)</h3>
          <table className="t"><tbody>
            <tr><th>Enabled</th><td>{yes(s.jira.enabled)}</td></tr>
            <tr><th>Server / project</th><td>{s.jira.base_url || "–"} · {s.jira.project || "–"}</td></tr>
            <tr><th>Epic</th><td>{s.jira.epic ? `${s.jira.epic} (via ${s.jira.epic_link_field})` : "none – tickets are not linked to an epic"}</td></tr>
            <tr><th>Login</th><td>{s.jira.auth === "pat" ? "Personal access token" : `Username + password${s.jira.username ? ` (${s.jira.username})` : ""}`} · {s.jira.credentials_set ? "set" : <Badge color="danger">missing</Badge>}</td></tr>
            <tr><th>Creating tickets</th><td>{s.jira.create_mode === "auto" ? "Automatically after the user submits" : "After Genie L2 approves in the console"}</td></tr>
            <tr><th>Link duplicates</th><td>{yes(s.jira.link_duplicates)}</td></tr>
            <tr><th>Attach unmasked log</th><td>{yes(s.jira.attach_raw_log)}</td></tr>
            <tr><th>User as watcher</th><td>{yes(s.jira.add_watcher)}</td></tr>
            <tr><th>Status sync</th><td>every {Math.round(s.jira.sync_interval_s / 60)} min</td></tr>
          </tbody></table>
          <div className="row" style={{ marginTop: 8 }}>
            <Kpi label="Open tickets" value={(s.jira.tickets.new ?? 0) + (s.jira.tickets.indeterminate ?? 0)} />
            <Kpi label="Resolved" value={s.jira.tickets.done ?? 0} />
            <Kpi label="Failed to create" value={s.jira.failed_requests} />
          </div>
          <Button style={{ marginTop: 8 }} onClick={() => jiraTest.mutate()} disabled={jiraTest.isPending}>Test Jira connection</Button>
          {jiraTest.data && <MessageBar intent={jiraTest.data.ok ? "success" : "error"}><MessageBarBody>
            {jiraTest.data.ok ? `Connected as ${jiraTest.data.account} · project "${jiraTest.data.project}" · issue types: ${jiraTest.data.issue_types?.join(", ")}` +
              (jiraTest.data.epic ? ` · epic ${jiraTest.data.epic.key} "${jiraTest.data.epic.summary}" (${jiraTest.data.epic.type}, ${jiraTest.data.epic.status})` : "") : jiraTest.data.error}
          </MessageBarBody></MessageBar>}
          {jiraTest.data?.ok && jiraTest.data.fields_check?.checked && (
            <MessageBar intent={jiraTest.data.fields_check.problems.length ? "warning" : "success"} style={{ marginTop: 6 }}><MessageBarBody>
              {jiraTest.data.fields_check.problems.length
                ? <>Ticket fields – creating a ticket would fail:<ul style={{ margin: "4px 0 0 16px" }}>
                    {jiraTest.data.fields_check.problems.map((p) => <li key={p}>{p}</li>)}</ul></>
                : "Ticket fields OK – everything the project requires on create is filled in."}
            </MessageBarBody></MessageBar>)}
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Email</h3>
          <table className="t"><tbody>
            <tr><th>Mode</th><td>{{ none: "Off", log: "Log only – emails are shown in Notifications but not sent", graph: "Sending via Microsoft Graph", ews: "Sending from the shared Outlook mailbox (Exchange Web Services)" }[s.email.provider]}</td></tr>
            {s.email.provider === "ews" && <tr><th>Exchange endpoint</th><td>{s.email.endpoint}</td></tr>}
            <tr><th>Sender mailbox</th><td>{s.email.sender || "–"} {["graph", "ews"].includes(s.email.provider) && !s.email.configured && <Badge color="danger">incomplete</Badge>}</td></tr>
            <tr><th>Genie team / L2 (To)</th><td>{s.email.prod_support_email || <Badge color="warning">not set</Badge>}</td></tr>
            <tr><th>Genie team / L2 (Cc)</th><td>{s.email.cc?.length ? s.email.cc.join(", ") : "–"}</td></tr>
            <tr><th>Who gets mail here</th><td>
              <div>Genie team (To + Cc): <b>always</b></div>
              <div>Bot users and system owners: <b>{s.email.env === "dev" ? "never – preview only in Notifications"
                : s.email.env === "uat" ? "only the UAT test users below – others get a preview"
                : "yes – unless shadow mode is on or user e-mails are switched off (Pilot control)"}</b></div>
              {s.email.env === "uat" && <div className="muted">UAT test users: {s.email.test_users.length ? s.email.test_users.join(", ") : "none – set GENIE_UAT_TEST_USERS"}</div>}
            </td></tr>
            <tr><th>Outbox</th><td>{Object.entries(s.email.outbox).map(([k, v]) => `${k}: ${v}`).join(" · ") || "empty"}</td></tr>
          </tbody></table>
          <div className="row" style={{ marginTop: 8 }}>
            <Input placeholder="name@company.com" value={to} onChange={(_, d) => setTo(d.value)} />
            <Button onClick={() => mail.mutate()} disabled={!to.includes("@") || mail.isPending}>Send test email</Button>
          </div>
          {mail.data && <MessageBar intent={["sent", "logged"].includes(mail.data.status) ? "success" : "warning"}><MessageBarBody>
            {mail.data.status}{mail.data.recipients?.length ? ` → ${mail.data.recipients.join(", ")}` : ""}{mail.data.error ? ` · ${mail.data.error}` : ""}
          </MessageBarBody></MessageBar>}
          <ErrorBar error={mail.error} />

          <h3>User directory</h3>
          <p className="muted">Employee number → email ({s.directory.provider === "none" ? "off – users get no email" : s.directory.provider === "ews" ? "Exchange directory, via the shared mailbox account" : s.directory.provider}, cached {s.directory.cache_hours} h).</p>
          <div className="row">
            <Input placeholder="Employee number" value={uid} onChange={(_, d) => setUid(d.value)} />
            <Button onClick={() => dir.mutate()} disabled={!uid || dir.isPending}>Look up</Button>
          </div>
          {dir.data && <MessageBar intent={dir.data.ok && dir.data.found ? "success" : "warning"}><MessageBarBody>
            {dir.data.ok ? (dir.data.found ? `${dir.data.name} <${dir.data.email}>` : "Not found (or more than one match)") : dir.data.error}
          </MessageBarBody></MessageBar>}
        </div>
      </div>
    </>
  );
}
