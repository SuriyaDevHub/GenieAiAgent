"""Admin → Database (managers only): browse tables; outside PROD insert, edit and delete single rows."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from genie_ai import dbadmin
from genie_ai.api.deps import User, current_user

router = APIRouter(prefix="/admin/db", tags=["admin"])


def _run(fn, *a, **k):
    try:
        return fn(*a, **k)
    except dbadmin.DbAdminError as e:
        raise HTTPException(400, str(e)) from e


def _filters(raw: str) -> dict:
    if not raw:
        return {}
    try:
        f = json.loads(raw)
    except json.JSONDecodeError as e:
        raise HTTPException(400, "filters must be JSON") from e
    if not isinstance(f, dict):
        raise HTTPException(400, "filters must be an object")
    return {str(k): str(v) for k, v in f.items()}


@router.get("/tables")
def list_tables() -> dict:
    return dbadmin.tables()


@router.get("/tables/{name}/rows")
def list_rows(name: str, offset: int = 0, limit: int = 50, sort: str = "", desc: bool = True, q: str = "",
              filters: str = "") -> dict:
    return _run(dbadmin.rows, name, offset=offset, limit=limit, sort=sort, desc=desc, q=q, filters=_filters(filters))


@router.get("/tables/{name}/export.csv")
def export(name: str, sort: str = "", desc: bool = True, q: str = "", filters: str = "") -> Response:
    body = _run(dbadmin.export_csv, name, q=q, filters=_filters(filters), sort=sort, desc=desc)
    return Response(body, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


@router.get("/tables/{name}/rows/{key}")
def one_row(name: str, key: str) -> dict:
    return _run(dbadmin.get_row, name, key)


class RowIn(BaseModel):
    values: dict = {}
    reason: str = ""


class ReasonIn(BaseModel):
    reason: str = ""


@router.post("/tables/{name}/rows")
def insert(name: str, body: RowIn, user: User = Depends(current_user)) -> dict:
    return _run(dbadmin.insert_row, name, body.values, user.id, body.reason)


@router.put("/tables/{name}/rows/{key}")
def update(name: str, key: str, body: RowIn, user: User = Depends(current_user)) -> dict:
    return _run(dbadmin.update_row, name, key, body.values, user.id, body.reason)


@router.post("/tables/{name}/rows/{key}/delete")
def delete(name: str, key: str, body: ReasonIn, user: User = Depends(current_user)) -> dict:
    return _run(dbadmin.delete_row, name, key, user.id, body.reason)


# ── bulk delete (outside PROD): preview → CSV copy → delete in one transaction ──────────
class SelectionIn(BaseModel):
    keys: list[str] = []
    all: bool = False  # every row matching q / filters
    q: str = ""
    filters: dict[str, str] = {}
    preset: str = ""


class BulkDeleteIn(SelectionIn):
    reason: str = ""
    confirm: str = ""
    linked: bool = True  # also delete rows in other tables that point at these rows


def _sel(b: SelectionIn) -> dict:
    return {"keys": b.keys[:dbadmin.MAX_BULK], "all": b.all, "q": b.q[:200], "filters": b.filters, "preset": b.preset}


@router.get("/presets")
def presets() -> dict:
    return {"items": dbadmin.presets() if dbadmin.writable_env() else []}


@router.post("/tables/{name}/bulk/preview")
def bulk_preview(name: str, body: SelectionIn) -> dict:
    return _run(dbadmin.bulk_preview, name, _sel(body))


@router.post("/tables/{name}/bulk/export.csv")
def bulk_export(name: str, body: SelectionIn) -> Response:
    data = _run(dbadmin.bulk_export_csv, name, _sel(body))
    return Response(data, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}-before-delete.csv"'})


@router.post("/tables/{name}/bulk/delete")
def bulk_delete(name: str, body: BulkDeleteIn, user: User = Depends(current_user)) -> dict:
    return _run(dbadmin.bulk_delete, name, _sel(body), user.id, body.reason, body.confirm, body.linked)
