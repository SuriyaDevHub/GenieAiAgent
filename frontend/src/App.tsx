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

export default function App() {
  const meta = useQuery({ queryKey: ["meta"], queryFn: () => api.get<Meta>("/meta") });
  const env = meta.data?.env ?? "dev";
  return (
    <div className="shell">
      <div className={`banner ${env}`}>
        <span>Genie AI Support Service · {env.toUpperCase()}</span>
        <span>
          {meta.data ? `v${meta.data.version} · embeddings: ${meta.data.embedding_provider}` : "connecting…"}
          {meta.data?.index_version ? ` · index v${meta.data.index_version}` : " · no index"}
        </span>
      </div>
      <nav className="nav">
        <div className="section">Operations</div>
        <a className="disabled">Dashboard (W6)</a>
        <a className="disabled">Incidents (W4)</a>
        <a className="disabled">Review queue (W4)</a>
        <div className="section">Preparation</div>
        <NavLink to="/lab">Log Lab</NavLink>
        <NavLink to="/kb/imports">Jira imports</NavLink>
        <NavLink to="/kb/documents">KB documents</NavLink>
        <NavLink to="/kb/index">Embeddings &amp; index</NavLink>
        <NavLink to="/kb/search">Search test</NavLink>
        <div className="section">Admin</div>
        <NavLink to="/audit">Audit log</NavLink>
      </nav>
      <main className="main">
        <Routes>
          <Route path="/" element={<Navigate to="/lab" replace />} />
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
