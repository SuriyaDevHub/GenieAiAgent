import { ReactNode } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { Tab, TabList } from "@fluentui/react-components";
import { atLeast, useMe } from "../api/auth";
import { Role } from "../api/client";

export interface SubPage { path: string; label: string; min: Role }

/** One section of the console: title, one-line purpose and at most a few tabs (only those the role may open). */
export function SectionHeader({ title, purpose, tabs, actions }: {
  title: string; purpose: string; tabs?: SubPage[]; actions?: ReactNode;
}) {
  const role = useMe().data?.role;
  const nav = useNavigate();
  const loc = useLocation();
  const visible = (tabs ?? []).filter((t) => atLeast(role, t.min));
  const current = visible.filter((t) => loc.pathname === t.path || loc.pathname.startsWith(t.path + "/"))
    .sort((a, b) => b.path.length - a.path.length)[0]?.path
    ?? visible[0]?.path;
  return (
    <header className="page-head">
      <div className="page-title">
        <div><h1>{title}</h1><p>{purpose}</p></div>
        {actions && <div className="row">{actions}</div>}
      </div>
      {visible.length > 1 && (
        <TabList className="section-tabs" selectedValue={current} onTabSelect={(_, d) => nav(String(d.value))} size="medium">
          {visible.map((t) => <Tab key={t.path} value={t.path}>{t.label}</Tab>)}
        </TabList>
      )}
    </header>
  );
}
