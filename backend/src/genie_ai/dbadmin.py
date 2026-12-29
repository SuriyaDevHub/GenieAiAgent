"""Admin → Database: managers browse every table, and outside PROD can insert, edit and delete single rows.

Works from the table definitions in db.py, so it is the same on SQLite (DEV) and SQL Server (UAT / pilot / PROD).
Safeguards: PROD (and the pilot, which runs as prod) is view-only; some tables are always read-only; keys, hashes,
binary data and service-set timestamps cannot be edited; raw (unmasked) columns and session tokens are never shown;
values are checked by type; a delete is refused while other rows point at the row; every change needs a reason and
is written to the audit log with masked old and new values. There is no free SQL.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON as SAJSON
from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    Integer,
    LargeBinary,
    String,
    Text,
    UnicodeText,
    cast,
    func,
    or_,
    select,
)
from sqlalchemy.sql.schema import Column, Table

from genie_ai.config import get_settings
from genie_ai.db import INCIDENT_STATES, Base, audit, session_scope
from genie_ai.masking.masker import get_masker

READ_ONLY_TABLES = {
    "audit_log": "the audit trail is insert-only",
    "user_sessions": "sign-in sessions are managed by the login",
    "embedding_cache": "cached embeddings – edit the knowledge base instead",
    "index_versions": "index versions are created by Build index",
    "jobs": "background job history",
    "intake_objects": "the record of which log files were read",
    "token_usage": "AI cost history",
}
HIDDEN_COLUMNS = {("ticket_requests", "comments_raw"), ("user_sessions", "token_hash"), ("kb_imports", "raw_path")}
LINK_COLUMNS = {"signature", "run_id", "parent_run_id"}  # computed identifiers other rows and files are matched by
SERVICE_TIMESTAMPS = {"created_at", "updated_at", "uploaded_at", "approved_at", "reviewed_at", "at", "last_seen"}
ALLOWED_VALUES = {("incidents", "state"): INCIDENT_STATES}
WARN_TABLES = {
    "incidents": "Editing an incident here skips its emails, Jira updates and rerun checks – prefer the incident page.",
    "known_issues": "Editing a known issue here skips its Jira ticket and user emails – prefer Incidents → Known issues.",
    "jira_tickets": "This is the service's copy of Jira; Jira itself is not changed.",
    "ticket_requests": "Editing a ticket request here does not raise or change the Jira ticket.",
}
MAX_PAGE = 200
MAX_EXPORT = 10_000
LIST_TEXT = 300


class DbAdminError(ValueError):
    pass


def writable_env() -> bool:
    return get_settings().env != "prod"


def _table(name: str) -> Table:
    t = Base.metadata.tables.get(name)
    if t is None:
        raise DbAdminError(f"Unknown table {name!r}")
    return t


def _kind(c: Column) -> str:
    t = c.type
    if isinstance(t, LargeBinary):
        return "binary"
    if isinstance(t, SAJSON):
        return "json"
    if isinstance(t, Boolean):
        return "bool"
    if isinstance(t, DateTime):
        return "datetime"
    if isinstance(t, Integer):
        return "int"
    if isinstance(t, Float):
        return "float"
    if isinstance(t, Text):
        return "text"
    if isinstance(t, String):
        return "string"
    return "string"


def _hidden(t: Table, c: Column) -> bool:
    return (t.name, c.name) in HIDDEN_COLUMNS


def _editable(t: Table, c: Column) -> bool:
    return not (c.primary_key or _kind(c) == "binary" or c.name.endswith("_hash") or c.name in SERVICE_TIMESTAMPS
                or c.name in LINK_COLUMNS
                or _hidden(t, c))


def _read_only_reason(t: Table) -> str:
    if not writable_env():
        return "PROD is view-only"
    if t.name in READ_ONLY_TABLES:
        return READ_ONLY_TABLES[t.name]
    if len(t.primary_key.columns) != 1:
        return "rows have no single key"
    return ""


def _col_info(t: Table, c: Column) -> dict:
    max_len = getattr(c.type, "length", None)
    return {"name": c.name, "type": _kind(c), "pk": c.primary_key, "nullable": bool(c.nullable),
            "editable": _editable(t, c), "max_length": max_len,
            "allowed": list(ALLOWED_VALUES.get((t.name, c.name), [])),
            "fk": [f"{fk.column.table.name}.{fk.column.name}" for fk in c.foreign_keys]}


def tables() -> dict:
    out = []
    with session_scope() as s:
        for t in sorted(Base.metadata.sorted_tables, key=lambda x: x.name):
            try:
                n = int(s.scalar(select(func.count()).select_from(t)) or 0)
            except Exception:  # noqa: BLE001 – a table missing in an old database
                n = None
            out.append({"name": t.name, "rows": n, "read_only": _read_only_reason(t),
                        "pk": [c.name for c in t.primary_key.columns], "warning": WARN_TABLES.get(t.name, ""),
                        "columns": [_col_info(t, c) for c in t.columns if not _hidden(t, c)]})
    return {"env": get_settings().env, "writable": writable_env(), "tables": out}


def _show(c: Column, v: Any, full: bool) -> Any:
    if v is None:
        return None
    k = _kind(c)
    if k == "binary":
        return f"<binary, {len(v)} bytes>"
    if isinstance(v, datetime):
        return v.isoformat()
    if k in ("text", "string") and not full and isinstance(v, str) and len(v) > LIST_TEXT:
        return v[:LIST_TEXT] + "…"
    return v


def _row(t: Table, r, full: bool = False) -> dict:
    m = r._mapping
    return {c.name: _show(c, m[c.name], full) for c in t.columns if not _hidden(t, c)}


def _query(t: Table, q: str, filters: dict[str, str]):
    stmt = select(t)
    cols = {c.name: c for c in t.columns if not _hidden(t, c)}
    for name, val in (filters or {}).items():
        c = cols.get(name)
        if c is None or val == "":
            continue
        k = _kind(c)
        if k in ("text", "string"):
            stmt = stmt.where(c.ilike(f"%{val}%"))
        elif k == "json":
            stmt = stmt.where(cast(c, UnicodeText).ilike(f"%{val}%"))  # NVARCHAR(max) on SQL Server
        elif k != "binary":
            stmt = stmt.where(c == _convert(t, c, val))
    if q:
        texts = [c for c in cols.values() if _kind(c) in ("text", "string")]
        if texts:
            stmt = stmt.where(or_(*[c.ilike(f"%{q}%") for c in texts]))
    return stmt


def rows(name: str, *, offset: int = 0, limit: int = 50, sort: str = "", desc: bool = True, q: str = "",
         filters: dict[str, str] | None = None, full: bool = False) -> dict:
    t = _table(name)
    limit = max(1, min(limit, MAX_PAGE))
    stmt = _query(t, q.strip(), filters or {})
    order = t.columns.get(sort) if sort else None
    if order is not None and _hidden(t, order):
        order = None
    if order is None:
        order = next(iter(t.primary_key.columns), t.c[0])
    with session_scope() as s:
        total = int(s.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        res = s.execute(stmt.order_by(order.desc() if desc else order.asc()).offset(max(0, offset)).limit(limit))
        items = [_row(t, r, full) for r in res]
    return {"total": total, "items": items}


def _pk(t: Table) -> Column:
    cols = list(t.primary_key.columns)
    if len(cols) != 1:
        raise DbAdminError("This table has no single key column")
    return cols[0]


def get_row(name: str, key: str) -> dict:
    t = _table(name)
    pk = _pk(t)
    with session_scope() as s:
        r = s.execute(select(t).where(pk == _convert(t, pk, key))).first()
        if r is None:
            raise DbAdminError("Row not found")
        return {"row": _row(t, r, full=True), "dependents": _dependents(s, t, r._mapping[pk.name])}


def _convert(t: Table, c: Column, v: Any) -> Any:
    """Check and convert one value from the form; raises DbAdminError with a plain message."""
    k = _kind(c)
    if v is None or (isinstance(v, str) and v == "" and k not in ("text", "string")):
        if not c.nullable and not c.primary_key:
            raise DbAdminError(f"{c.name} is required")
        return None
    try:
        if k == "int":
            return int(v)
        if k == "float":
            return float(v)
        if k == "bool":
            if isinstance(v, bool):
                return v
            if str(v).lower() in ("true", "1", "yes"):
                return True
            if str(v).lower() in ("false", "0", "no"):
                return False
            raise ValueError
        if k == "datetime":
            d = v if isinstance(v, datetime) else datetime.fromisoformat(str(v).replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=UTC)
        if k == "json":
            return json.loads(v) if isinstance(v, str) else v
    except (TypeError, ValueError, json.JSONDecodeError) as e:
        raise DbAdminError(f"{c.name}: not a valid {k}") from e
    v = str(v)
    max_len = getattr(c.type, "length", None)
    if max_len and len(v) > max_len:
        raise DbAdminError(f"{c.name}: at most {max_len} characters")
    allowed = ALLOWED_VALUES.get((t.name, c.name))
    if allowed and v not in allowed:
        raise DbAdminError(f"{c.name} must be one of: {', '.join(allowed)}")
    return v


def _check_writable(t: Table) -> None:
    why = _read_only_reason(t)
    if why:
        raise DbAdminError(f"{t.name} cannot be changed here: {why}")


def _clean_reason(reason: str) -> str:
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise DbAdminError("Give a short reason (at least 5 characters) – it goes to the audit log")
    return get_masker().mask(reason[:300]).text


def _masked(v: Any) -> Any:
    if isinstance(v, str):
        return get_masker().mask(v[:500]).text
    if isinstance(v, (dict, list)):
        return get_masker().mask(json.dumps(v, default=str)[:500]).text
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, bytes):
        return f"<{len(v)} bytes>"
    return v


def _values(t: Table, data: dict, *, insert: bool) -> dict:
    out = {}
    for name, v in (data or {}).items():
        c = t.columns.get(name)
        if c is None or _hidden(t, c):
            raise DbAdminError(f"Unknown column {name}")
        if c.primary_key:
            if not insert:
                raise DbAdminError(f"{name} is the key and cannot be changed")
            if isinstance(c.type, Integer):
                continue  # numbered by the database
        elif not _editable(t, c):
            raise DbAdminError(f"{name} cannot be edited")
        out[name] = _convert(t, c, v)
    return out


def insert_row(name: str, data: dict, actor: str, reason: str) -> dict:
    t = _table(name)
    _check_writable(t)
    why = _clean_reason(reason)
    pk = _pk(t)
    vals = _values(t, data, insert=True)
    if not isinstance(pk.type, Integer) and vals.get(pk.name) in (None, ""):
        raise DbAdminError(f"{pk.name} is required")
    for c in t.columns:  # required columns without a default
        if c.name not in vals and not c.nullable and c.default is None and c.server_default is None \
                and not (c.primary_key and isinstance(c.type, Integer)):
            raise DbAdminError(f"{c.name} is required")
    with session_scope() as s:
        res = s.execute(t.insert().values(**vals))
        key = vals.get(pk.name) or (res.inserted_primary_key[0] if res.inserted_primary_key else "")
        audit(s, actor, "db.insert", t.name, key, reason=why, new={k: _masked(v) for k, v in vals.items()})
    return {"key": key}


def update_row(name: str, key: str, data: dict, actor: str, reason: str) -> dict:
    t = _table(name)
    _check_writable(t)
    why = _clean_reason(reason)
    pk = _pk(t)
    vals = _values(t, data, insert=False)
    if not vals:
        raise DbAdminError("Nothing to change")
    kv = _convert(t, pk, key)
    with session_scope() as s:
        old = s.execute(select(t).where(pk == kv)).first()
        if old is None:
            raise DbAdminError("Row not found")
        changed = {k: v for k, v in vals.items() if old._mapping[k] != v}
        if not changed:
            return {"changed": []}
        s.execute(t.update().where(pk == kv).values(**changed))
        audit(s, actor, "db.update", t.name, key, reason=why,
              old={k: _masked(old._mapping[k]) for k in changed}, new={k: _masked(v) for k, v in changed.items()})
    return {"changed": sorted(changed)}


def _dependents(s, t: Table, key_value) -> list[dict]:
    """Rows in other tables whose foreign key points at this row."""
    out = []
    for other in Base.metadata.sorted_tables:
        for c in other.columns:
            for fk in c.foreign_keys:
                if fk.column.table is t:
                    n = int(s.scalar(select(func.count()).select_from(other).where(c == key_value)) or 0)
                    if n:
                        out.append({"table": other.name, "column": c.name, "rows": n})
    return out


def delete_row(name: str, key: str, actor: str, reason: str) -> dict:
    t = _table(name)
    _check_writable(t)
    why = _clean_reason(reason)
    pk = _pk(t)
    kv = _convert(t, pk, key)
    with session_scope() as s:
        old = s.execute(select(t).where(pk == kv)).first()
        if old is None:
            raise DbAdminError("Row not found")
        deps = _dependents(s, t, kv)
        if deps:
            raise DbAdminError("Other rows point at this row – remove them first: " +
                               ", ".join(f"{d['table']}.{d['column']} ({d['rows']})" for d in deps))
        s.execute(t.delete().where(pk == kv))
        audit(s, actor, "db.delete", t.name, key, reason=why,
              old={c.name: _masked(old._mapping[c.name]) for c in t.columns if not _hidden(t, c)})
    return {"deleted": key}


def export_csv(name: str, *, q: str = "", filters: dict[str, str] | None = None, sort: str = "", desc: bool = True) -> str:
    t = _table(name)
    data = rows(name, offset=0, limit=MAX_PAGE, sort=sort, desc=desc, q=q, filters=filters, full=True)
    total = data["total"]
    items = data["items"]
    off = MAX_PAGE
    while off < min(total, MAX_EXPORT):
        items += rows(name, offset=off, limit=MAX_PAGE, sort=sort, desc=desc, q=q, filters=filters, full=True)["items"]
        off += MAX_PAGE
    cols = [c.name for c in t.columns if not _hidden(t, c)]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in items[:MAX_EXPORT]:
        w.writerow([json.dumps(r[c]) if isinstance(r[c], (dict, list)) else ("" if r[c] is None else r[c]) for c in cols])
    return buf.getvalue()


# ── bulk delete: selected rows, every row matching a filter, or a clean-up preset ─────────
MAX_BULK = 5000
CHUNK = 500  # SQL Server takes at most ~2100 parameters in one statement


def _presets() -> dict:
    from datetime import timedelta

    from genie_ai.db import utcnow

    old = utcnow() - timedelta(days=30)
    return {
        "test_users": {"label": "Everything for test users 452xxxx (runs, their incidents and ticket requests)",
                       "table": "runs", "where": lambda t: t.c.user_id.like("452%")},
        "ai_calls_30d": {"label": "AI call records older than 30 days", "table": "ai_calls",
                         "where": lambda t: t.c.at < old},
        "notifications_30d": {"label": "Emails (sent or previewed) older than 30 days", "table": "notifications",
                              "where": lambda t: t.c.created_at < old},
    }


def presets() -> list[dict]:
    return [{"key": k, "label": v["label"], "table": v["table"]} for k, v in _presets().items()]


def _chunks(xs: list) -> list[list]:
    return [xs[i:i + CHUNK] for i in range(0, len(xs), CHUNK)]


def _selected_keys(s, t: Table, sel: dict) -> list:
    """The primary keys a bulk action covers: ticked keys, all rows matching the filter, or a preset."""
    pk = _pk(t)
    if sel.get("preset"):
        p = _presets().get(sel["preset"])
        if p is None or p["table"] != t.name:
            raise DbAdminError("Unknown clean-up")
        stmt = select(pk).where(p["where"](t))
    elif sel.get("all"):
        stmt = select(_query(t, (sel.get("q") or "").strip(), sel.get("filters") or {}).subquery().c[pk.name])
    else:
        keys = [_convert(t, pk, k) for k in (sel.get("keys") or [])]
        if not keys:
            raise DbAdminError("Tick at least one row")
        found = []
        for ch in _chunks(list(dict.fromkeys(keys))):
            found += list(s.scalars(select(pk).where(pk.in_(ch))))
        if len(found) > MAX_BULK:
            raise DbAdminError(f"At most {MAX_BULK} rows at once")
        return found
    keys = list(s.scalars(stmt.limit(MAX_BULK + 1)))
    if len(keys) > MAX_BULK:
        raise DbAdminError(f"This matches more than {MAX_BULK} rows – narrow the filter and delete in parts")
    return keys


def _plan(s, t: Table, keys: list, seen: set | None = None) -> list[tuple[Table, list]]:
    """Every row that points (by foreign key) at the selected rows, at any depth – deepest first."""
    seen = seen or {t.name}
    out: list[tuple[Table, list]] = []
    if not keys:
        return out
    pk = _pk(t)
    for other in Base.metadata.sorted_tables:
        for c in other.columns:
            for fk in c.foreign_keys:
                if fk.column.table is not t or other.name in seen:
                    continue
                ref = []
                for ch in _chunks(keys):
                    ref += list(s.scalars(select(fk.column).where(pk.in_(ch))))
                okey = _pk(other)
                child = []
                for ch in _chunks(ref):
                    child += list(s.scalars(select(okey).where(c.in_(ch))))
                child = list(dict.fromkeys(child))
                if child:
                    out = _plan(s, other, child, seen | {other.name}) + out + [(other, child)]
    return out


def bulk_preview(name: str, sel: dict) -> dict:
    t = _table(name)
    _check_writable(t)
    with session_scope() as s:
        keys = _selected_keys(s, t, sel)
        plan = _plan(s, t, keys)
    linked = {}
    for other, ks in plan:
        linked[other.name] = linked.get(other.name, 0) + len(ks)
    blocked = [n for n in linked if n in READ_ONLY_TABLES]
    return {"table": t.name, "rows": len(keys), "linked": [{"table": k, "rows": v} for k, v in linked.items()],
            "blocked_by": blocked, "max": MAX_BULK, "sample": [str(k) for k in keys[:10]]}


def bulk_export_csv(name: str, sel: dict) -> str:
    """The rows about to be deleted, as CSV – the console downloads it before deleting."""
    t = _table(name)
    pk = _pk(t)
    cols = [c for c in t.columns if not _hidden(t, c)]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c.name for c in cols])
    with session_scope() as s:
        keys = _selected_keys(s, t, sel)
        for ch in _chunks(keys):
            for r in s.execute(select(t).where(pk.in_(ch))):
                vals = [_show(c, r._mapping[c.name], True) for c in cols]
                w.writerow([json.dumps(v) if isinstance(v, (dict, list)) else ("" if v is None else v) for v in vals])
    return buf.getvalue()


def bulk_delete(name: str, sel: dict, actor: str, reason: str, confirm: str, linked: bool = True) -> dict:
    """Delete many rows in one transaction (all or nothing). Linked rows in other tables go too unless linked=False,
    in which case the delete stops when any exist. Needs a reason and the table name typed as confirmation."""
    t = _table(name)
    _check_writable(t)
    why = _clean_reason(reason)
    if (confirm or "").strip() != t.name:
        raise DbAdminError(f"Type the table name ({t.name}) to confirm")
    pk = _pk(t)
    with session_scope() as s:
        keys = _selected_keys(s, t, sel)
        if not keys:
            raise DbAdminError("Nothing matches – nothing deleted")
        plan = _plan(s, t, keys)
        if plan and not linked:
            raise DbAdminError("Other rows point at these rows: " +
                               ", ".join(f"{o.name} ({len(k)})" for o, k in plan) + " – tick 'also delete linked rows'")
        for other, _ks in plan:
            if other.name in READ_ONLY_TABLES:
                raise DbAdminError(f"Linked rows in {other.name} cannot be deleted here")
        counts: dict[str, int] = {}
        for other, ks in plan:  # deepest first
            opk = _pk(other)
            for ch in _chunks(ks):
                s.execute(other.delete().where(opk.in_(ch)))
            counts[other.name] = counts.get(other.name, 0) + len(ks)
        for ch in _chunks(keys):
            s.execute(t.delete().where(pk.in_(ch)))
        audit(s, actor, "db.bulk_delete", t.name, f"{len(keys)} rows", reason=why, preset=sel.get("preset") or "",
              keys=[str(k) for k in keys[:MAX_BULK]], linked=counts)
    return {"deleted": len(keys), "linked": counts}
