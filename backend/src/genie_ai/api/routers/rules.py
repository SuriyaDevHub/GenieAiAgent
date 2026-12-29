"""Systems & outages, known-error rules and known-issue conditions – edited by L2 in the console (no restart).

Permissions (see genie_ai/auth.py POLICY): reading is open to every signed-in user; saving rules and systems needs
L2 (admin). Marking a system down / recovered is allowed for L2 and for the system's listed outage contacts – that
check is made here, because it depends on the system.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from genie_ai import auth, rules_store
from genie_ai.api.deps import User, current_user
from genie_ai.config import get_settings
from genie_ai.db import DependencyIncident, Incident, KnownIssue, audit, session_scope, utcnow
from genie_ai.triage.knowledge import get_knowledge

router = APIRouter(tags=["rules"])


def _is_l2(user: User) -> bool:
    return any(auth.RANK.get(r, -1) >= auth.RANK["admin"] for r in user.roles)


def _bad(e: Exception) -> HTTPException:
    return HTTPException(400, str(e))


# ── systems & outages ─────────────────────────────────────────────────────────────────
def _outage(di: DependencyIncident | None) -> dict | None:
    if di is None:
        return None
    return {"id": di.id, "state": di.state, "source": di.source, "opened_at": di.opened_at, "opened_by": di.opened_by,
            "note": di.note, "user_message": di.user_message, "eta": di.eta, "affected_runs": di.affected_runs}


@router.get("/systems")
def systems(user: User = Depends(current_user)) -> dict:
    from genie_ai.db import SystemDef

    k = get_knowledge(get_settings())
    l2 = _is_l2(user)
    with session_scope() as s:
        open_dis = {d.dependency_id: d for d in s.scalars(select(DependencyIncident).where(
            DependencyIncident.state.in_(["OPEN", "SUSPECTED"])))}
        rows = list(s.scalars(select(SystemDef).order_by(SystemDef.id)))
        recent = [_outage(d) | {"system": d.dependency_id, "recovered_at": d.recovered_at}
                  for d in s.scalars(select(DependencyIncident).order_by(DependencyIncident.id.desc()).limit(30))]
        out = []
        for r in rows:
            dep = k.dependencies.get(r.id)
            out.append({"id": r.id, "active": r.active, "version": r.version, "updated_by": r.updated_by,
                        "updated_at": r.updated_at, "data": r.data, "outage": _outage(open_dis.get(r.id)),
                        "can_declare": l2 or bool(dep and dep.may_declare(user.id))})
    return {"systems": out, "recent_outages": recent, "can_edit": l2, "source": k.source}


class SaveIn(BaseModel):
    data: dict
    active: bool = True


def _need_l2(user: User) -> None:
    if not _is_l2(user):
        raise HTTPException(403, "Only Genie L2 can change this")


@router.put("/systems/{sid}")
def save_system(sid: str, body: SaveIn, user: User = Depends(current_user)) -> dict:
    _need_l2(user)
    try:
        out = rules_store.save("system", sid, body.data, user.id, active=body.active)
    except rules_store.RuleError as e:
        raise _bad(e) from e
    _publish()
    return out


class ActiveIn(BaseModel):
    active: bool


@router.post("/systems/{sid}/active")
def system_active(sid: str, body: ActiveIn, user: User = Depends(current_user)) -> dict:
    _need_l2(user)
    try:
        out = rules_store.set_active("system", sid, body.active, user.id)
    except rules_store.RuleError as e:
        raise HTTPException(404, str(e)) from e
    _publish()
    return out


class DeclareIn(BaseModel):
    note: str = Field("", max_length=500)  # internal (L2 / owner team)
    user_message: str = Field("", max_length=1000)  # shown to users whose bot fails while it is down
    eta: str = Field("", max_length=100)  # "15:00", "end of day"


def declare_outage(sid: str, body: DeclareIn, user: User) -> dict:
    k = get_knowledge(get_settings())
    dep = k.dependencies.get(sid)
    if dep is None:
        raise HTTPException(404, "Unknown system")
    if not (_is_l2(user) or dep.may_declare(user.id)):
        raise HTTPException(403, f"Only Genie L2 or the outage contacts of {dep.name} can mark it down")
    try:
        rules_store._no_personal_data([body.user_message, body.eta])
    except rules_store.RuleError as e:
        raise _bad(e) from e
    with session_scope() as s:
        di = s.scalar(select(DependencyIncident).where(DependencyIncident.dependency_id == sid,
                                                       DependencyIncident.state.in_(["OPEN", "SUSPECTED"])))
        new = di is None
        before = (di.eta, di.user_message) if di is not None else ("", "")
        if di is None:
            di = DependencyIncident(dependency_id=sid, state="OPEN", source="manual", opened_by=user.id)
            s.add(di)
        di.state = "OPEN"
        di.note = body.note or di.note
        di.user_message = body.user_message or di.user_message
        di.eta = body.eta or di.eta
        s.flush()
        audit(s, user.id, "dependency.declared" if new else "dependency.updated", "dependency_incident", di.id,
              dependency=sid, eta=di.eta)
        di_id = di.id
        changed = not new and (di.eta, di.user_message) != before
    _publish()
    from genie_ai.notify import events

    if new:
        events.outage_opened(di_id)
    elif changed:  # new ETA or message: users who already failed see it in their window and get one email
        from genie_ai.intake.processor import update_status_for_outage

        update_status_for_outage(di_id)
        events.outage_updated(di_id)
    return {"id": di_id, "new": new, "updated_users": changed}


def recover_outage(di_id: int, user: User) -> dict:
    with session_scope() as s:
        di = s.get(DependencyIncident, di_id)
        if di is None:
            raise HTTPException(404, "Not found")
        sid = di.dependency_id
    dep = get_knowledge(get_settings()).dependencies.get(sid)
    if not (_is_l2(user) or (dep and dep.may_declare(user.id))):
        raise HTTPException(403, "Only Genie L2 or the system's outage contacts can mark it recovered")
    with session_scope() as s:
        di = s.get(DependencyIncident, di_id)
        if di.state == "RECOVERED":
            return {"id": di_id, "state": "RECOVERED"}
        di.state, di.recovered_at = "RECOVERED", utcnow()
        audit(s, user.id, "dependency.recovered", "dependency_incident", di_id, dependency=sid)
    _publish()
    from genie_ai.notify import events

    events.outage_recovered(di_id)
    return {"id": di_id, "state": "RECOVERED"}


@router.post("/systems/{sid}/declare")
def declare(sid: str, body: DeclareIn, user: User = Depends(current_user)) -> dict:
    return declare_outage(sid, body, user)


@router.post("/outages/{di_id}/recover")
def recover(di_id: int, user: User = Depends(current_user)) -> dict:
    return recover_outage(di_id, user)


def _publish() -> None:
    try:
        from genie_ai.intake.processor import publish_dependencies

        publish_dependencies()
    except Exception:  # noqa: BLE001 – S3 not reachable: the next change publishes it
        pass


# ── rules ─────────────────────────────────────────────────────────────────────────────
@router.get("/rules")
def rules() -> dict:
    from genie_ai.db import RuleDef

    with session_scope() as s:
        rows = [{"id": r.id, "position": r.position, "active": r.active, "version": r.version,
                 "updated_by": r.updated_by, "updated_at": r.updated_at, "data": r.data}
                for r in s.scalars(select(RuleDef).order_by(RuleDef.position, RuleDef.id))]
    settings = get_settings()
    k = get_knowledge(settings)
    from genie_ai.triage.engine import DEFAULT_STEPS, DEFAULT_TEXT

    builtin = {str(r.get("id")) for r in rules_store._yaml(settings.config_dir / "rules.yaml") if r.get("id")}
    for r in rows:
        r["builtin"] = r["id"] in builtin
    return {"rules": rows, "systems": [{"id": d.id, "name": d.name} for d in k.dependencies.values()],
            "categories": list(rules_store.CATEGORIES), "failure_types": [f for f in rules_store.FAILURE_TYPES if f],
            "source": k.source,
            "templates": {c: {"title": DEFAULT_TEXT.get(c, ("", ""))[0], "message": DEFAULT_TEXT.get(c, ("", ""))[1],
                              "steps": list(DEFAULT_STEPS.get(c, []))}
                          for c in rules_store.CATEGORIES},
            "common_exceptions": COMMON_EXCEPTIONS}


# Exceptions the C# bots commonly throw, with a plain name for the rule editor's picker.
COMMON_EXCEPTIONS = [
    ("NullReferenceException", "Something the bot expected was missing (null)"),
    ("ArgumentNullException", "A required value was not passed"),
    ("ArgumentOutOfRangeException", "A value was outside the allowed range"),
    ("IndexOutOfRangeException", "A list or table was shorter than expected"),
    ("KeyNotFoundException", "A lookup value was not found"),
    ("InvalidOperationException", "The bot did a step at the wrong time"),
    ("FormatException", "A value had the wrong format (date, number)"),
    ("InvalidCastException", "A value was of the wrong type"),
    ("FileNotFoundException", "A file was not found"),
    ("DirectoryNotFoundException", "A folder was not found"),
    ("IOException", "A file was in use or could not be written"),
    ("UnauthorizedAccessException", "No permission to a file or folder"),
    ("COMException", "Excel or another Office app refused the action"),
    ("TimeoutException", "A system took too long to answer"),
    ("WebException", "A web service call failed"),
    ("HttpRequestException", "A web service call failed"),
    ("SqlException", "The bot's database call failed"),
    ("OutOfMemoryException", "The PC ran out of memory"),
    ("ThreadAbortException", "The run was stopped"),
    ("ConfigurationErrorsException", "A bot setting is missing or wrong"),
    ("NotImplementedException", "The bot reached a step that is not built yet"),
]
COMMON_EXCEPTIONS = [{"type": t, "label": label} for t, label in COMMON_EXCEPTIONS]


@router.put("/rules/{rid}")
def save_rule(rid: str, body: SaveIn, user: User = Depends(current_user)) -> dict:
    try:
        return rules_store.save("rule", rid, body.data, user.id, active=body.active)
    except rules_store.RuleError as e:
        raise _bad(e) from e


@router.post("/rules/{rid}/active")
def rule_active(rid: str, body: ActiveIn, user: User = Depends(current_user)) -> dict:
    try:
        return rules_store.set_active("rule", rid, body.active, user.id)
    except rules_store.RuleError as e:
        raise HTTPException(404, str(e)) from e


class OrderIn(BaseModel):
    ids: list[str]


@router.post("/rules/reorder")
def reorder(body: OrderIn, user: User = Depends(current_user)) -> dict:
    rules_store.reorder(body.ids, user.id)
    return {"ok": True}


@router.get("/{kind}/{item_id}/versions")
def versions(kind: str, item_id: str) -> dict:
    if kind not in ("rules", "systems"):
        raise HTTPException(404, "Not found")
    return {"versions": rules_store.history(kind[:-1], item_id)}


@router.post("/{kind}/{item_id}/restore/{version}")
def restore(kind: str, item_id: str, version: int, user: User = Depends(current_user)) -> dict:
    if kind not in ("rules", "systems"):
        raise HTTPException(404, "Not found")
    _need_l2(user)
    try:
        out = rules_store.restore(kind[:-1], item_id, version, user.id)
    except rules_store.RuleError as e:
        raise _bad(e) from e
    if kind == "systems":
        _publish()
    return out


class TestIn(BaseModel):
    match: dict
    days: int = Field(30, ge=1, le=90)


@router.post("/rules/test")
def test(body: TestIn) -> dict:
    """Which incidents of the last N days a condition matches (rules and known-issue conditions)."""
    try:
        return rules_store.test_match(body.match, body.days)
    except rules_store.RuleError as e:
        raise _bad(e) from e


@router.get("/known-errors/unexplained")
def unexplained(days: int = Query(90, ge=7, le=365)) -> dict:
    from genie_ai import known_errors

    return {"items": known_errors.unexplained(days)}


@router.get("/known-errors/unused")
def unused(days: int = Query(90, ge=7, le=365)) -> dict:
    from genie_ai import known_errors

    return {"items": known_errors.unused(days)}


class DraftIn(BaseModel):
    exception_type: str = Field(..., min_length=2, max_length=255)


@router.post("/known-errors/ai-draft/estimate")
def ai_draft_estimate(body: DraftIn) -> dict:
    from genie_ai import known_errors

    return known_errors.estimate(body.exception_type)


@router.post("/known-errors/ai-draft")
def ai_draft(body: DraftIn, user: User = Depends(current_user)) -> dict:
    from genie_ai import known_errors
    from genie_ai.l2_suggest import SuggestError

    try:
        return known_errors.ai_draft(body.exception_type, user.id)
    except SuggestError as e:
        raise HTTPException(409, str(e)) from e


@router.get("/rules/draft-from-incident/{inc_id}")
def draft_from_incident(inc_id: int) -> dict:
    """A rule pre-filled from an incident (its error type and the stable part of its message) for L2 to edit."""
    with session_scope() as s:
        inc = s.get(Incident, inc_id)
        if inc is None:
            raise HTTPException(404, "Not found")
        return rules_store.draft_rule(inc)


# ── export / import (UAT → PROD) ──────────────────────────────────────────────────────
@router.get("/rules-export")
def export() -> dict:
    return rules_store.export_all()


class ImportIn(BaseModel):
    doc: dict
    apply: bool = False


@router.post("/rules-import")
def import_(body: ImportIn, user: User = Depends(current_user)) -> dict:
    try:
        out = rules_store.import_all(body.doc, user.id, apply=body.apply)
    except rules_store.RuleError as e:
        raise _bad(e) from e
    if body.apply:
        _publish()
    return out


# ── known-issue conditions ────────────────────────────────────────────────────────────
class ConditionsIn(BaseModel):
    conditions: list[dict] = Field(default_factory=list, max_length=10)


@router.put("/known-issues/{ki_id}/conditions")
def ki_conditions(ki_id: int, body: ConditionsIn, user: User = Depends(current_user)) -> dict:
    try:
        clean = [rules_store.clean_match(c) for c in body.conditions]
    except rules_store.RuleError as e:
        raise _bad(e) from e
    with session_scope() as s:
        ki = s.get(KnownIssue, ki_id)
        if ki is None:
            raise HTTPException(404, "Not found")
        ki.conditions = clean
        audit(s, user.id, "known_issue.conditions", "known_issue", ki_id, conditions=len(clean))
    from genie_ai import known_issues

    known_issues.reset_condition_cache()
    return {"id": ki_id, "conditions": clean}
