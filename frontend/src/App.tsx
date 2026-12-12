import { useEffect } from "react";
import { NavLink, Navigate, Route, Routes } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, Meta, Role } from "./api/client";
import { atLeast, resetSession, ROLE_LABEL, useMe } from "./api/auth";
import Login from "./pages/Login";
import LogLab from "./pages/LogLab";
import KbImports from "./pages/KbImports";
import KbDocuments from "./pages/KbDocuments";
import KbIndex from "./pages/KbIndex";
import KbSearch from "./pages/KbSearch";
import Placeholder from "./pages/Placeholder";
import AuditPage from "./pages/AuditPage";
import Incidents from "./pages/Incidents";
import IncidentDetail from "./pages/IncidentDetail";
import Outages from "./pages/Outages";
import IntakeUsage from "./pages/IntakeUsage";
import ReviewQueue from "./pages/ReviewQueue";
import Notifications from "./pages/Notifications";
import Integrations from "./pages/Integrations";
import Dashboard from "./pages/Dashboard";
import PilotControl from "./pages/PilotControl";
import Users from "./pages/Users";
import Bots from "./pages/Bots";

// [path, label, minimum role] – the server enforces the same rules (genie_ai/auth.py)
const NAV: (string | [string, string, Role])[] = [
  "Operations",
  ["/incidents", "Incidents", "viewer"], ["/outages", "Systems & outages", "viewer"],
  ["/intake", "Intake & AI cost", "admin"], ["/review", "Review queue", "admin"],
  ["/notifications", "Notifications", "admin"], ["/dashboard", "Dashboard", "viewer"],
  ["/pilot", "Pilot control", "manager"],
  "Preparation",
  ["/bots", "Bots & tasks", "admin"],
  ["/lab", "Log Lab", "admin"], ["/kb/imports", "Jira imports", "manager"], ["/kb/documents", "KB documents", "manager"],
  ["/kb/index", "Embeddings & index", "manager"], ["/kb/search", "Search test", "admin"],
  "Admin",
  ["/users", "Users", "manager"], ["/integrations", "Integrations", "admin"], ["/audit", "Audit log", "admin"],
];
const MIN_ROLE: Record<string, Role> = Object.fromEntries(
  NAV.filter((n): n is [string, string, Role] => typeof n !== "string").map(([p, , r]) => [p, r]));

export default function App() {
  const qc = useQueryClient();
  const me = useMe();
  useEffect(() => {
    const out = () => qc.invalidateQueries({ queryKey: ["me"] });
    window.addEventListener("genie:signed-out", out);
    return () => window.removeEventListener("genie:signed-out", out);
  }, [qc]);
  if (me.isLoading) return null;
  if (me.error instanceof ApiError && me.error.status === 401) return <Login />;
  if (me.error) return <div className="main"><div className="card">Cannot reach the service: {(me.error as Error).message}</div></div>;
  return <Shell role={me.data!.role} name={me.data!.display_name} loginMode={me.data!.auth_mode === "login"} />;
}

function Guard({ min, role, children }: { min: Role; role: Role; children: JSX.Element }) {
  return atLeast(role, min) ? children : <Placeholder title="Your role does not give access to this page" />;
}

function Shell({ role, name, loginMode }: { role: Role; name: string; loginMode: boolean }) {
  const qc = useQueryClient();
  const meta = useQuery({ queryKey: ["meta"], queryFn: () => api.get<Meta>("/meta") });
  const logout = useMutation({ mutationFn: () => api.post("/auth/logout"), onSettled: () => resetSession(qc) });
  const env = meta.data?.env ?? "dev";
  const page = (path: string, el: JSX.Element) => <Guard min={MIN_ROLE[path] ?? "viewer"} role={role}>{el}</Guard>;
  return (
    <div className="shell">
      <div className={`banner ${env}`}>
        <span>Genie AI Support Service · {env.toUpperCase()}
          {meta.data?.pilot_mode === "shadow" && <NavLink to={atLeast(role, "manager") ? "/pilot" : "#"} className="mode-pill">SHADOW MODE – users see nothing</NavLink>}</span>
        <span>
          {meta.data ? `v${meta.data.version} · embeddings: ${meta.data.embedding_provider}` : "connecting…"}
          {meta.data?.index_version ? ` · index v${meta.data.index_version}` : " · no index"}
          <span className="user-menu">{name} · {ROLE_LABEL[role]}
            {loginMode && <button onClick={() => logout.mutate()} disabled={logout.isPending}>Log out</button>}</span>
        </span>
      </div>
      <nav className="nav">
        {NAV.map((n) => typeof n === "string"
          ? <div className="section" key={n}>{n}</div>
          : atLeast(role, n[2]) && <NavLink key={n[0]} to={n[0]}>{n[1]}</NavLink>)}
      </nav>
      <main className="main">
        <Routes>
          <Route path="/" element={<Navigate to="/incidents" replace />} />
          <Route path="/incidents" element={page("/incidents", <Incidents />)} />
          <Route path="/incidents/:id" element={page("/incidents", <IncidentDetail />)} />
          <Route path="/outages" element={page("/outages", <Outages />)} />
          <Route path="/intake" element={page("/intake", <IntakeUsage />)} />
          <Route path="/review" element={page("/review", <ReviewQueue />)} />
          <Route path="/notifications" element={page("/notifications", <Notifications />)} />
          <Route path="/dashboard" element={page("/dashboard", <Dashboard />)} />
          <Route path="/pilot" element={page("/pilot", <PilotControl />)} />
          <Route path="/integrations" element={page("/integrations", <Integrations />)} />
          <Route path="/lab" element={page("/lab", <LogLab />)} />
          <Route path="/kb/imports" element={page("/kb/imports", <KbImports />)} />
          <Route path="/kb/documents" element={page("/kb/documents", <KbDocuments />)} />
          <Route path="/kb/index" element={page("/kb/index", <KbIndex />)} />
          <Route path="/kb/search" element={page("/kb/search", <KbSearch />)} />
          <Route path="/audit" element={page("/audit", <AuditPage />)} />
          <Route path="/users" element={page("/users", <Users />)} />
          <Route path="/bots" element={page("/bots", <Bots />)} />
          <Route path="*" element={<Placeholder title="Not found" />} />
        </Routes>
      </main>
    </div>
  );
}
