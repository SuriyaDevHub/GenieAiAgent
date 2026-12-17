import { useEffect, useState } from "react";
import { NavLink, Navigate, Outlet, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, ConsoleSummary, Meta, Role } from "./api/client";
import { Menu, MenuItem, MenuList, MenuPopover, MenuTrigger, Popover, PopoverSurface, PopoverTrigger } from "@fluentui/react-components";
import { atLeast, resetSession, ROLE_LABEL, useMe } from "./api/auth";
import Login from "./pages/Login";
import LogLab from "./pages/LogLab";
import KbImports from "./pages/KbImports";
import KbReview from "./pages/KbReview";
import KbIndex from "./pages/KbIndex";
import KbSearch from "./pages/KbSearch";
import Placeholder from "./pages/Placeholder";
import AuditPage from "./pages/AuditPage";
import DbBrowser from "./pages/DbBrowser";
import EmailTemplates from "./pages/EmailTemplates";
import Incidents from "./pages/Incidents";
import Outages from "./pages/Outages";
import ReviewQueue from "./pages/ReviewQueue";
import KnownIssues from "./pages/KnownIssues";
import CodeFindings from "./pages/CodeFindings";
import Notifications from "./pages/Notifications";
import Integrations from "./pages/Integrations";
import Dashboard from "./pages/Dashboard";
import PilotControl from "./pages/PilotControl";
import Users from "./pages/Users";
import Bots from "./pages/Bots";
import FetchLogs from "./pages/FetchLogs";
import UsageCost from "./pages/UsageCost";
import Rules from "./pages/Rules";
import AiSuggestions from "./pages/AiSuggestions";
import Glossary from "./pages/Glossary";
import { SectionHeader, SubPage } from "./pages/Section";
import CommandCentre from "./pages/pulse/CommandCentre";
import Health from "./pages/pulse/Health";
import TicketsSla from "./pages/pulse/TicketsSla";
import Reruns from "./pages/pulse/Reruns";
import CostDaily from "./pages/pulse/CostDaily";
import AiCalls from "./pages/pulse/AiCalls";
import Platform from "./pages/pulse/Platform";
import { HealthSnap } from "./api/pulse";
import { Alert20Regular, ArrowDownload24Regular, BookDatabase24Regular, Bot24Regular, ChevronDown16Regular, DocumentBulletList24Regular, Home24Regular,
  Navigation24Regular, Search20Regular, Settings24Regular, TaskListLtr24Regular, Warning24Regular,
  PlugConnected24Regular, HeartPulse24Regular, TicketDiagonal24Regular, DataBarVertical24Regular, ShieldCheckmark24Regular } from "@fluentui/react-icons";

// The console's sections, grouped in three workspaces; each section holds a few tabs. Minimum roles match the server
// (genie_ai/auth.py). Tab paths are kept from earlier versions (bookmarks, e-mail links); a section is active when one of its tabs is.
type Workspace = "Operations" | "Incident Intelligence" | "Platform";
interface Section { path: string; label: string; purpose: string; icon: JSX.Element; tabs: SubPage[]; group: Workspace; count?: keyof ConsoleSummary["counts"] }
const SECTIONS: Section[] = [
  { group: "Operations", path: "/home", label: "Command Centre", icon: <Home24Regular />, purpose: "Is the service healthy, what came in, and what needs a person now.",
    tabs: [{ path: "/home", label: "Overview", min: "viewer" }] },
  { group: "Operations", path: "/intake", label: "Intake & Pipeline", icon: <ArrowDownload24Regular />, purpose: "Fetch bot logs from S3, try a single log, and manage bots and tasks.",
    tabs: [{ path: "/intake/fetch", label: "Fetch logs", min: "admin" }, { path: "/intake/lab", label: "Try a log", min: "admin" },
           { path: "/intake/bots", label: "Bots & tasks", min: "admin" }] },
  { group: "Operations", path: "/deps", label: "Dependency Health", icon: <PlugConnected24Regular />, purpose: "The systems the service and the bots depend on: connection checks, and outages L2 declares.",
    tabs: [{ path: "/health/dependencies", label: "Connections", min: "viewer" }, { path: "/incidents/outages", label: "Systems & outages", min: "viewer" }] },
  { group: "Operations", path: "/svc", label: "Service Health", icon: <HeartPulse24Regular />, purpose: "The parts of Genie Pulse itself – poller, worker, masker, triage, knowledge index, e-mail.",
    tabs: [{ path: "/health/service", label: "Components", min: "viewer" }] },
  { group: "Incident Intelligence", path: "/incidents", label: "Incidents", icon: <Warning24Regular />, purpose: "Every failed bot run, its diagnosis and what happened next.", count: "incidents_open",
    tabs: [{ path: "/incidents", label: "All incidents", min: "viewer" }, { path: "/incidents/known", label: "Known issues", min: "viewer" }, { path: "/incidents/code-findings", label: "Code findings", min: "admin" }, { path: "/incidents/data-warnings", label: "Data warnings", min: "admin" }] },
  { group: "Incident Intelligence", path: "/requests", label: "L2 Review", icon: <TaskListLtr24Regular />, purpose: "Answers L2 should check, AI answers that worked and can be made permanent, tickets users asked for, and the e-mails sent.", count: "tickets_pending",
    tabs: [{ path: "/incidents/review", label: "Needs review", min: "admin" }, { path: "/incidents/suggestions", label: "AI suggestions", min: "admin" }, { path: "/incidents/notifications", label: "Notifications", min: "admin" }] },
  { group: "Incident Intelligence", path: "/tickets", label: "Tickets & SLA", icon: <TicketDiagonal24Regular />, purpose: "Jira tickets the service raised: picked up within 2 hours, closed or updated within 1 business day.",
    tabs: [{ path: "/tickets/sla", label: "SLA board", min: "admin" }] },
  { group: "Incident Intelligence", path: "/automation", label: "Automation & Rerun", icon: <Bot24Regular />, purpose: "Reruns we are waiting for, what they showed, where rerunning is not safe – and the pilot switches.",
    tabs: [{ path: "/automation/reruns", label: "Reruns", min: "admin" }, { path: "/admin/pilot", label: "Pilot control", min: "manager" }] },
  { group: "Incident Intelligence", path: "/kb", label: "Knowledge Index", icon: <BookDatabase24Regular />, purpose: "Past Jira tickets the AI learns from: import → review → build index → test.",
    tabs: [{ path: "/kb/imports", label: "1 · Import Jira", min: "manager" }, { path: "/kb/review", label: "2 · Review fixes", min: "admin" },
           { path: "/kb/index", label: "3 · Build index", min: "manager" }, { path: "/kb/search", label: "4 · Test search", min: "admin" }] },
  { group: "Incident Intelligence", path: "/runbooks", label: "Runbooks", icon: <DocumentBulletList24Regular />, purpose: "What the service answers without AI (known-error rules) and what it tells the AI about the bot's own exceptions. Changes apply immediately.",
    tabs: [{ path: "/intake/rules", label: "Known-error rules", min: "admin" }, { path: "/intake/glossary", label: "Exception glossary", min: "admin" }] },
  { group: "Platform", path: "/metrics", label: "Metrics & Cost", icon: <DataBarVertical24Regular />, purpose: "How well the service answers, and what the AI costs.",
    tabs: [{ path: "/metrics", label: "Outcomes", min: "viewer" }, { path: "/metrics/cost", label: "Cost per day", min: "admin" }, { path: "/admin/usage", label: "AI usage & cost", min: "admin" }] },
  { group: "Platform", path: "/audit", label: "Audit & Logs", icon: <ShieldCheckmark24Regular />, purpose: "Who did what, and exactly what the AI was asked and answered.",
    tabs: [{ path: "/admin/audit", label: "Audit log", min: "admin" }, { path: "/audit/ai-calls", label: "AI call record", min: "manager" }] },
  { group: "Platform", path: "/admin", label: "Admin", icon: <Settings24Regular />, purpose: "Connections, e-mails, users, data and how this instance is set up.",
    tabs: [{ path: "/admin/integrations", label: "Integrations", min: "admin" }, { path: "/admin/emails", label: "Email templates", min: "admin" },
           { path: "/admin/users", label: "Users", min: "manager" }, { path: "/admin/database", label: "Database", min: "manager" },
           { path: "/admin/platform", label: "Platform settings", min: "manager" }] },
];
const MIN_ROLE: Record<string, Role> = Object.fromEntries(SECTIONS.flatMap((s) => s.tabs.map((t) => [t.path, t.min])));
const firstTab = (s: Section, role: Role) => s.tabs.find((t) => atLeast(role, t.min));
/** The section whose tab matches the address best (longest path wins: /incidents/outages is Runbooks, not Incidents). */
function activeSection(pathname: string): string | undefined {
  let best: { len: number; sec: string } | undefined;
  for (const s of SECTIONS) for (const t of s.tabs) {
    if ((pathname === t.path || pathname.startsWith(t.path + "/")) && (!best || t.path.length > best.len)) best = { len: t.path.length, sec: s.path };
  }
  return best?.sec;
}
// Old addresses (bookmarks, emails) keep working.
const MOVED: Record<string, string> = {
  "/dashboard": "/metrics", "/outages": "/incidents/outages", "/review": "/incidents/review", "/notifications": "/incidents/notifications",
  "/intake": "/intake/fetch", "/lab": "/intake/lab", "/bots": "/intake/bots", "/integrations": "/admin/integrations",
  "/pilot": "/admin/pilot", "/users": "/admin/users", "/audit": "/admin/audit", "/kb": "/kb/imports", "/kb/documents": "/kb/review", "/admin": "/admin/integrations",
  "/requests": "/incidents/review", "/runbooks": "/intake/rules", "/automation": "/automation/reruns",
  "/tickets": "/tickets/sla", "/health": "/health/service", "/deps": "/health/dependencies", "/svc": "/health/service",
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
  const nav = useNavigate();
  const meta = useQuery({ queryKey: ["meta"], queryFn: () => api.get<Meta>("/meta") });
  const sum = useQuery({ queryKey: ["console-summary"], queryFn: () => api.get<ConsoleSummary>("/console/summary"), refetchInterval: 30000 });
  const logout = useMutation({ mutationFn: () => api.post("/auth/logout"), onSettled: () => resetSession(qc) });
  const [search, setSearch] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);
  const env = meta.data?.env ?? "dev";
  const page = (path: string, el: JSX.Element) => <Guard min={MIN_ROLE[path] ?? "viewer"} role={role}>{el}</Guard>;
  const sec = (path: string) => SECTIONS.find((x) => x.path === path)!;
  const current = activeSection(loc.pathname);
  const bell = (sum.data?.bell ?? []).filter((b) => atLeast(role, b.min));
  const bellTotal = bell.reduce((a, b) => a + b.count, 0);
  return (
    <div className="shell">
      <header className={`topbar ${env}`}>
        <div className="brand-block">
          <button className="menu-btn" aria-label="Menu" onClick={() => setMenuOpen(!menuOpen)}><Navigation24Regular /></button>
          <NavLink to="/home" className="brand-name">Genie Pulse</NavLink>
          <span className="env-chip">{env.toUpperCase()}</span>
          <span className="brand-sub">AI L1 Production Support</span>
          {meta.data?.pilot_mode === "shadow" && <NavLink to={atLeast(role, "manager") ? "/admin/pilot" : "#"} className="mode-pill" title="Users are told nothing while in shadow mode">SHADOW MODE</NavLink>}
        </div>
        <form className="global-search" role="search" onSubmit={async (e) => {
          e.preventDefault();
          const q = search.trim();
          if (!q) return;
          // an exact incident number (123, #123, INC-123) opens that incident; anything else searches the list
          try {
            const r = await api.get<{ incident_id: number | null }>(`/incidents/lookup?q=${encodeURIComponent(q)}`);
            if (r.incident_id) { nav(`/incidents/${r.incident_id}`); return; }
          } catch { /* fall back to the list */ }
          nav(`/incidents?q=${encodeURIComponent(q)}`);
        }}>
          <Search20Regular />
          <input aria-label="Search incidents" placeholder={atLeast(role, "admin") ? "Incident #, KI-, Jira key, user ID, error…" : "Incident #, KI-, Jira key, error…"}
            value={search} onChange={(e) => setSearch(e.target.value)} />
        </form>
        <div className="top-actions">
          <PulseChip />
          <span className="kb-chip" title={meta.data?.index_status?.reason}>
            {meta.data ? `v${meta.data.version}` : "connecting…"}
            {meta.data?.index_version ? ` · KB v${meta.data.index_version}` : meta.data?.index_status?.state === "not_built" ? " · no KB yet" : " · KB not loaded"}
          </span>
          <Popover positioning="below-end">
            <PopoverTrigger disableButtonEnhancement>
              <button className="icon-btn" aria-label={`To do: ${bellTotal}`}><Alert20Regular />{bellTotal > 0 && <span className="dot">{bellTotal > 99 ? "99+" : bellTotal}</span>}</button>
            </PopoverTrigger>
            <PopoverSurface className="bell">
              <b>Needs attention</b>
              {bell.length === 0 ? <p className="muted">Nothing waiting – all clear.</p>
                : <ul>{bell.map((b) => <li key={b.label}><NavLink to={b.to}>{b.label}</NavLink><span className="pill">{b.count}</span></li>)}</ul>}
            </PopoverSurface>
          </Popover>
          <Menu positioning="below-end">
            <MenuTrigger disableButtonEnhancement>
              <button className="user-btn"><span className="avatar">{initials(name)}</span><span className="user-text"><b>{name}</b><small>{ROLE_LABEL[role]}</small></span><ChevronDown16Regular /></button>
            </MenuTrigger>
            <MenuPopover><MenuList>
              <MenuItem disabled>{ROLE_LABEL[role]} · {env.toUpperCase()}</MenuItem>
              {loginMode && <MenuItem onClick={() => logout.mutate()}>Log out</MenuItem>}
            </MenuList></MenuPopover>
          </Menu>
        </div>
      </header>
      <nav className={`nav ${menuOpen ? "open" : ""}`} aria-label="Sections" onClick={() => setMenuOpen(false)}>
        <div className="nav-links">
          {SECTIONS.map((x, i) => {
            const first = firstTab(x, role);
            if (!first) return null;
            const head = SECTIONS.slice(0, i).every((y) => y.group !== x.group || !firstTab(y, role)) ? <div className="section">{x.group}</div> : null;
            const n = x.count ? sum.data?.counts[x.count] ?? 0 : 0;
            return [head, <NavLink key={x.path} to={first.path} className={() => (current === x.path ? "active" : "")} aria-current={current === x.path ? "page" : undefined}>{x.icon}<span>{x.label}</span>
              {n > 0 && <span className="count">{n}</span>}</NavLink>];
          })}
        </div>
        <HealthCard s={sum.data} role={role} />
      </nav>
      <main className="main">
        <Routes>
          <Route path="/" element={<Navigate to="/home" replace />} />
          {Object.entries(MOVED).map(([from, to]) => <Route key={from} path={from} element={<Navigate to={to} replace />} />)}
          <Route element={<SectionPage section={sec("/home")} />}>
            <Route path="/home" element={page("/home", <CommandCentre />)} />
          </Route>
          <Route element={<SectionPage section={sec("/deps")} />}>
            <Route path="/health/dependencies" element={page("/health/dependencies", <Health kind="dependency" />)} />
            <Route path="/incidents/outages" element={page("/incidents/outages", <Outages />)} />
          </Route>
          <Route element={<SectionPage section={sec("/svc")} />}>
            <Route path="/health/service" element={page("/health/service", <Health kind="component" />)} />
          </Route>
          <Route element={<SectionPage section={sec("/tickets")} />}>
            <Route path="/tickets/sla" element={page("/tickets/sla", <TicketsSla />)} />
          </Route>
          <Route element={<SectionPage section={sec("/metrics")} />}>
            <Route path="/metrics" element={page("/metrics", <Dashboard />)} />
            <Route path="/metrics/cost" element={page("/metrics/cost", <CostDaily />)} />
            <Route path="/admin/usage" element={page("/admin/usage", <UsageCost />)} />
          </Route>
          <Route element={<SectionPage section={sec("/audit")} />}>
            <Route path="/admin/audit" element={page("/admin/audit", <AuditPage />)} />
            <Route path="/audit/ai-calls" element={page("/audit/ai-calls", <AiCalls />)} />
          </Route>
          <Route element={<SectionPage section={sec("/incidents")} />}>
            <Route path="/incidents/known" element={page("/incidents/known", <KnownIssues />)} />
            <Route path="/incidents/code-findings" element={page("/incidents/code-findings", <CodeFindings />)} />
            <Route path="/incidents/data-warnings" element={page("/incidents/data-warnings", <CodeFindings kind="data" />)} />
          </Route>
          <Route path="/incidents/code-findings/:id" element={page("/incidents/code-findings", <CodeFindings />)} />
          <Route path="/incidents/data-warnings/:id" element={page("/incidents/data-warnings", <CodeFindings kind="data" />)} />
          <Route path="/incidents" element={page("/incidents", <Incidents />)} />
          <Route path="/incidents/:id" element={page("/incidents", <Incidents />)} />
          <Route path="/incidents/known/:id" element={page("/incidents/known", <KnownIssues />)} />
          <Route element={<SectionPage section={sec("/requests")} />}>
            <Route path="/incidents/review" element={page("/incidents/review", <ReviewQueue />)} />
            <Route path="/incidents/suggestions" element={page("/incidents/suggestions", <AiSuggestions />)} />
            <Route path="/incidents/notifications" element={page("/incidents/notifications", <Notifications />)} />
          </Route>
          <Route element={<SectionPage section={sec("/intake")} />}>
            <Route path="/intake/fetch" element={page("/intake/fetch", <FetchLogs />)} />
            <Route path="/intake/lab" element={page("/intake/lab", <LogLab />)} />
            <Route path="/intake/bots" element={page("/intake/bots", <Bots />)} />
          </Route>
          <Route element={<SectionPage section={sec("/kb")} />}>
            <Route path="/kb/imports" element={page("/kb/imports", <KbImports />)} />
            <Route path="/kb/review" element={page("/kb/review", <KbReview />)} />
            <Route path="/kb/index" element={page("/kb/index", <KbIndex />)} />
            <Route path="/kb/search" element={page("/kb/search", <KbSearch />)} />
          </Route>
          <Route element={<SectionPage section={sec("/runbooks")} />}>
            <Route path="/intake/glossary" element={page("/intake/glossary", <Glossary />)} />
            <Route path="/intake/rules" element={page("/intake/rules", <Rules />)} />
          </Route>
          <Route element={<SectionPage section={sec("/automation")} />}>
            <Route path="/automation/reruns" element={page("/automation/reruns", <Reruns />)} />
            <Route path="/admin/pilot" element={page("/admin/pilot", <PilotControl />)} />
          </Route>
          <Route element={<SectionPage section={sec("/admin")} />}>
            <Route path="/admin/integrations" element={page("/admin/integrations", <Integrations />)} />
            <Route path="/admin/emails" element={page("/admin/emails", <EmailTemplates />)} />
            <Route path="/admin/users" element={page("/admin/users", <Users />)} />
            <Route path="/admin/database" element={page("/admin/database", <DbBrowser />)} />
            <Route path="/admin/platform" element={page("/admin/platform", <Platform />)} />
          </Route>
          <Route path="*" element={<Placeholder title="Not found" />} />
        </Routes>
      </main>
    </div>
  );
}

/** "Service healthy · 1 connection degraded" – from the 5-minute health checks. */
function PulseChip() {
  const h = useQuery({ queryKey: ["pulse-health"], queryFn: () => api.get<HealthSnap>("/pulse/health"), refetchInterval: 60000 });
  if (!h.data) return null;
  const svc = h.data.service === "down" ? "Service down" : h.data.service === "warn" ? "Service degraded" : "Service healthy";
  const n = h.data.degraded.length;
  const tone = h.data.service === "down" || h.data.dependencies === "down" ? "down" : h.data.service === "warn" || n ? "warn" : "ok";
  return (
    <NavLink to={n ? "/health/dependencies" : "/health/service"} className={`pulse-chip ${tone}`} title={n ? h.data.degraded.join(", ") : "All checks healthy"}>
      <span className={`hdot ${tone}`} aria-hidden />{svc}{n ? ` · ${n} connection${n > 1 ? "s" : ""} degraded` : ""}
    </NavLink>
  );
}

const initials = (n: string) => n.split(/[\s._-]+/).filter(Boolean).slice(0, 2).map((x) => x[0]!.toUpperCase()).join("") || "?";

const HEALTH_DOT: Record<string, string> = { ok: "ok", warn: "warn", down: "down", off: "off" };
function HealthCard({ s, role }: { s?: ConsoleSummary; role: Role }) {
  if (!s) return null;
  const bad = s.health.filter((h) => h.state === "down" || h.state === "warn").length;
  return (
    <div className="health-card">
      <div className="health-head"><b>System health</b>
        <span className={`health-sum ${bad ? "warn" : "ok"}`}>{bad ? `${bad} to check` : "all good"}</span></div>
      <ul>{s.health.map((h) => (
        <li key={h.name} title={h.detail}><span className={`hdot ${HEALTH_DOT[h.state] ?? "off"}`} aria-hidden />{h.name}
          <span className="muted">{h.detail}</span></li>
      ))}</ul>
      {atLeast(role, "admin") && <NavLink to="/admin/integrations" className="muted small-link">Test connections →</NavLink>}
    </div>
  );
}
