import { useEffect, useState } from "react";
import { NavLink, Navigate, Outlet, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, ConsoleSummary, Meta, Role } from "./api/client";
import { Menu, MenuItem, MenuList, MenuPopover, MenuTrigger, Popover, PopoverSurface, PopoverTrigger } from "@fluentui/react-components";
import { atLeast, resetSession, ROLE_LABEL, useMe } from "./api/auth";
import Login from "./pages/Login";
import LogLab from "./pages/LogLab";
import { KbArticlesPage, KbAsk, KbOverview, KbSources } from "./pages/Knowledge";
import ReviewBoard from "./pages/KbBoard";
import Placeholder from "./pages/Placeholder";
import { Correlation } from "./pages/Correlation";
import { LongRuns } from "./pages/LongRuns";
import { MonitorBots, MonitorHistory, MonitorLive, MonitorOverview, MonitorUsers } from "./pages/RunMonitor";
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
import UserWording from "./pages/UserWording";
import Rules from "./pages/Rules";
import AiSuggestions from "./pages/AiSuggestions";
import Glossary from "./pages/Glossary";
import MyWork from "./pages/MyWork";
import { CommandPalette, PaletteEntry } from "./pages/Palette";
import { HelpPanel } from "./pages/HelpPanel";
import { SectionHeader, SubPage } from "./pages/Section";
import { ThemeChoice, useTheme } from "./theme";
import { clockIn, useZone, zoneAbbr, ZONES } from "./time";
import CommandCentre from "./pages/pulse/CommandCentre";
import Health, { HealthOverview } from "./pages/pulse/Health";
import TicketsSla from "./pages/pulse/TicketsSla";
import Reruns from "./pages/pulse/Reruns";
import CostDaily from "./pages/pulse/CostDaily";
import AiCalls from "./pages/pulse/AiCalls";
import Platform from "./pages/pulse/Platform";
import { HealthSnap } from "./api/pulse";
import { Alert20Regular, ArrowDownload24Regular, BookDatabase24Regular, ChevronDown16Regular, DocumentBulletList24Regular, Home24Regular,
  Navigation24Regular, Search20Regular, Settings24Regular, TaskListLtr24Regular, Warning24Regular,
  HeartPulse24Regular, TicketDiagonal24Regular, WeatherMoon20Regular, WeatherSunny20Regular, Globe20Regular, QuestionCircle20Regular, DataBarVertical24Regular, Lightbulb24Regular, DesktopPulse24Regular } from "@fluentui/react-icons";

// The console's sections, grouped in three workspaces; each section holds a few tabs. Minimum roles match the server
// (genie_ai/auth.py). Tab paths are kept from earlier versions (bookmarks, e-mail links); a section is active when one of its tabs is.
type Workspace = "Work" | "Teach Genie" | "Run the service";
interface Section { path: string; label: string; purpose: string; icon: JSX.Element; tabs: SubPage[]; group: Workspace; count?: keyof ConsoleSummary["counts"] }
const SECTIONS: Section[] = [
  { group: "Work", path: "/home", label: "Command Centre", icon: <Home24Regular />, purpose: "Is the service healthy, what came in, and what needs a person now.",
    tabs: [{ path: "/home", label: "Overview", min: "viewer" }] },
  { group: "Work", path: "/work", label: "My Work", icon: <TaskListLtr24Regular />, count: "my_work",
    purpose: "Everything waiting for L2 in one list, most urgent first. Each card has one main action.",
    tabs: [{ path: "/work", label: "Inbox", min: "admin" }, { path: "/incidents/review", label: "Answers to check", min: "admin" },
           { path: "/incidents/notifications", label: "Sent e-mails", min: "admin" }] },
  { group: "Work", path: "/incidents", label: "Incidents", icon: <Warning24Regular />, count: "incidents_open",
    purpose: "Every failed bot run, its diagnosis and what happened next – one by one, or grouped by known issue.",
    tabs: [{ path: "/incidents", label: "All incidents", min: "viewer" }, { path: "/incidents/known", label: "Grouped by known issue", min: "viewer" }, { path: "/incidents/correlation", label: "Correlation", min: "viewer" }] },
  { group: "Work", path: "/monitor", label: "Run monitor", icon: <DesktopPulse24Regular />,
    purpose: "Every bot run as GenieGuard reports it – live, per bot and task, per user, and the history. Long runs (busy for a long time, not an error) are here too. Users never see this.",
    tabs: [{ path: "/monitor/overview", label: "Overview", min: "viewer" }, { path: "/monitor", label: "Live", min: "admin" }, { path: "/monitor/bots", label: "Bots & tasks", min: "viewer" },
           { path: "/monitor/users", label: "Users", min: "admin" }, { path: "/monitor/history", label: "History", min: "admin" },
           { path: "/incidents/long-runs", label: "Long runs", min: "admin" }] },
  { group: "Work", path: "/tickets", label: "Tickets & Follow-up", icon: <TicketDiagonal24Regular />,
    purpose: "After the L1 resolution or the ticket: Jira tickets (picked up within 2 hours, closed or updated within 1 business day) and the reruns we are waiting for.",
    tabs: [{ path: "/tickets/sla", label: "Tickets & SLA", min: "admin" }, { path: "/automation/reruns", label: "Waiting for reruns", min: "admin" }] },
  { group: "Teach Genie", path: "/kb", label: "Knowledge", icon: <BookDatabase24Regular />,
    purpose: "One knowledge article per problem and root cause, built from Jira tickets. Publish an article so the next user gets its answer at once.",
    tabs: [{ path: "/kb/overview", label: "Overview", min: "admin" }, { path: "/kb/review", label: "Review", min: "admin" },
           { path: "/kb/articles", label: "Articles", min: "admin" }, { path: "/kb/ask", label: "Ask", min: "admin" },
           { path: "/kb/sources", label: "Sources", min: "manager" }] },
  { group: "Teach Genie", path: "/runbooks", label: "Runbooks", icon: <DocumentBulletList24Regular />, purpose: "What the service answers without AI: known-error rules, the bot's own exceptions, the systems each task depends on (declare or end an outage here) and the wording users read. Changes apply immediately.",
    tabs: [{ path: "/intake/rules", label: "Known-error rules", min: "admin" }, { path: "/intake/glossary", label: "Exception glossary", min: "admin" },
           { path: "/incidents/outages", label: "Systems & outages", min: "viewer" }, { path: "/intake/wording", label: "User wording", min: "admin" }] },
  { group: "Teach Genie", path: "/findings", label: "Findings", icon: <Lightbulb24Regular />,
    purpose: "Warnings from runs that still completed: code issues for the Genie developers and input-data problems for users.",
    tabs: [{ path: "/incidents/code-findings", label: "Code findings", min: "admin" }, { path: "/incidents/data-warnings", label: "Data warnings", min: "admin" }] },
  { group: "Run the service", path: "/intake", label: "Intake & Pipeline", icon: <ArrowDownload24Regular />, purpose: "Fetch bot logs from S3, try a single log, and manage bots and tasks.",
    tabs: [{ path: "/intake/fetch", label: "Fetch logs", min: "admin" }, { path: "/intake/lab", label: "Try a log", min: "admin" },
           { path: "/intake/bots", label: "Bots & tasks", min: "admin" }] },
  { group: "Run the service", path: "/system", label: "System Health", icon: <HeartPulse24Regular />, purpose: "Genie Pulse's own parts and the systems it connects to, checked every 5 minutes.",
    tabs: [{ path: "/health", label: "Overview", min: "viewer" }, { path: "/health/service", label: "Service components", min: "viewer" },
           { path: "/health/dependencies", label: "Connections", min: "viewer" }] },
  { group: "Run the service", path: "/insights", label: "Insights", icon: <DataBarVertical24Regular />, purpose: "How well the service answers, what the AI costs, who did what, and exactly what the AI was asked.",
    tabs: [{ path: "/metrics", label: "Outcomes", min: "viewer" }, { path: "/metrics/cost", label: "Cost per day", min: "admin" }, { path: "/admin/usage", label: "AI usage & cost", min: "admin" },
           { path: "/admin/audit", label: "Audit log", min: "admin" }, { path: "/audit/ai-calls", label: "AI call record", min: "manager" }] },
  { group: "Run the service", path: "/admin", label: "Admin", icon: <Settings24Regular />, purpose: "Connections, e-mails, users, data, the pilot switches and how this instance is set up.",
    tabs: [{ path: "/admin/integrations", label: "Integrations", min: "admin" }, { path: "/admin/emails", label: "Email templates", min: "admin" },
           { path: "/admin/users", label: "Users", min: "manager" }, { path: "/admin/database", label: "Database", min: "manager" },
           { path: "/admin/platform", label: "Platform settings", min: "manager" }, { path: "/admin/pilot", label: "Pilot control", min: "manager" }] },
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
  "/pilot": "/admin/pilot", "/users": "/admin/users", "/audit": "/admin/audit", "/kb": "/kb/overview", "/kb/documents": "/kb/review", "/kb/search": "/kb/ask", "/kb/imports": "/kb/sources", "/kb/index": "/kb/sources", "/kb/groups": "/kb/review", "/admin": "/admin/integrations",
  "/requests": "/work", "/my-work": "/work", "/findings": "/incidents/code-findings", "/insights": "/metrics", "/runbooks": "/intake/rules", "/automation": "/automation/reruns", "/tickets/reruns": "/automation/reruns",
  "/tickets": "/tickets/sla", "/system": "/health", "/deps": "/health/dependencies", "/svc": "/health/service",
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
  const [palette, setPalette] = useState(false);
  const [help, setHelp] = useState(false);
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setPalette(true); } };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, []);
  const entries: PaletteEntry[] = SECTIONS.flatMap((x) => x.tabs.filter((t) => atLeast(role, t.min))
    .map((t) => ({ label: x.tabs.length > 1 ? `${x.label} → ${t.label}` : x.label, to: t.path, group: x.group, hint: x.purpose })));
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
          <kbd className="kbd-hint" title="Ctrl + K opens “Go to”" onClick={() => setPalette(true)}>Ctrl K</kbd>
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
          <button className="icon-btn help-btn" aria-label="Help" title="Help: what is this page, where do I…" onClick={() => setHelp(!help)}><QuestionCircle20Regular /></button>
          <ZoneButton />
          <ThemeButton />
          <Menu positioning="below-end">
            <MenuTrigger disableButtonEnhancement>
              <button className="user-btn"><span className="avatar">{initials(name)}</span><span className="user-text"><b>{name}</b><small>{ROLE_LABEL[role]}</small></span><ChevronDown16Regular /></button>
            </MenuTrigger>
            <MenuPopover><MenuList>
              <MenuItem disabled>{ROLE_LABEL[role]} · {env.toUpperCase()}</MenuItem>
              <ThemeMenuItems />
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
      <CommandPalette entries={entries} open={palette} onClose={() => setPalette(false)} />
      {help && (() => { const cs = SECTIONS.find((x) => x.path === current); return <HelpPanel title={cs?.label ?? "Genie Pulse"} purpose={cs?.purpose ?? ""} onClose={() => setHelp(false)} />; })()}
      <main className="main">
        <Routes>
          <Route path="/" element={<Navigate to="/home" replace />} />
          {Object.entries(MOVED).map(([from, to]) => <Route key={from} path={from} element={<Navigate to={to} replace />} />)}
          <Route element={<SectionPage section={sec("/home")} />}>
            <Route path="/home" element={page("/home", <CommandCentre />)} />
          </Route>
          <Route element={<SectionPage section={sec("/system")} />}>
            <Route path="/health" element={page("/health", <HealthOverview />)} />
            <Route path="/health/service" element={page("/health/service", <Health kind="component" />)} />
            <Route path="/health/dependencies" element={page("/health/dependencies", <Health kind="dependency" />)} />
          </Route>
          <Route element={<SectionPage section={sec("/tickets")} />}>
            <Route path="/tickets/sla" element={page("/tickets/sla", <TicketsSla />)} />
            <Route path="/automation/reruns" element={page("/automation/reruns", <Reruns />)} />
          </Route>
          <Route element={<SectionPage section={sec("/insights")} />}>
            <Route path="/metrics" element={page("/metrics", <Dashboard />)} />
            <Route path="/metrics/cost" element={page("/metrics/cost", <CostDaily />)} />
            <Route path="/admin/usage" element={page("/admin/usage", <UsageCost />)} />
            <Route path="/admin/audit" element={page("/admin/audit", <AuditPage />)} />
            <Route path="/audit/ai-calls" element={page("/audit/ai-calls", <AiCalls />)} />
          </Route>
          <Route element={<SectionPage section={sec("/incidents")} />}>
            <Route path="/incidents/known" element={page("/incidents/known", <KnownIssues />)} />
            <Route path="/incidents/correlation" element={page("/incidents/correlation", <Correlation />)} />
          </Route>
          <Route element={<SectionPage section={sec("/monitor")} />}>
            <Route path="/monitor/overview" element={page("/monitor/overview", <MonitorOverview />)} />
            <Route path="/monitor" element={page("/monitor", <MonitorLive />)} />
            <Route path="/monitor/bots" element={page("/monitor/bots", <MonitorBots />)} />
            <Route path="/monitor/users" element={page("/monitor/users", <MonitorUsers />)} />
            <Route path="/monitor/history" element={page("/monitor/history", <MonitorHistory />)} />
            <Route path="/incidents/long-runs" element={page("/incidents/long-runs", <LongRuns />)} />
          </Route>
          <Route path="/monitor/runs/:id" element={page("/monitor/history", <LongRuns />)} />
          <Route element={<SectionPage section={sec("/findings")} />}>
            <Route path="/incidents/code-findings" element={page("/incidents/code-findings", <CodeFindings />)} />
            <Route path="/incidents/data-warnings" element={page("/incidents/data-warnings", <CodeFindings kind="data" />)} />
          </Route>
          <Route path="/incidents/long-runs/:id" element={page("/incidents/long-runs", <LongRuns />)} />
          <Route path="/incidents/code-findings/:id" element={page("/incidents/code-findings", <CodeFindings />)} />
          <Route path="/incidents/data-warnings/:id" element={page("/incidents/data-warnings", <CodeFindings kind="data" />)} />
          <Route path="/incidents" element={page("/incidents", <Incidents />)} />
          <Route path="/incidents/:id" element={page("/incidents", <Incidents />)} />
          <Route path="/incidents/known/:id" element={page("/incidents/known", <KnownIssues />)} />
          <Route element={<SectionPage section={sec("/work")} />}>
            <Route path="/work" element={page("/work", <MyWork />)} />
            <Route path="/incidents/review" element={page("/incidents/review", <ReviewQueue />)} />
            <Route path="/incidents/notifications" element={page("/incidents/notifications", <Notifications />)} />
          </Route>
          <Route element={<SectionPage section={sec("/intake")} />}>
            <Route path="/intake/fetch" element={page("/intake/fetch", <FetchLogs />)} />
            <Route path="/intake/lab" element={page("/intake/lab", <LogLab />)} />
            <Route path="/intake/bots" element={page("/intake/bots", <Bots />)} />
          </Route>
          <Route element={<SectionPage section={sec("/kb")} />}>
            <Route path="/incidents/suggestions" element={page("/incidents/suggestions", <AiSuggestions />)} />
            <Route path="/kb/overview" element={page("/kb/overview", <KbOverview />)} />
            <Route path="/kb/review" element={page("/kb/review", <ReviewBoard />)} />
            <Route path="/kb/articles" element={page("/kb/articles", <KbArticlesPage />)} />
            <Route path="/kb/ask" element={page("/kb/ask", <KbAsk />)} />
            <Route path="/kb/sources" element={page("/kb/sources", <KbSources />)} />
          </Route>
          <Route element={<SectionPage section={sec("/runbooks")} />}>
            <Route path="/intake/glossary" element={page("/intake/glossary", <Glossary />)} />
            <Route path="/intake/rules" element={page("/intake/rules", <Rules />)} />
            <Route path="/incidents/outages" element={page("/incidents/outages", <Outages />)} />
            <Route path="/intake/wording" element={page("/intake/wording", <UserWording />)} />
          </Route>
          <Route element={<SectionPage section={sec("/admin")} />}>
            <Route path="/admin/integrations" element={page("/admin/integrations", <Integrations />)} />
            <Route path="/admin/emails" element={page("/admin/emails", <EmailTemplates />)} />
            <Route path="/admin/users" element={page("/admin/users", <Users />)} />
            <Route path="/admin/database" element={page("/admin/database", <DbBrowser />)} />
            <Route path="/admin/platform" element={page("/admin/platform", <Platform />)} />
            <Route path="/admin/pilot" element={page("/admin/pilot", <PilotControl />)} />
            <Route path="/admin/demo" element={<Navigate to="/admin" replace />} />
          </Route>
          <Route path="*" element={<Placeholder title="Not found" />} />
        </Routes>
      </main>
    </div>
  );
}

function ThemeButton() {
  const t = useTheme();
  return (
    <button className="icon-btn theme-btn" aria-label={t.dark ? "Switch to light theme" : "Switch to dark theme"} title={t.dark ? "Light theme" : "Dark theme"}
      onClick={() => t.set(t.dark ? "light" : "dark")}>{t.dark ? <WeatherSunny20Regular /> : <WeatherMoon20Regular />}</button>
  );
}
/** Time zone: Auto (this PC), India, UK, US, Hong Kong, Singapore, UTC – every time in the console follows it. */
function ZoneButton() {
  const z = useZone();
  const now = new Date();
  return (
    <Menu positioning="below-end">
      <MenuTrigger disableButtonEnhancement>
        <button className="icon-btn zone-btn" aria-label={`Time zone: ${z.zone}. Change`} title={`Times shown in ${z.zone}${z.choice === "auto" ? " (this PC)" : ""}`}>
          <Globe20Regular /><span className="zone-abbr">{zoneAbbr(now)}</span>
        </button>
      </MenuTrigger>
      <MenuPopover><MenuList>
        <MenuItem disabled>Show times in</MenuItem>
        {ZONES.map(([v, l]) => (
          <MenuItem key={v} onClick={() => z.set(v)}>
            {z.choice === v ? "✓ " : ""}{l}{` · ${clockIn(v === "auto" ? undefined : v)}`}
          </MenuItem>
        ))}
      </MenuList></MenuPopover>
    </Menu>
  );
}
function ThemeMenuItems() {
  const t = useTheme();
  const opt: [ThemeChoice, string][] = [["system", "Theme: same as Windows"], ["light", "Theme: light"], ["dark", "Theme: dark"]];
  return <>{opt.map(([c, l]) => <MenuItem key={c} onClick={() => t.set(c)}>{t.choice === c ? "✓ " : ""}{l}</MenuItem>)}</>;
}

/** "Service healthy · 1 connection degraded" – from the 5-minute health checks. */
function PulseChip() {
  const h = useQuery({ queryKey: ["pulse-health"], queryFn: () => api.get<HealthSnap>("/pulse/health"), refetchInterval: 60000 });
  if (!h.data) return null;
  const svc = h.data.service === "down" ? "Service down" : h.data.service === "warn" ? "Service degraded" : "Service healthy";
  const n = h.data.degraded.length;
  const tone = h.data.service === "down" || h.data.dependencies === "down" ? "down" : h.data.service === "warn" || n ? "warn" : "ok";
  return (
    <NavLink to="/health" className={`pulse-chip ${tone}`} title={n ? h.data.degraded.join(", ") : "All checks healthy"}>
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
