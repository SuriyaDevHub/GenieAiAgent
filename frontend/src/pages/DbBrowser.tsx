import { useEffect, useMemo, useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Badge, Button, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle, Dropdown, Field, Input,
  Checkbox, MessageBar, MessageBarBody, Option, Switch, Textarea,
} from "@fluentui/react-components";
import { api, downloadFile } from "../api/client";
import { ErrorBar } from "./common";

interface Col { name: string; type: string; pk: boolean; nullable: boolean; editable: boolean; max_length: number | null;
  allowed: string[]; fk: string[] }
interface Tbl { name: string; rows: number | null; read_only: string; pk: string[]; warning: string; columns: Col[] }
interface Tables { env: string; writable: boolean; tables: Tbl[] }
type Row = Record<string, unknown>;
interface Rows { total: number; items: Row[] }
interface OneRow { row: Row; dependents: { table: string; column: string; rows: number }[] }

const PAGE = 50;

const show = (v: unknown) => (v === null || v === undefined ? "" : typeof v === "object" ? JSON.stringify(v) : String(v));

export default function DbBrowser() {
  const tables = useQuery({ queryKey: ["db-tables"], queryFn: () => api.get<Tables>("/admin/db/tables") });
  const [name, setName] = useState("");
  const [find, setFind] = useState("");
  const [edit, setEdit] = useState(false);
  const list = tables.data?.tables ?? [];
  const t = list.find((x) => x.name === name) ?? list.find((x) => x.name === "incidents") ?? list[0];
  const writable = !!tables.data?.writable;

  return (
    <div className="db">
      <div className="card">
        <div className="card-head"><h2>Database</h2>
          {writable
            ? <Switch label="Edit mode" checked={edit} onChange={(_, d) => setEdit(d.checked)} />
            : <Badge color="informative" appearance="tint">PROD – view only</Badge>}</div>
        <p className="muted">
          Every table of the service database ({tables.data?.env.toUpperCase() ?? "…"}). Managers only. Raw personal data and
          session tokens are never shown. {writable
            ? "Changes need Edit mode and a reason, are checked by type, and go to the Audit log with old and new values."
            : "Production data can be viewed and exported here, not changed."}
        </p>
        <ErrorBar error={tables.error} />
      </div>
      {writable && edit && <CleanUps />}
      <div className="db-grid">
        <div className="card db-tables">
          <Input placeholder="Find a table" value={find} onChange={(_, d) => setFind(d.value)} />
          <ul>
            {list.filter((x) => x.name.includes(find.toLowerCase())).map((x) => (
              <li key={x.name}>
                <button className={x.name === t?.name ? "on" : ""} onClick={() => setName(x.name)}>
                  <span className="mono">{x.name}</span>
                  <span className="muted small">{x.rows ?? "?"}{x.read_only && writable ? " · read-only" : ""}</span>
                </button>
              </li>))}
          </ul>
        </div>
        {t && <TableView key={t.name} t={t} edit={edit && writable && !t.read_only} writable={writable} />}
      </div>
    </div>
  );
}

function TableView({ t, edit, writable }: { t: Tbl; edit: boolean; writable: boolean }) {
  const [offset, setOffset] = useState(0);
  const [q, setQ] = useState("");
  const [sort, setSort] = useState("");
  const [desc, setDesc] = useState(true);
  const [fCol, setFCol] = useState("");
  const [fVal, setFVal] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [ticked, setTicked] = useState<string[]>([]);
  const [bulk, setBulk] = useState<Sel | null>(null);
  const filters = fCol && fVal ? JSON.stringify({ [fCol]: fVal }) : "";
  const params = new URLSearchParams({ offset: String(offset), limit: String(PAGE), q, sort, desc: String(desc), filters });
  const rows = useQuery({ queryKey: ["db-rows", t.name, offset, q, sort, desc, filters],
    queryFn: () => api.get<Rows>(`/admin/db/tables/${t.name}/rows?${params}`), placeholderData: keepPreviousData });
  useEffect(() => { setOffset(0); setTicked([]); }, [q, sort, desc, filters]);
  const pk = t.pk.length === 1 ? t.pk[0] : "";
  const total = rows.data?.total ?? 0;
  const exportUrl = `/api/v1/admin/db/tables/${t.name}/export.csv?${new URLSearchParams({ q, sort, desc: String(desc), filters })}`;

  return (
    <div className="card db-view">
      <div className="row">
        <h3 className="h mono" style={{ margin: 0 }}>{t.name}</h3>
        <span className="muted">{total} rows</span>
        {t.read_only && writable && <Badge appearance="outline">read-only: {t.read_only}</Badge>}
        <span style={{ flex: 1 }} />
        <a className="fui-Button-like" href={exportUrl}>Export CSV</a>
        {edit && pk && ticked.length > 0 && <Button onClick={() => setBulk({ keys: ticked })}>Delete {ticked.length} ticked…</Button>}
        {edit && pk && total > 0 && <Button onClick={() => setBulk({ all: true, q, filters: fCol && fVal ? { [fCol]: fVal } : {} })}>
          Delete all {total}{q || filters ? " matching" : ""}…</Button>}
        {edit && <Button appearance="primary" onClick={() => setAdding(true)}>Add row</Button>}
      </div>
      {t.warning && edit && <MessageBar intent="warning"><MessageBarBody>{t.warning}</MessageBarBody></MessageBar>}
      <div className="row db-filters">
        <Input placeholder="Search text columns" value={q} onChange={(_, d) => setQ(d.value)} />
        <Dropdown placeholder="Filter column" value={fCol} selectedOptions={fCol ? [fCol] : []}
                  onOptionSelect={(_, d) => setFCol(d.optionValue ?? "")}>
          <Option value="">(no filter)</Option>
          {t.columns.filter((c) => c.type !== "binary").map((c) => <Option key={c.name} value={c.name}>{c.name}</Option>)}
        </Dropdown>
        {fCol && <Input placeholder={`${fCol} =`} value={fVal} onChange={(_, d) => setFVal(d.value)} />}
      </div>
      <ErrorBar error={rows.error} />
      <div className="db-table-wrap">
        <table className="t small db-table">
          <thead><tr>{edit && pk && <th><Checkbox aria-label="Tick all on this page"
              checked={!!rows.data?.items.length && rows.data.items.every((r) => ticked.includes(show(r[pk])))}
              onChange={(_, d) => { const page = (rows.data?.items ?? []).map((r) => show(r[pk]));
                setTicked(d.checked ? Array.from(new Set([...ticked, ...page])) : ticked.filter((k) => !page.includes(k))); }} /></th>}
            {t.columns.map((c) => (
            <th key={c.name} onClick={() => { if (sort === c.name) setDesc(!desc); else { setSort(c.name); setDesc(true); } }}
                title={`${c.type}${c.pk ? " · key" : ""}${c.fk.length ? ` → ${c.fk.join(", ")}` : ""}`}>
              {c.name}{sort === c.name ? (desc ? " ▼" : " ▲") : ""}</th>))}</tr></thead>
          <tbody>
            {rows.data?.items.map((r, n) => (
              <tr key={pk ? show(r[pk]) : n} onClick={() => pk && setOpen(show(r[pk]))} className={pk ? "click" : ""}>
                {edit && pk && <td onClick={(e) => e.stopPropagation()}><Checkbox aria-label={`Tick ${show(r[pk])}`} checked={ticked.includes(show(r[pk]))}
                  onChange={(_, d) => setTicked(d.checked ? [...ticked, show(r[pk])] : ticked.filter((k) => k !== show(r[pk])))} /></td>}
                {t.columns.map((c) => <td key={c.name} className={c.type === "int" || c.type === "float" ? "num" : ""}>
                  <span className="cell">{show(r[c.name])}</span></td>)}
              </tr>))}
          </tbody>
        </table>
        {rows.data && rows.data.items.length === 0 && <p className="muted">No rows{q || filters ? " match" : ""}.</p>}
      </div>
      <div className="row" style={{ marginTop: 8 }}>
        <Button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button>
        <span className="muted">{total ? `${offset + 1}–${Math.min(offset + PAGE, total)} of ${total}` : ""}</span>
        <Button disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
      </div>
      {open !== null && <RowDialog t={t} rowKey={open} edit={edit} onClose={() => setOpen(null)} />}
      {adding && <RowDialog t={t} rowKey={null} edit onClose={() => setAdding(false)} />}
      {bulk && <BulkDelete table={t.name} sel={bulk} onClose={(done) => { setBulk(null); if (done) setTicked([]); }} />}
    </div>
  );
}

function RowDialog({ t, rowKey, edit, onClose }: { t: Tbl; rowKey: string | null; edit: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const one = useQuery({ queryKey: ["db-row", t.name, rowKey], enabled: rowKey !== null,
    queryFn: () => api.get<OneRow>(`/admin/db/tables/${t.name}/rows/${encodeURIComponent(rowKey!)}`) });
  const [vals, setVals] = useState<Record<string, string>>({});
  const [reason, setReason] = useState("");
  const [confirmDel, setConfirmDel] = useState(false);
  const orig = useMemo(() => {
    const r = one.data?.row ?? {};
    return Object.fromEntries(t.columns.map((c) => [c.name, c.type === "json" ? JSON.stringify(r[c.name] ?? null, null, 2) : show(r[c.name])]));
  }, [one.data, t.columns]);
  useEffect(() => setVals(orig), [orig]);
  const insert = rowKey === null;
  const editableCol = (c: Col) => edit && (c.editable || (insert && c.pk && c.type !== "int"));
  const changed = t.columns.filter((c) => editableCol(c) && (insert ? (vals[c.name] ?? "") !== "" : vals[c.name] !== orig[c.name]));
  const done = () => { qc.invalidateQueries({ queryKey: ["db-rows", t.name] }); qc.invalidateQueries({ queryKey: ["db-tables"] }); onClose(); };
  const body = () => ({ values: Object.fromEntries(changed.map((c) => [c.name, c.type === "json" ? JSON.parse(vals[c.name] || "null") : vals[c.name]])), reason });
  const save = useMutation({
    mutationFn: () => insert ? api.post(`/admin/db/tables/${t.name}/rows`, body())
      : api.put(`/admin/db/tables/${t.name}/rows/${encodeURIComponent(rowKey!)}`, body()),
    onSuccess: done,
  });
  const del = useMutation({ mutationFn: () => api.post(`/admin/db/tables/${t.name}/rows/${encodeURIComponent(rowKey!)}/delete`, { reason }), onSuccess: done });
  const deps = one.data?.dependents ?? [];

  return (
    <Dialog open onOpenChange={(_, d) => !d.open && onClose()}>
      <DialogSurface className="db-dialog">
        <DialogBody>
          <DialogTitle><span className="mono">{t.name}</span> · {insert ? "new row" : rowKey}</DialogTitle>
          <DialogContent>
            <ErrorBar error={one.error} />
            {deps.length > 0 && <p className="muted small">Pointed at by: {deps.map((d) => `${d.table}.${d.column} (${d.rows})`).join(", ")}</p>}
            <div className="db-fields">
              {t.columns.filter((c) => !insert || editableCol(c)).map((c) => {
                const v = vals[c.name] ?? "";
                const label = `${c.name}${c.pk ? " (key)" : ""} · ${c.type}${!c.nullable && !c.pk ? " · required" : ""}`;
                if (!editableCol(c)) return <Field key={c.name} label={label}><div className="db-ro mono">{v || <span className="muted">–</span>}</div></Field>;
                if (c.allowed.length) return (
                  <Field key={c.name} label={label}>
                    <Dropdown value={v} selectedOptions={[v]} onOptionSelect={(_, d) => setVals({ ...vals, [c.name]: d.optionValue ?? "" })}>
                      {c.allowed.map((a) => <Option key={a} value={a}>{a}</Option>)}</Dropdown></Field>);
                if (c.type === "bool") return (
                  <Field key={c.name} label={label}>
                    <Dropdown value={v} selectedOptions={[v]} onOptionSelect={(_, d) => setVals({ ...vals, [c.name]: d.optionValue ?? "" })}>
                      <Option value="true">true</Option><Option value="false">false</Option>{c.nullable && <Option value="">(empty)</Option>}</Dropdown></Field>);
                const long = c.type === "text" || c.type === "json";
                return (
                  <Field key={c.name} label={label} hint={c.max_length ? `max ${c.max_length} characters` : c.type === "datetime" ? "ISO format, e.g. 2026-12-15T10:00:00Z" : undefined}>
                    {long ? <Textarea className="mono" rows={c.type === "json" ? 5 : 3} value={v} resize="vertical"
                                      onChange={(_, d) => setVals({ ...vals, [c.name]: d.value })} />
                      : <Input value={v} onChange={(_, d) => setVals({ ...vals, [c.name]: d.value })} />}
                  </Field>);
              })}
            </div>
            {edit && <Field label="Reason (goes to the Audit log)" required style={{ marginTop: 10 }}>
              <Input value={reason} onChange={(_, d) => setReason(d.value)} placeholder="e.g. fix a wrong state after a test run" /></Field>}
            {confirmDel && <MessageBar intent="error" style={{ marginTop: 8 }}><MessageBarBody>
              Delete this row for good? {deps.length ? "It cannot be deleted while other rows point at it." : "This cannot be undone."}</MessageBarBody></MessageBar>}
            <ErrorBar error={save.error ?? del.error} />
          </DialogContent>
          <DialogActions>
            {edit && !insert && (confirmDel
              ? <Button appearance="primary" className="danger-btn" disabled={del.isPending || reason.trim().length < 5} onClick={() => del.mutate()}>Yes, delete</Button>
              : <Button onClick={() => setConfirmDel(true)}>Delete…</Button>)}
            <Button onClick={onClose}>Close</Button>
            {edit && <Button appearance="primary" disabled={save.isPending || changed.length === 0 || reason.trim().length < 5}
                             onClick={() => save.mutate()}>{insert ? "Add row" : `Save ${changed.length || ""} change${changed.length === 1 ? "" : "s"}`}</Button>}
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

interface Sel { keys?: string[]; all?: boolean; q?: string; filters?: Record<string, string>; preset?: string }
interface Preview { table: string; rows: number; linked: { table: string; rows: number }[]; blocked_by: string[]; max: number; sample: string[] }

/** Delete many rows: preview with linked rows → CSV copy downloaded → one transaction, reason + typed table name. */
function BulkDelete({ table, sel, label, onClose }: { table: string; sel: Sel; label?: string; onClose: (done: boolean) => void }) {
  const qc = useQueryClient();
  const pv = useQuery({ queryKey: ["db-bulk-preview", table, JSON.stringify(sel)], queryFn: () => api.post<Preview>(`/admin/db/tables/${table}/bulk/preview`, sel), retry: false });
  const [linked, setLinked] = useState(true);
  const [reason, setReason] = useState("");
  const [confirm, setConfirm] = useState("");
  const [copy, setCopy] = useState(true);
  const [done, setDone] = useState<{ deleted: number; linked: Record<string, number> } | null>(null);
  const run = useMutation({
    mutationFn: async () => {
      if (copy) await downloadFile(`/admin/db/tables/${table}/bulk/export.csv`, `${table}-before-delete.csv`, sel);
      return api.post<{ deleted: number; linked: Record<string, number> }>(`/admin/db/tables/${table}/bulk/delete`, { ...sel, reason, confirm, linked });
    },
    onSuccess: (r) => { setDone(r); ["db-rows", "db-tables", "db-presets"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })); } });
  const p = pv.data;
  const linkedRows = p?.linked.reduce((n, x) => n + x.rows, 0) ?? 0;
  return (
    <Dialog open onOpenChange={() => onClose(!!done)}>
      <DialogSurface>
        <DialogBody>
          <DialogTitle>{label ?? `Delete rows from ${table}`}</DialogTitle>
          <DialogContent>
            <ErrorBar error={pv.error ?? run.error} />
            {done ? <MessageBar intent="success"><MessageBarBody>
              Deleted {done.deleted} row(s) from {table}{Object.keys(done.linked).length ? ` and ${Object.entries(done.linked).map(([k, v]) => `${v} from ${k}`).join(", ")}` : ""}. It is in the Audit log.
            </MessageBarBody></MessageBar> : p && <>
              <p><b>{p.rows}</b> row(s) from <span className="mono">{table}</span>{p.rows ? ` (e.g. ${p.sample.slice(0, 3).join(", ")}${p.rows > 3 ? " …" : ""})` : ""}.</p>
              {p.linked.length > 0 && <>
                <p className="small">Other rows point at them:</p>
                <ul className="small">{p.linked.map((x) => <li key={x.table}><span className="mono">{x.table}</span>: {x.rows}</li>)}</ul>
                <Switch checked={linked} onChange={(_, d) => setLinked(d.checked)} label={`Also delete the ${linkedRows} linked row(s)`} />
                {!linked && <div className="muted small">The delete stops if any linked rows exist.</div>}
              </>}
              {p.blocked_by.length > 0 && <MessageBar intent="error"><MessageBarBody>Linked rows in {p.blocked_by.join(", ")} cannot be deleted here.</MessageBarBody></MessageBar>}
              <Switch checked={copy} onChange={(_, d) => setCopy(d.checked)} label="Download a CSV copy first" />
              <Field label="Reason (goes to the Audit log)" required><Input value={reason} onChange={(_, d) => setReason(d.value)} /></Field>
              <Field label={<>Type <span className="mono">{table}</span> to confirm</>} required>
                <Input value={confirm} onChange={(_, d) => setConfirm(d.value)} aria-label="Confirm table name" /></Field>
              <p className="muted small">All or nothing: if anything fails, nothing is deleted. At most {p.max} rows at once.</p>
            </>}
          </DialogContent>
          <DialogActions>
            {!done && <Button appearance="primary" disabled={!p?.rows || run.isPending || confirm.trim() !== table || reason.trim().length < 5 || (p?.blocked_by.length ?? 0) > 0}
              onClick={() => run.mutate()}>{run.isPending ? "Deleting…" : `Delete ${p?.rows ?? ""}${linked && linkedRows ? ` + ${linkedRows} linked` : ""}`}</Button>}
            <Button onClick={() => onClose(!!done)}>{done ? "Close" : "Cancel"}</Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

/** DEV / UAT one-click clean-ups (same preview and confirmation as any bulk delete). */
function CleanUps() {
  const ps = useQuery({ queryKey: ["db-presets"], queryFn: () => api.get<{ items: { key: string; label: string; table: string }[] }>("/admin/db/presets") });
  const [pick, setPick] = useState<{ key: string; label: string; table: string } | null>(null);
  if (!ps.data?.items.length) return null;
  return (
    <div className="card">
      <div className="card-head"><h3 style={{ margin: 0 }}>Quick clean-ups</h3><span className="muted small">DEV and UAT only · preview first</span></div>
      <div className="row wrap">{ps.data.items.map((p) => <Button key={p.key} size="small" onClick={() => setPick(p)}>{p.label}…</Button>)}</div>
      {pick && <BulkDelete table={pick.table} sel={{ preset: pick.key }} label={pick.label} onClose={() => setPick(null)} />}
    </div>
  );
}
