import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, MessageBar, MessageBarBody } from "@fluentui/react-components";
import { api, Role } from "../api/client";
import { ROLE_LABEL } from "../api/auth";
import { ErrorBar, Kpi } from "./common";

interface ActiveSession { id: number; user_id: string; display_name: string; email: string; role: Role; signed_in_at: string;
                          last_seen: string; expires_at: string; idle_ends_at: string; this_session: boolean }
interface SignInEvent { at: string; user_id: string; email: string; event: string; action: string; role: string; reason: string; by: string }
interface Sessions { auth_mode: string; idle_minutes: number; session_hours: number; active: ActiveSession[];
                     active_users: number; by_role: Record<Role, number>; events: SignInEvent[] }

const ROLE_COLOR: Record<Role, "brand" | "informative" | "subtle"> = { manager: "brand", admin: "informative", viewer: "subtle" };
const EVENT_COLOR: Record<string, "success" | "danger" | "subtle" | "warning"> = {
  "auth.login": "success", "auth.denied": "danger", "auth.logout": "subtle", "auth.session_ended": "warning" };

const time = (t: string) => new Date(t).toLocaleString();
function ago(t: string) {
  const m = Math.round((Date.now() - new Date(t).getTime()) / 60000);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : `${Math.floor(m / 60)} h ${m % 60} min ago`;
}

export default function Users() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["user-sessions"], queryFn: () => api.get<Sessions>("/users/sessions"),
                       refetchInterval: 30_000 });
  const end = useMutation({
    mutationFn: (id: number) => api.post(`/users/sessions/${id}/end`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["user-sessions"] }),
  });
  const d = q.data;
  return (
    <>
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Users</h2>
        <p className="muted">Who is signed in to the console now, and recent sign-in activity. Refreshes every 30 seconds.</p>
        {d && d.auth_mode !== "login" && (
          <MessageBar intent="info"><MessageBarBody>
            The login page is off in this environment (GENIE_AUTH_MODE={d.auth_mode}), so no sessions are recorded.
          </MessageBarBody></MessageBar>
        )}
        <ErrorBar error={q.error || end.error} />
        {d && (
          <div className="kpis">
            <Kpi label="Signed in now" value={d.active_users} />
            <Kpi label="Managers" value={d.by_role.manager} />
            <Kpi label="Admins (L2 / bot team)" value={d.by_role.admin} />
            <Kpi label="Viewers" value={d.by_role.viewer} />
          </div>
        )}
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Signed in now</h3>
        {d && <p className="muted">A session ends after {d.session_hours} h, or after {d.idle_minutes} min without activity.</p>}
        <table className="t">
          <thead><tr><th>User</th><th>Role</th><th>Signed in</th><th>Last activity</th><th>Session ends</th><th /></tr></thead>
          <tbody>
            {d?.active.map((s) => (
              <tr key={s.id}>
                <td><strong>{s.display_name}</strong> <span className="muted mono">{s.user_id}</span>
                  {s.email && <div className="small"><a href={`mailto:${s.email}`}>{s.email}</a></div>}
                  {s.this_session && <> <Badge appearance="outline">you</Badge></>}</td>
                <td><Badge appearance="tint" color={ROLE_COLOR[s.role]}>{ROLE_LABEL[s.role]}</Badge></td>
                <td>{time(s.signed_in_at)}</td>
                <td>{ago(s.last_seen)}</td>
                <td>{time(new Date(Math.min(new Date(s.expires_at).getTime(), new Date(s.idle_ends_at).getTime())).toISOString())}</td>
                <td>{!s.this_session && (
                  <Button size="small" disabled={end.isPending}
                          onClick={() => window.confirm(`Sign out ${s.display_name}? They will see the login page on their next click.`) && end.mutate(s.id)}>
                    Sign out</Button>)}</td>
              </tr>
            ))}
            {d && d.active.length === 0 && <tr><td colSpan={6} className="muted">Nobody is signed in.</td></tr>}
          </tbody>
        </table>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Recent sign-in activity (7 days)</h3>
        <table className="t">
          <thead><tr><th>When</th><th>User</th><th>Event</th><th>Details</th></tr></thead>
          <tbody>
            {d?.events.map((e, i) => (
              <tr key={i}>
                <td>{time(e.at)}</td>
                <td><span className="mono">{e.user_id}</span>{e.email && <div className="small muted">{e.email}</div>}</td>
                <td><Badge appearance="tint" color={EVENT_COLOR[e.action] ?? "subtle"}>{e.event}</Badge></td>
                <td className="muted">{e.role && `role ${e.role}`}{e.reason}{e.action === "auth.session_ended" && `by ${e.by}`}</td>
              </tr>
            ))}
            {d && d.events.length === 0 && <tr><td colSpan={4} className="muted">No sign-in activity yet.</td></tr>}
          </tbody>
        </table>
      </div>
    </>
  );
}
