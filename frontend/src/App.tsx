import { useEffect } from "react";
import { NavLink, Navigate, Outlet, Route, Routes, useLocation } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, Meta, Role } from "./api/client";
import { atLeast, resetSession, ROLE_LABEL, useMe } from "./api/auth";
import Login from "./pages/Login";
import LogLab from "./pages/LogLab";
import KbImports from "./pages/KbImports";
import KbReview from "./pages/KbReview";
import KbIndex from "./pages/KbIndex";
import KbSearch from "./pages/KbSearch";
import Placeholder from "./pages/Placeholder";
import AuditPage from "./pages/AuditPage";
import Incidents from "./pages/Incidents";
import IncidentDetail from "./pages/IncidentDetail";
import Outages from "./pages/Outages";
import ReviewQueue from "./pages/ReviewQueue";
import KnownIssues from "./pages/KnownIssues";
import Notifications from "./pages/Notifications";
import Integrations from "./pages/Integrations";
import Dashboard from "./pages/Dashboard";
import PilotControl from "./pages/PilotControl";
import Users from "./pages/Users";
import Bots from "./pages/Bots";
import FetchLogs from "./pages/FetchLogs";
import UsageCost from "./pages/UsageCost";
import Rules from "./pages/Rules";
import { SectionHeader, SubPage } from "./pages/Section";
import { ArrowDownload24Regular, BookDatabase24Regular, Home24Regular, Settings24Regular, Warning24Regular } from "@fluentui/react-icons";

// The console has five sections; each holds at most a few tabs. Minimum roles match the server (genie_ai/auth.py).
interface Section { path: string; label: string; purpose: string; icon: JSX.Element; tabs: SubPage[] }
const SECTIONS: Section[] = [
  { path: "/home", label: "Home", icon: <Home24Regular />, purpose: "How the AI support service is doing – answers, tickets avoided, outages.",
    tabs: [{ path: "/home", label: "Overview", min: "viewer" }] },
  { path: "/incidents", label: "Incidents", icon: <Warning24Regular />, purpose: "Every failed bot run, its diagnosis and what happened next.",
    tabs: [{ path: "/incidents", label: "All incidents", min: "viewer" }, { path: "/incidents/known", label: "Known issues", min: "viewer" },
           { path: "/incidents/review", label: "Needs review", min: "admin" },
           { path: "/incidents/outages", label: "Systems & outages", min: "viewer" }, { path: "/incidents/notifications", label: "Notifications", min: "admin" }] },
  { path: "/intake", label: "Log intake", icon: <ArrowDownload24Regular />, purpose: "Fetch bot logs from S3, try a single log, and manage bots and tasks.",
    tabs: [{ path: "/intake/fetch", label: "Fetch logs", min: "admin" }, { path: "/intake/lab", label: "Try a log", min: "admin" },
           { path: "/intake/bots", label: "Bots & tasks", min: "admin" }, { path: "/intake/rules", label: "Known-error rules", min: "admin" }] },
  { path: "/kb", label: "Knowledge base", icon: <BookDatabase24Regular />, purpose: "Past Jira tickets the AI learns from: import → review → build index → test.",
    tabs: [{ path: "/kb/imports", label: "1 · Import Jira", min: "manager" }, { path: "/kb/review", label: "2 · Review fixes", min: "admin" },
           { path: "/kb/index", label: "3 · Build index", min: "manager" }, { path: "/kb/search", label: "4 · Test search", min: "admin" }] },
  { path: "/admin", label: "Admin", icon: <Settings24Regular />, purpose: "Connections, pilot switches, cost, users and the audit trail.",
    tabs: [{ path: "/admin/integrations", label: "Integrations", min: "admin" }, { path: "/admin/pilot", label: "Pilot control", min: "manager" },
           { path: "/admin/usage", label: "AI usage & cost", min: "admin" }, { path: "/admin/users", label: "Users", min: "manager" },
           { path: "/admin/audit", label: "Audit log", min: "admin" }] },
];
const MIN_ROLE: Record<string, Role> = Object.fromEntries(SECTIONS.flatMap((s) => s.tabs.map((t) => [t.path, t.min])));
const firstTab = (s: Section, role: Role) => s.tabs.find((t) => atLeast(role, t.min));
// Old addresses (bookmarks, emails) keep working.
const MOVED: Record<string, string> = {
  "/dashboard": "/home", "/outages": "/incidents/outages", "/review": "/incidents/review", "/notifications": "/incidents/notifications",
  "/intake": "/intake/fetch", "/lab": "/intake/lab", "/bots": "/intake/bots", "/integrations": "/admin/integrations",
  "/pilot": "/admin/pilot", "/users": "/admin/users", "/audit": "/admin/audit", "/kb": "/kb/imports", "/kb/documents": "/kb/review", "/admin": "/admin/integrations",
};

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

function SectionPage({ section }: { section: Section }) {
  return (<><SectionHeader title={section.label} purpose={section.purpose} tabs={section.tabs} /><Outlet /></>);
}

function Shell({ role, name, loginMode }: { role: Role; name: string; loginMode: boolean }) {
  const qc = useQueryClient();
  const loc = useLocation();
  const meta = useQuery({ queryKey: ["meta"], queryFn: () => api.get<Meta>("/meta") });
  const logout = useMutation({ mutationFn: () => api.post("/auth/logout"), onSettled: () => resetSession(qc) });
  const env = meta.data?.env ?? "dev";
  const page = (path: string, el: JSX.Element) => <Guard min={MIN_ROLE[path] ?? "viewer"} role={role}>{el}</Guard>;
  const sec = (path: string) => SECTIONS.find((x) => x.path === path)!;
  return (
    <div className="shell">
      <div className={`banner ${env}`}>
        <span className="brand"><b>Genie AI Support</b><span className="env-chip">{env.toUpperCase()}</span>
          {meta.data?.pilot_mode === "shadow" && <NavLink to={atLeast(role, "manager") ? "/admin/pilot" : "#"} className="mode-pill">SHADOW MODE – users see nothing</NavLink>}</span>
        <span>
          {meta.data ? `v${meta.data.version}` : "connecting…"}
          {meta.data?.index_version ? ` · KB v${meta.data.index_version} (${meta.data.index_docs ?? 0} docs)`
            : <span title={meta.data?.index_status?.reason}>{meta.data?.index_status?.state === "not_built" ? " · no KB yet" : " · KB not loaded"}</span>}
          <span className="user-menu">{name} · {ROLE_LABEL[role]}
            {loginMode && <button onClick={() => logout.mutate()} disabled={logout.isPending}>Log out</button>}</span>
        </span>
      </div>
      <nav className="nav" aria-label="Sections">
        {SECTIONS.map((x) => {
          const first = firstTab(x, role);
          if (!first) return null;
          const active = loc.pathname === x.path || loc.pathname.startsWith(x.path + "/");
          return <NavLink key={x.path} to={first.path} className={active ? "active" : ""}>{x.icon}<span>{x.label}</span></NavLink>;
        })}
      </nav>
      <main className="main">
        <Routes>
          <Route path="/" element={<Navigate to="/home" replace />} />
          {Object.entries(MOVED).map(([from, to]) => <Route key={from} path={from} element={<Navigate to={to} replace />} />)}
          <Route element={<SectionPage section={sec("/home")} />}>
            <Route path="/home" element={page("/home", <Dashboard />)} />
          </Route>
          <Route element={<SectionPage section={sec("/incidents")} />}>
            <Route path="/incidents" element={page("/incidents", <Incidents />)} />
            <Route path="/incidents/known" element={page("/incidents/known", <KnownIssues />)} />
            <Route path="/incidents/review" element={page("/incidents/review", <ReviewQueue />)} />
            <Route path="/incidents/outages" element={page("/incidents/outages", <Outages />)} />
            <Route path="/incidents/notifications" element={page("/incidents/notifications", <Notifications />)} />
          </Route>
          <Route path="/incidents/:id" element={page("/incidents", <IncidentDetail />)} />
          <Route path="/incidents/known/:id" element={page("/incidents/known", <KnownIssues />)} />
          <Route element={<SectionPage section={sec("/intake")} />}>
            <Route path="/intake/fetch" element={page("/intake/fetch", <FetchLogs />)} />
            <Route path="/intake/lab" element={page("/intake/lab", <LogLab />)} />
            <Route path="/intake/bots" element={page("/intake/bots", <Bots />)} />
            <Route path="/intake/rules" element={page("/intake/rules", <Rules />)} />
          </Route>
          <Route element={<SectionPage section={sec("/kb")} />}>
            <Route path="/kb/imports" element={page("/kb/imports", <KbImports />)} />
            <Route path="/kb/review" element={page("/kb/review", <KbReview />)} />
            <Route path="/kb/index" element={page("/kb/index", <KbIndex />)} />
            <Route path="/kb/search" element={page("/kb/search", <KbSearch />)} />
          </Route>
          <Route element={<SectionPage section={sec("/admin")} />}>
            <Route path="/admin/integrations" element={page("/admin/integrations", <Integrations />)} />
            <Route path="/admin/pilot" element={page("/admin/pilot", <PilotControl />)} />
            <Route path="/admin/usage" element={page("/admin/usage", <UsageCost />)} />
            <Route path="/admin/users" element={page("/admin/users", <Users />)} />
            <Route path="/admin/audit" element={page("/admin/audit", <AuditPage />)} />
          </Route>
          <Route path="*" element={<Placeholder title="Not found" />} />
        </Routes>
      </main>
    </div>
  );
}
