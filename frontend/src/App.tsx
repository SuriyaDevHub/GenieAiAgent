import { NavLink, Navigate, Route, Routes } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, Meta } from "./api/client";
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

export default function App() {
  const meta = useQuery({ queryKey: ["meta"], queryFn: () => api.get<Meta>("/meta") });
  const env = meta.data?.env ?? "dev";
  return (
    <div className="shell">
      <div className={`banner ${env}`}>
        <span>Genie AI Support Service · {env.toUpperCase()}
          {meta.data?.pilot_mode === "shadow" && <NavLink to="/pilot" className="mode-pill">SHADOW MODE – users see nothing</NavLink>}</span>
        <span>
          {meta.data ? `v${meta.data.version} · embeddings: ${meta.data.embedding_provider}` : "connecting…"}
          {meta.data?.index_version ? ` · index v${meta.data.index_version}` : " · no index"}
        </span>
      </div>
      <nav className="nav">
        <div className="section">Operations</div>
        <NavLink to="/incidents">Incidents</NavLink>
        <NavLink to="/outages">Systems &amp; outages</NavLink>
        <NavLink to="/intake">Intake &amp; AI cost</NavLink>
        <NavLink to="/review">Review queue</NavLink>
        <NavLink to="/notifications">Notifications</NavLink>
        <NavLink to="/dashboard">Dashboard</NavLink>
        <NavLink to="/pilot">Pilot control</NavLink>
        <div className="section">Preparation</div>
        <NavLink to="/lab">Log Lab</NavLink>
        <NavLink to="/kb/imports">Jira imports</NavLink>
        <NavLink to="/kb/documents">KB documents</NavLink>
        <NavLink to="/kb/index">Embeddings &amp; index</NavLink>
        <NavLink to="/kb/search">Search test</NavLink>
        <div className="section">Admin</div>
        <NavLink to="/integrations">Integrations</NavLink>
        <NavLink to="/audit">Audit log</NavLink>
      </nav>
      <main className="main">
        <Routes>
          <Route path="/" element={<Navigate to="/incidents" replace />} />
          <Route path="/incidents" element={<Incidents />} />
          <Route path="/incidents/:id" element={<IncidentDetail />} />
          <Route path="/outages" element={<Outages />} />
          <Route path="/intake" element={<IntakeUsage />} />
          <Route path="/review" element={<ReviewQueue />} />
          <Route path="/notifications" element={<Notifications />} />
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/pilot" element={<PilotControl />} />
          <Route path="/integrations" element={<Integrations />} />
          <Route path="/lab" element={<LogLab />} />
          <Route path="/kb/imports" element={<KbImports />} />
          <Route path="/kb/documents" element={<KbDocuments />} />
          <Route path="/kb/index" element={<KbIndex />} />
          <Route path="/kb/search" element={<KbSearch />} />
          <Route path="/audit" element={<AuditPage />} />
          <Route path="*" element={<Placeholder title="Not found" />} />
        </Routes>
      </main>
    </div>
  );
}
