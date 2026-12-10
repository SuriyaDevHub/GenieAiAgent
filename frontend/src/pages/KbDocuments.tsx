import { useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Button, Dropdown, Input, Option, Switch } from "@fluentui/react-components";
import { api, KbDoc } from "../api/client";
import { Masked } from "./common";

const PAGE = 25;

export default function KbDocuments() {
  const qc = useQueryClient();
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<"all" | "true" | "false">("all");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<number | null>(null);
  const params = new URLSearchParams({ q, offset: String(offset), limit: String(PAGE) });
  if (filter !== "all") params.set("included", filter);
  const docs = useQuery({
    queryKey: ["docs", q, filter, offset],
    queryFn: () => api.get<{ total: number; items: KbDoc[] }>(`/kb/documents?${params}`),
    placeholderData: keepPreviousData,
  });
  const toggle = useMutation({
    mutationFn: (d: KbDoc) => api.patch(`/kb/documents/${d.id}`, { included: !d.included, exclude_reason: "excluded by reviewer" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["docs"] }),
  });
  const total = docs.data?.total ?? 0;

  return (
    <div className="card">
      <h2 style={{ marginTop: 0 }}>KB documents</h2>
      <p className="muted">Masked ticket documents that feed the index. Exclude tickets with a wrong or unhelpful resolution, then rebuild the index.</p>
      <div className="row">
        <Input placeholder="Search key, summary, exception" value={q} onChange={(_, d) => { setQ(d.value); setOffset(0); }} />
        <Dropdown value={{ all: "All", true: "Included", false: "Excluded" }[filter]} selectedOptions={[filter]}
                  onOptionSelect={(_, d) => { setFilter(d.optionValue as typeof filter); setOffset(0); }}>
          <Option value="all">All</Option><Option value="true">Included</Option><Option value="false">Excluded</Option>
        </Dropdown>
        <span className="muted">{total} documents</span>
      </div>
      <table className="t" style={{ marginTop: 12 }}>
        <thead><tr><th>Key</th><th>Status</th><th>Summary</th><th>Exception</th><th>Tokens</th><th>In index</th></tr></thead>
        <tbody>
          {docs.data?.items.map((d) => (
            <>
              <tr key={d.id} onClick={() => setOpen(open === d.id ? null : d.id!)} style={{ cursor: "pointer" }}>
                <td>{d.jira_key}</td><td>{d.status}</td><td><Masked text={d.summary} /></td>
                <td className="mono">{d.exception_type || "–"}</td><td>{d.est_tokens}</td>
                <td onClick={(e) => e.stopPropagation()}>
                  <Switch checked={d.included} onChange={() => toggle.mutate(d)} />
                  {!d.included && <Badge appearance="outline" size="small">{d.exclude_reason}</Badge>}
                </td>
              </tr>
              {open === d.id && (
                <tr key={`${d.id}-x`}><td colSpan={6} className="mono" style={{ background: "#fafafa" }}><Masked text={d.text ?? ""} /></td></tr>
              )}
            </>
          ))}
        </tbody>
      </table>
      <div className="row" style={{ marginTop: 8 }}>
        <Button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button>
        <span className="muted">{total ? `${offset + 1}–${Math.min(offset + PAGE, total)} of ${total}` : ""}</span>
        <Button disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
      </div>
    </div>
  );
}
