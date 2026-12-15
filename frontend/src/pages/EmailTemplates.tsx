import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Badge, Button, Input, MessageBar, MessageBarBody, Tab, TabList } from "@fluentui/react-components";
import { api } from "../api/client";
import { ErrorBar } from "./common";
import { NOTE_KIND } from "./catalog";

interface Sample { kind: string; audience: "user" | "team"; subject: string; html: string }

/** Every email the service sends, rendered with made-up data – exactly what users and the Genie team receive. */
export default function EmailTemplates() {
  const q = useQuery({ queryKey: ["email-templates"], queryFn: () => api.get<Sample[]>("/integrations/email/templates") });
  const [aud, setAud] = useState<"user" | "team">("user");
  const [sel, setSel] = useState("");
  const [width, setWidth] = useState<"desktop" | "phone">("desktop");
  const [to, setTo] = useState("");
  const send = useMutation({ mutationFn: (kind: string) =>
    api.post<{ status: string; error?: string }>("/integrations/email/templates/send", { kind, to }) });
  if (q.isLoading) return <p>Loading…</p>;
  if (q.error) return <ErrorBar error={q.error} />;
  const list = (q.data ?? []).filter((s) => s.audience === aud);
  const cur = list.find((s) => s.kind === sel) ?? list[0];
  return (
    <div className="tmpl">
      <p className="muted">Every email the service sends, shown with made-up data. Bot-user emails use plain language and
        never link to Jira or the console; Genie-team emails carry counts, never user IDs.</p>
      <TabList selectedValue={aud} onTabSelect={(_, d) => { setAud(d.value as "user" | "team"); setSel(""); }}>
        <Tab value="user">To bot users</Tab><Tab value="team">To the Genie team</Tab>
      </TabList>
      <div className="tmpl-grid">
        <ul className="tmpl-list">
          {list.map((s) => (
            <li key={s.kind}>
              <button className={cur?.kind === s.kind ? "active" : ""} onClick={() => setSel(s.kind)}>
                <b>{NOTE_KIND[s.kind] ?? s.kind}</b><span>{s.subject}</span>
              </button>
            </li>
          ))}
        </ul>
        {cur && (
          <div className="tmpl-view">
            <div className="tmpl-bar">
              <div className="tmpl-subject"><Badge appearance="outline">Subject</Badge> {cur.subject}</div>
              <TabList size="small" selectedValue={width} onTabSelect={(_, d) => setWidth(d.value as "desktop" | "phone")}>
                <Tab value="desktop">Desktop</Tab><Tab value="phone">Phone</Tab>
              </TabList>
            </div>
            <div className={`tmpl-frame ${width}`}>
              <iframe title="email sample" sandbox="" srcDoc={cur.html} />
            </div>
            <div className="tmpl-send">
              <Input type="email" placeholder="your.name@company.com" value={to} onChange={(_, d) => setTo(d.value)} />
              <Button onClick={() => send.mutate(cur.kind)} disabled={!to.includes("@") || send.isPending}>Send me this sample</Button>
            </div>
            {send.data && (
              <MessageBar intent={send.data.status === "sent" ? "success" : "warning"}>
                <MessageBarBody>{send.data.status === "sent" ? "Sent – check it in Outlook." : `${send.data.status}: ${send.data.error ?? ""}`}</MessageBarBody>
              </MessageBar>
            )}
            <ErrorBar error={send.error} />
          </div>
        )}
      </div>
    </div>
  );
}
