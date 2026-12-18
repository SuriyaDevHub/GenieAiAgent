import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Badge, Button, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle, MessageBar, MessageBarBody,
  Spinner, Tab, TabList, Textarea,
} from "@fluentui/react-components";
import { Checkmark16Filled, Circle16Regular } from "@fluentui/react-icons";
import { api } from "../api/client";
import { ErrorBar } from "./common";

interface Doc {
  state?: string; title?: string; message?: string; user_steps?: string[]; owner?: string; ai_generated?: boolean; answered_by?: string;
  rerun?: { allowed?: boolean; mode?: string; reason?: string }; ticket?: { recommended?: boolean; auto_submit?: boolean; key?: string | null };
  dependency_incident?: { dependency?: string } | null; shadow?: boolean;
  user_view?: { what?: string; who?: string; steps?: string[]; next?: string };
}
interface Pc {
  id: string; name: string; user: string; task: string; team: string; phase: string; busy: boolean; lines: string[]; doc: Doc | null;
  countdown: number | null; blocked: { name: string; message: string; eta?: string | null }[] | null; history: { at: string; text: string }[];
  scenario: string | null; answer_s: number | null; error?: string | null; run_id: string; can_rerun: boolean;
}
interface Act { id: string; title: string; story: string; say: string[]; users: string[] }
interface Overview {
  allowed: boolean; env?: string; poller_running?: boolean; jira?: boolean; mail?: string; shadow?: boolean; session_started?: string;
  personas?: Pc[]; acts?: Act[];
}
interface Check { label: string; done: boolean; detail: string; link: string; action: string }
interface Step { at: string; step: string; text: string; link?: string; email_id?: number }
interface Mail { id: number; kind: string; to: string; team: boolean; subject: string; status: string; at: string }

const time = (s: string) => (s ? new Date(s).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "");

export default function LiveDemo() {
  const qc = useQueryClient();
  const ov = useQuery({ queryKey: ["demo"], queryFn: () => api.get<Overview>("/demo"), refetchInterval: 1500 });
  const [act, setAct] = useState("1");
  const [follow, setFollow] = useState("asha");
  const [mail, setMail] = useState<number | null>(null);
  const checks = useQuery({ queryKey: ["demo-act", act], queryFn: () => api.get<{ checks: Check[] }>(`/demo/acts/${act}`),
                            refetchInterval: 2000, enabled: !!ov.data?.allowed });
  const journey = useQuery({ queryKey: ["demo-journey", follow], queryFn: () => api.get<{ steps: Step[] }>(`/demo/users/${follow}/journey`),
                             refetchInterval: 3000, enabled: !!ov.data?.allowed });
  const mails = useQuery({ queryKey: ["demo-mails"], queryFn: () => api.get<{ items: Mail[] }>("/demo/emails"),
                           refetchInterval: 4000, enabled: !!ov.data?.allowed });
  const refresh = () => { qc.invalidateQueries({ queryKey: ["demo"] }); qc.invalidateQueries({ queryKey: ["demo-act"] }); };
  const start = useMutation({ mutationFn: (id: string) => api.post(`/demo/acts/${id}/start`), onSuccess: refresh });
  const reset = useMutation({ mutationFn: () => api.post("/demo/reset"), onSuccess: () => { refresh(); qc.invalidateQueries({ queryKey: ["demo-mails"] }); } });
  const jira = useMutation({ mutationFn: () => api.post("/integrations/run"), onSuccess: refresh });
  const userAct = useMutation({ mutationFn: (a: { pid: string; action: string; comments?: string; urgency?: string }) =>
    api.post(`/demo/users/${a.pid}/action`, a), onSuccess: refresh });

  const o = ov.data;
  if (o && !o.allowed) return <div className="card"><MessageBar intent="info"><MessageBarBody>The live demo is available in DEV and UAT only.</MessageBarBody></MessageBar></div>;
  const a = o?.acts?.find((x) => x.id === act);
  const busy = (o?.personas ?? []).some((p) => p.busy);
  const doAction = (c: Check) => {
    if (c.action === "check_jira") jira.mutate();
    else if (c.action.startsWith("start:")) userAct.mutate({ pid: c.action.slice(6), action: "start" });
  };

  return (
    <div className="demo">
      <div className="card demo-status">
        <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          <b>Live demo</b>
          <span className="muted">Three users' PCs, played in real time against this Genie Pulse: S3 mailbox, poller, Jira and e-mail are all real.</span>
          <span style={{ flex: 1 }} />
          {o && <>
            <Badge appearance="tint" color={o.shadow ? "warning" : "success"}>{o.shadow ? "Pilot: Shadow" : "Pilot: Live"}</Badge>
            <Badge appearance="tint" color={o.poller_running ? "success" : "informative"}>{o.poller_running ? "Poller running" : "Poller off – the demo hands files over"}</Badge>
            <Badge appearance="tint" color={o.jira ? "success" : "warning"}>{o.jira ? "Jira connected" : "Jira off"}</Badge>
            <Badge appearance="tint" color="informative">Mail: {o.mail}</Badge>
          </>}
          <Button size="small" onClick={() => { if (confirm("Start a fresh demo? Open demo incidents are closed and demo known issues dismissed. Real data is not touched.")) reset.mutate(); }}
                  disabled={busy || reset.isPending}>Reset demo</Button>
        </div>
        {o?.shadow && <MessageBar intent="warning" style={{ marginTop: 8 }}><MessageBarBody>
          Pilot control is in <b>Shadow</b> mode, so users would see nothing. Switch to <Link to="/admin/pilot">Live</Link> for the demo.</MessageBarBody></MessageBar>}
        <ErrorBar error={ov.error || start.error || reset.error || userAct.error || jira.error} />
      </div>

      <TabList selectedValue={act} onTabSelect={(_, d) => setAct(String(d.value))}>
        {(o?.acts ?? []).map((x) => <Tab key={x.id} value={x.id}>{x.id === "x" ? "Extras" : `Act ${x.id} · ${x.title}`}</Tab>)}
      </TabList>

      {a && (
        <div className="card demo-act">
          <div className="card-head">
            <h2>{a.id === "x" ? a.title : `Act ${a.id} · ${a.title}`}</h2>
            <Button appearance="primary" onClick={() => start.mutate(a.id)} disabled={start.isPending || busy}>
              {busy ? "Running…" : `Start – ${a.users.join(", ")}`}</Button>
          </div>
          <p>{a.story}</p>
          {act === "3" && <p className="muted small">Close the Pricing API outage from Act 2 first, or GenieGuard will hold these runs back.</p>}
          <ul className="demo-say">{a.say.map((t) => <li key={t}>{t}</li>)}</ul>
        </div>
      )}

      <div className="demo-grid">
        <div className="demo-pcs">
          {(o?.personas ?? []).map((p) => <PcWindow key={p.id} p={p} onAction={(action, extra) => userAct.mutate({ pid: p.id, action, ...extra })} />)}
        </div>
        <div className="demo-side">
          <div className="card">
            <h3>What Genie Pulse did</h3>
            <ul className="demo-checks">
              {(checks.data?.checks ?? []).map((c) => (
                <li key={c.label} className={c.done ? "done" : ""}>
                  {c.done ? <Checkmark16Filled className="ok" /> : <Circle16Regular />}
                  <span>
                    {c.link ? <Link to={c.link}>{c.label}</Link> : c.label}
                    {c.detail && <span className="muted"> · {c.detail}</span>}
                    {c.action && !c.done && <> <Button size="small" appearance="subtle" onClick={() => doAction(c)} disabled={jira.isPending}>
                      {c.action === "check_jira" ? (jira.isPending ? "Checking Jira…" : "Check Jira now") : "Asha starts the task again"}</Button></>}
                  </span>
                </li>))}
            </ul>
          </div>
          <div className="card">
            <div className="card-head"><h3>Follow a user</h3>
              <TabList size="small" selectedValue={follow} onTabSelect={(_, d) => setFollow(String(d.value))}>
                {(o?.personas ?? []).map((p) => <Tab key={p.id} value={p.id}>{p.name}</Tab>)}
              </TabList></div>
            <p className="muted small">The employee number travels from the log upload to the incident, the known issue and the e-mails. Jira gets the number of users only.</p>
            <ol className="demo-journey">
              {(journey.data?.steps ?? []).map((s, n) => (
                <li key={n}><span className="t">{time(s.at)}</span> <b>{s.step}</b> · {s.link ? <Link to={s.link}>{s.text}</Link> : s.text}
                  {s.email_id && <> <Button size="small" appearance="subtle" onClick={() => setMail(s.email_id!)}>Preview</Button></>}</li>))}
              {!journey.data?.steps?.length && <li className="muted">Nothing yet in this demo session.</li>}
            </ol>
          </div>
          <div className="card">
            <h3>E-mails in this session</h3>
            <p className="muted small">In DEV, users are never e-mailed – their e-mails are previews. Team e-mails go to the Prod Support mailbox.</p>
            <table className="t"><tbody>
              {(mails.data?.items ?? []).map((m) => (
                <tr key={m.id}><td className="small">{time(m.at)}</td><td>{m.team ? <Badge size="small" color="brand">Team</Badge> : m.to}</td>
                  <td><a href="#" onClick={(e) => { e.preventDefault(); setMail(m.id); }}>{m.subject}</a></td>
                  <td><Badge size="small" appearance="outline" color={m.status === "sent" ? "success" : m.status === "failed" ? "danger" : "informative"}>{m.status}</Badge></td></tr>))}
              {!mails.data?.items?.length && <tr><td className="muted">None yet.</td></tr>}
            </tbody></table>
          </div>
        </div>
      </div>
      {mail !== null && <MailPreview id={mail} onClose={() => setMail(null)} />}
    </div>
  );
}

function PcWindow({ p, onAction }: { p: Pc; onAction: (action: string, extra?: { comments?: string; urgency?: string }) => void }) {
  const [ticket, setTicket] = useState(false);
  const [comment, setComment] = useState("");
  const d = p.doc;
  const steps = d?.user_view?.steps ?? d?.user_steps ?? [];
  const canStart = !p.busy && ["idle", "done", "closed", "shadow", "unattended", "error", "no_answer"].includes(p.phase);
  return (
    <div className={`pc pc-${p.phase}`}>
      <div className="pc-bar"><b>GenieGuard</b><span>{p.name} · {p.user}</span><span className="pc-task">{p.task}</span></div>
      <div className="pc-body">
        {p.phase === "idle" && <p className="muted">Waiting for the next run.</p>}
        {(p.phase === "running" || p.phase === "hang") && <>
          <p><Spinner size="extra-tiny" /> Running the bot…</p>
          <pre className="pc-log">{p.lines.map((l, i) => <span key={i} className={/\[(ERROR|FATAL)\]/.test(l) ? "e" : /\[WARN/.test(l) ? "w" : ""}>{l}</span>)}</pre>
          {p.phase === "hang" && <MessageBar intent="warning"><MessageBarBody>No log activity – GenieGuard stops the bot in {p.countdown} s</MessageBarBody></MessageBar>}
        </>}
        {p.phase === "waiting" && <p><Spinner size="extra-tiny" /> Checking the problem… <span className="muted">(sent to Genie Pulse)</span></p>}
        {p.phase === "no_answer" && <p>No answer yet. <a href="#" onClick={(e) => e.preventDefault()}>Email support</a></p>}
        {p.phase === "blocked" && <>
          <MessageBar intent="warning"><MessageBarBody><b>{p.blocked?.[0]?.name} is down</b> – {p.blocked?.[0]?.message}. GenieGuard did not start the task.</MessageBarBody></MessageBar>
          <div className="pc-actions"><Button size="small" onClick={() => onAction("dismiss")}>Wait</Button>
            <Button size="small" appearance="subtle" onClick={() => onAction("run_anyway")}>Run anyway</Button></div>
        </>}
        {(p.phase === "answer" || p.phase === "fix_ready" || p.phase === "ticket" || p.phase === "closed") && d && <>
          {d.dependency_incident && <div className="pc-banner">System outage: {d.dependency_incident.dependency}</div>}
          {p.phase === "fix_ready" && <div className="pc-banner good">Message from Genie support</div>}
          <h4>{d.title}</h4>
          {d.ai_generated && <Badge size="small" color="warning">AI suggestion – not verified</Badge>}
          <p>{d.user_view?.what ?? d.message}</p>
          {steps.length > 0 && <ol className="pc-steps">{steps.map((s) => <li key={s}>{s}</li>)}</ol>}
          {d.user_view?.who && <p className="muted small">{d.user_view.who}</p>}
          {p.answer_s !== null && p.phase === "answer" && <p className="muted small">Answer in {p.answer_s} s</p>}
          {p.phase === "ticket" && <p className="ok-text">Ticket requested – Genie support has it.</p>}
          {p.phase === "closed" && <p className="muted small">Window closed. GenieGuard keeps checking for a fix.</p>}
          {(p.phase === "answer" || p.phase === "fix_ready") && !ticket && (
            <div className="pc-actions">
              {(p.phase === "fix_ready" || (d.rerun?.allowed && ["offer", "auto"].includes(d.rerun?.mode ?? "offer"))) && p.can_rerun &&
                <Button size="small" appearance="primary" onClick={() => onAction("rerun")}>Rerun</Button>}
              {p.phase === "answer" && d.rerun?.mode === "on_recovery" && <span className="muted small">Rerun is offered when the system is back.</span>}
              {p.phase === "answer" && d.ticket?.recommended && <Button size="small" onClick={() => setTicket(true)}>Raise ticket</Button>}
              <Button size="small" appearance="subtle" onClick={() => onAction("close")}>Close</Button>
            </div>)}
          {ticket && <div className="pc-ticket">
            <Textarea placeholder="Anything to add? (optional)" value={comment} onChange={(_, v) => setComment(v.value)} />
            <div className="pc-actions"><Button size="small" appearance="primary" onClick={() => { onAction("ticket", { comments: comment }); setTicket(false); }}>Send</Button>
              <Button size="small" appearance="subtle" onClick={() => setTicket(false)}>Cancel</Button></div></div>}
        </>}
        {p.phase === "shadow" && <p className="muted">Shadow mode – the user sees nothing. ({d?.title})</p>}
        {p.phase === "unattended" && <p>Overnight run – no window on the PC.<br /><span className="muted small">Genie Pulse: {d?.title}{d?.ticket?.auto_submit ? " · ticket requested automatically" : ""}</span></p>}
        {p.phase === "done" && <p className="ok-text">✓ The run worked.</p>}
        {p.phase === "error" && <MessageBar intent="error"><MessageBarBody>{p.error}</MessageBarBody></MessageBar>}
      </div>
      <div className="pc-foot">
        <ul>{p.history.slice(-3).map((h, i) => <li key={i}><span className="t">{time(h.at)}</span> {h.text}</li>)}</ul>
        {canStart && <Button size="small" appearance="subtle" onClick={() => onAction("start")}>Start the task</Button>}
      </div>
    </div>
  );
}

function MailPreview({ id, onClose }: { id: number; onClose: () => void }) {
  const q = useQuery({ queryKey: ["notification", id], queryFn: () => api.get<{ subject: string; body_html: string; targets: string[] }>(`/notifications/${id}`) });
  return (
    <Dialog open onOpenChange={(_, d) => { if (!d.open) onClose(); }}>
      <DialogSurface style={{ maxWidth: 760 }}>
        <DialogBody>
          <DialogTitle>{q.data?.subject ?? "E-mail"}</DialogTitle>
          <DialogContent>{q.data && <iframe title="e-mail" className="demo-mail" srcDoc={q.data.body_html} sandbox="" />}</DialogContent>
          <DialogActions><Button onClick={onClose}>Close</Button></DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}
