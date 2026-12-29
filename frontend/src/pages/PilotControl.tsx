import { fmt } from "../time";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle, Input, MessageBar,
         MessageBarBody, Switch } from "@fluentui/react-components";
import { api } from "../api/client";
import { ErrorBar } from "./common";

interface Controls { values: { pilot_mode: "shadow" | "live"; auto_rerun: boolean; ai_enabled: boolean; user_emails: boolean; jira_auto_create: boolean; ai_l2_share: number };
                     descriptions: Record<string, string>; ai?: { daily_cap: number; l2_used_last_24h: number } }
interface Check { group: string; label: string; status: "ok" | "warn" | "fail"; detail: string }
interface SignoffRow { key: string; owner: string; label: string; signed: boolean; signed_by: string; signed_at: string | null; note: string }
interface Readiness { checks: Check[]; signoffs: SignoffRow[]; fails: number; warnings: number; open_signoffs: number; ready_for_live: boolean }

const ICON = { ok: { i: "✓", c: "#0aac23", l: "OK" }, warn: { i: "!", c: "#c75000", l: "Check" }, fail: { i: "✕", c: "#dc3c3d", l: "Blocking" } };
const SWITCHES: { key: keyof Omit<Controls["values"], "pilot_mode" | "ai_l2_share">; label: string }[] = [
  { key: "auto_rerun", label: "Automatic reruns" },
  { key: "ai_enabled", label: "AI diagnosis" },
  { key: "user_emails", label: "Emails to bot users" },
  { key: "jira_auto_create", label: "Create Jira tickets automatically" },
];

export default function PilotControl() {
  const qc = useQueryClient();
  const ctl = useQuery({ queryKey: ["controls"], queryFn: () => api.get<Controls>("/pilot/controls") });
  const [live, setLive] = useState(false);
  const rd = useQuery({ queryKey: ["readiness", live], queryFn: () => api.get<Readiness>(`/pilot/readiness?live=${live}`) });
  const set = useMutation({
    mutationFn: ({ key, value }: { key: string; value: boolean | string | number }) => api.put(`/pilot/controls/${key}`, { value }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["controls"] }); qc.invalidateQueries({ queryKey: ["meta"] }); qc.invalidateQueries({ queryKey: ["readiness"] }); },
  });
  const [confirm, setConfirm] = useState<"shadow" | "live" | null>(null);
  const v = ctl.data?.values;
  const r = rd.data;
  const groups = r ? Array.from(new Set(r.checks.map((c) => c.group))) : [];

  return (
    <>
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Pilot control</h2>
        {v && (
          <div className="grid2">
            <div>
              <h3 style={{ marginTop: 0 }}>Mode</h3>
              <div className="row">
                <Badge size="extra-large" color={v.pilot_mode === "shadow" ? "warning" : "success"}>{v.pilot_mode === "shadow" ? "SHADOW" : "LIVE"}</Badge>
                {v.pilot_mode === "shadow"
                  ? <Button appearance="primary" onClick={() => setConfirm("live")}>Go live…</Button>
                  : <Button onClick={() => setConfirm("shadow")}>Back to shadow…</Button>}
              </div>
              <p className="muted">{v.pilot_mode === "shadow"
                ? "Runs are reported and diagnosed, but users see today's process only: no answers, reruns, outage warnings, Jira tickets or user emails. Review each incident (correct / wrong) to measure accuracy before going live."
                : "Users see answers in GenieGuard, safe reruns happen, tickets go to Jira and users are emailed."}</p>
              {r && v.pilot_mode === "shadow" && !r.ready_for_live && (
                <MessageBar intent="warning"><MessageBarBody>{r.fails} blocking checks and {r.open_signoffs} sign-offs open – see below.</MessageBarBody></MessageBar>)}
            </div>
            <div>
              <h3 style={{ marginTop: 0 }}>Kill switches</h3>
              {SWITCHES.map((s) => (
                <div key={s.key}>
                  <Switch checked={v[s.key]} label={s.label} disabled={set.isPending}
                          onChange={(_, d) => set.mutate({ key: s.key, value: d.checked })} />
                  <div className="muted" style={{ marginLeft: 44, marginTop: -6 }}>{ctl.data?.descriptions[s.key]}</div>
                </div>
              ))}
              <AiShare value={v.ai_l2_share} cap={ctl.data?.ai?.daily_cap} used={ctl.data?.ai?.l2_used_last_24h} busy={set.isPending} onSave={(n) => set.mutate({ key: "ai_l2_share", value: n })} />
              <p className="muted">Changes apply within seconds. GenieGuard picks up mode and reruns from the status file. To switch GenieGuard off completely, set <span className="mono">"Enabled": false</span> in GenieGuard.json.</p>
            </div>
          </div>
        )}
        <ErrorBar error={ctl.error ?? set.error} />
      </div>

      <div className="grid2">
        <div className="card">
          <div className="row">
            <h3 style={{ margin: 0 }}>Readiness checks</h3>
            <Button size="small" onClick={() => { setLive(true); qc.invalidateQueries({ queryKey: ["readiness"] }); }} disabled={rd.isFetching}>
              {rd.isFetching ? "Checking…" : "Run with connection tests"}</Button>
          </div>
          {r && <p className="muted">{r.fails} blocking · {r.warnings} to check{live ? " · connection tests included" : " · connection tests not run"}</p>}
          {groups.map((g) => (
            <div key={g}>
              <h4 style={{ marginBottom: 2 }}>{g}</h4>
              {r!.checks.filter((c) => c.group === g).map((c) => (
                <div key={c.label} className="check">
                  <span className="ic" style={{ color: ICON[c.status].c }} aria-label={ICON[c.status].l}>{ICON[c.status].i}</span>
                  <span>{c.label}{c.status !== "ok" && <strong> – {ICON[c.status].l.toLowerCase()}</strong>}<div className="muted">{c.detail}</div></span>
                </div>
              ))}
            </div>
          ))}
          <ErrorBar error={rd.error} />
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Go-live sign-offs</h3>
          <p className="muted">Things the software cannot check. All must be signed before going live.</p>
          {r?.signoffs.map((s) => <SignoffItem key={s.key} s={s} />)}
          <h3>Reports</h3>
          <div className="row">
            <Button as="a" href="/api/v1/pilot/report?days=1" target="_blank">Preview daily report</Button>
            <SendReport />
            <Button as="a" href="/api/v1/reports/incidents.csv?days=30">Download incidents (CSV)</Button>
          </div>
          <p className="muted">The daily report goes to Prod Support every morning. The CSV leaves out employee numbers and machine names, so it can go into the metrics pack.</p>
        </div>
      </div>

      <PcSimulatorKey />

      <Dialog open={confirm !== null} onOpenChange={(_, d) => !d.open && setConfirm(null)}>
        <DialogSurface>
          <DialogBody>
            <DialogTitle>{confirm === "live" ? "Go live?" : "Back to shadow mode?"}</DialogTitle>
            <DialogContent>
              {confirm === "live"
                ? <>Pilot users will start seeing answers in GenieGuard, safe reruns will happen and Jira tickets and emails will be created.
                    {r && !r.ready_for_live && <MessageBar intent="error" style={{ marginTop: 8 }}><MessageBarBody>Not ready: {r.fails} blocking checks, {r.open_signoffs} sign-offs open.</MessageBarBody></MessageBar>}</>
                : "Users go back to today's process straight away. Diagnosis continues in the background."}
            </DialogContent>
            <DialogActions>
              <Button onClick={() => setConfirm(null)}>Cancel</Button>
              <Button appearance="primary" onClick={() => { set.mutate({ key: "pilot_mode", value: confirm! }); setConfirm(null); }}>
                {confirm === "live" ? "Go live" : "Switch to shadow"}</Button>
            </DialogActions>
          </DialogBody>
        </DialogSurface>
      </Dialog>
    </>
  );
}

function SignoffItem({ s }: { s: SignoffRow }) {
  const qc = useQueryClient();
  const [note, setNote] = useState("");
  const sign = useMutation({ mutationFn: () => api.post(`/pilot/signoffs/${s.key}`, { note }), onSuccess: () => qc.invalidateQueries({ queryKey: ["readiness"] }) });
  const undo = useMutation({ mutationFn: () => api.del(`/pilot/signoffs/${s.key}`), onSuccess: () => qc.invalidateQueries({ queryKey: ["readiness"] }) });
  return (
    <div className="check">
      <span className="ic" style={{ color: s.signed ? "#0aac23" : "#8a8a8a" }}>{s.signed ? "✓" : "○"}</span>
      <span>
        {s.label} <span className="muted">· {s.owner}</span>
        {s.signed
          ? <div className="muted">Signed by {s.signed_by} on {fmt(s.signed_at)}{s.note ? ` – ${s.note}` : ""} · <a href="#" onClick={(e) => { e.preventDefault(); undo.mutate(); }}>withdraw</a></div>
          : <div className="row" style={{ marginTop: 4 }}>
              <Input size="small" placeholder="Note / evidence (optional)" value={note} onChange={(_, d) => setNote(d.value)} />
              <Button size="small" onClick={() => sign.mutate()} disabled={sign.isPending}>Sign</Button>
            </div>}
      </span>
    </div>
  );
}

function SendReport() {
  const send = useMutation({ mutationFn: () => api.post<{ notification_id: number | null }>("/pilot/report/send", {}) });
  return <Button onClick={() => send.mutate()} disabled={send.isPending}>{send.isSuccess ? "Queued ✓" : "Send report now"}</Button>;
}

interface SimKey { allowed: boolean; active: boolean; expires_at: string; created_by: string }

/** DEV / UAT: the key the Genie Bot PC simulator (tools/genie_pc_sim) uses instead of S3 keys on the test PC. */
function PcSimulatorKey() {
  const qc = useQueryClient();
  const st = useQuery({ queryKey: ["sim-pc-key"], queryFn: () => api.get<SimKey>("/sim-pc/admin/key") });
  const [shown, setShown] = useState<{ key: string; expires_at: string } | null>(null);
  const done = () => qc.invalidateQueries({ queryKey: ["sim-pc-key"] });
  const create = useMutation({ mutationFn: () => api.post<{ key: string; expires_at: string }>("/sim-pc/admin/key"),
                               onSuccess: (d) => { setShown(d); done(); } });
  const revoke = useMutation({ mutationFn: () => api.del("/sim-pc/admin/key"), onSuccess: () => { setShown(null); done(); } });
  const clean = useMutation({ mutationFn: () => api.post<{ deleted: number; not_deleted: number }>("/sim-pc/admin/cleanup") });
  const s = st.data;
  if (!s?.allowed) return null;
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>PC simulator key <Badge appearance="tint" color="warning">DEV / UAT only</Badge></h3>
      <p className="muted" style={{ marginTop: 0 }}>
        The Genie Bot PC simulator runs the real chain on a test PC – wrapper, GenieGuard and a fake bot, each its own program.
        It sends GenieGuard's files through Genie Pulse with this key, so the PC needs no S3 keys. Only test users 452xxxx,
        only the files in the GenieGuard contract, and every run is marked simulated. The key is valid for 12 hours.
      </p>
      <ErrorBar error={create.error || revoke.error || clean.error} />
      {shown && (
        <MessageBar intent="success" style={{ marginBottom: 8 }}>
          <MessageBarBody>
            Copy this key into the Genie Bot window on the test PC – it is shown only once:{" "}
            <code style={{ userSelect: "all" }}>{shown.key}</code> (valid until {fmt(shown.expires_at)})
          </MessageBarBody>
        </MessageBar>
      )}
      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
        <span>{s.active ? <>Active – created by {s.created_by}, valid until {fmt(s.expires_at)}</> : "No active key"}</span>
        <Button appearance="primary" onClick={() => create.mutate()} disabled={create.isPending}>
          {s.active ? "Replace key" : "Create key"}</Button>
        {s.active && <Button onClick={() => revoke.mutate()}>Revoke</Button>}
        <Button onClick={() => clean.mutate()} disabled={clean.isPending}>Delete the simulator's files</Button>
        {clean.data && <span className="muted">{clean.data.deleted} file(s) deleted{clean.data.not_deleted ? `, ${clean.data.not_deleted} left` : ""}</span>}
      </div>
    </div>
  );
}

function AiShare({ value, cap, used, busy, onSave }: { value: number; cap?: number; used?: number; busy: boolean; onSave: (n: number) => void }) {
  const [txt, setTxt] = useState(String(value));
  const n = Number(txt);
  const ok = Number.isInteger(n) && n >= 5 && n <= 80;
  return (
    <div className="ai-share">
      <h4>AI share for L2 advice</h4>
      <div className="row">
        <Input type="number" min={5} max={80} step={5} value={txt} onChange={(_, d) => setTxt(d.value)} style={{ width: 90 }}
               aria-label="AI share for L2 advice in percent" contentAfter={<span>%</span>} />
        <Button size="small" appearance="primary" disabled={!ok || n === value || busy} onClick={() => onSave(n)}>Save</Button>
        {n !== value && <Button size="small" appearance="subtle" onClick={() => setTxt(String(value))}>Cancel</Button>}
      </div>
      <div className="muted small">
        {cap ? <>{(ok ? n : value)}% of {cap.toLocaleString()} tokens a day = about <b>{Math.round(cap * (ok ? n : value) / 100).toLocaleString()} tokens</b>, roughly {Math.floor(cap * (ok ? n : value) / 100 / 1100)} knowledge articles a day. </> : null}
        {used != null && <>Used in the last 24 hours: {used.toLocaleString()} tokens. </>}
        Used by cause &amp; fix suggestions, code fixes and “same problem?” checks. The rest of the cap stays for diagnosing users' failures.
        Default 20%, allowed 5–80%. Raise it for a one-time run (for example all one-offs), then set it back.
      </div>
      {!ok && <div className="warn-line small">Enter a whole number from 5 to 80.</div>}
      {ok && n > 50 && <div className="warn-line small">Above 50%, a busy day could leave little AI for diagnosing users' failures (they still get rules and past tickets).</div>}
    </div>
  );
}
