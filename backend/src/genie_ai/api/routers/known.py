"""Known issues: one record and one Jira ticket per root cause (Incidents → Known issues). L2 confirms during the POC."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from genie_ai import known_issues as ki
from genie_ai.api.deps import User, current_user, sees_user_ids
from genie_ai.config import get_settings
from genie_ai.contracts import IntegrationError

router = APIRouter(tags=["known-issues"])


class ConfirmIn(BaseModel):
    raise_jira: bool = False
    jira_key: str = Field("", max_length=50)
    workaround: str | None = Field(None, max_length=2000)


class UpdateIn(BaseModel):
    title: str | None = Field(None, max_length=255)
    workaround: str | None = Field(None, max_length=2000)
    l2_note: str | None = Field(None, max_length=2000)


class StatusIn(BaseModel):
    status: str = Field(..., pattern="^(dismissed|resolved|proposed)$")


class MergeIn(BaseModel):
    into_id: int


class L1CheckIn(BaseModel):
    verdict: str = Field(..., pattern="^(correct|wrong|partial)$")
    corrected_category: str = ""
    steps: list[str] = Field(default_factory=list, max_length=5)
    note: str = Field("", max_length=1000)
    approve: bool = False
    overwrite: bool = False


class RerunCloseIn(BaseModel):
    action: str = Field(..., pattern="^(close|jira|intermittent|keep)$")


class MoveIn(BaseModel):
    known_issue_id: int | None = None
    reason: str = ""


def _wrap(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ki.KnownIssueError as e:
        raise HTTPException(400, str(e)) from e
    except IntegrationError as e:
        raise HTTPException(502, str(e)) from e


@router.get("/known-issues")
def listing(status: str = "", bot: str = "") -> dict:
    s = get_settings()
    return {"enabled": s.known_issues_enabled, "jira_enabled": s.jira_enabled,
            "rules": {"defect_min_runs": s.known_issue_defect_min_runs,
                      "user_side_min_users": s.known_issue_user_side_min_users,
                      "user_side_min_runs": s.known_issue_user_side_min_runs, "window_days": s.known_issue_window_days,
                      "digest_hours": s.known_issue_digest_hours},
            "items": ki.listing(status, bot)}


# ── In Testing ────────────────────────────────────────────────────────────────────────
class TestingSettingsIn(BaseModel):
    testing_statuses: list[str] | None = None
    reminder_business_days: int | None = None
    team_notice_business_days: int | None = None


@router.get("/known-issues/testing-settings")
def testing_settings() -> dict:
    from genie_ai import ki_testing

    return ki_testing.settings()


@router.put("/known-issues/testing-settings")
def put_testing_settings(body: TestingSettingsIn, user: User = Depends(current_user)) -> dict:
    from genie_ai import ki_testing

    try:
        return ki_testing.set_settings(body.model_dump(), user.id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


class GroupingSettingsIn(BaseModel):
    similar: float | None = None
    suggest: float | None = None
    auto_ticket: bool | None = None
    auto_ticket_users: int | None = None
    auto_ticket_runs: int | None = None
    cross_bot: bool | None = None
    shared_code: list[str] | None = None


@router.get("/known-issues/grouping-settings")
def grouping_settings() -> dict:
    return ki.grouping_settings()


@router.put("/known-issues/grouping-settings")  # managers (not in the admin policy list)
def put_grouping_settings(body: GroupingSettingsIn, user: User = Depends(current_user)) -> dict:
    try:
        return ki.save_grouping_settings(body.model_dump(exclude_none=True), user.id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/known-issues/{ki_id}/grouping-ok")
def grouping_ok(ki_id: int, user: User = Depends(current_user)) -> dict:
    """L2 checked a grouping made from similar wording: it is right."""
    try:
        return ki.grouping_checked(ki_id, user.id)
    except ki.KnownIssueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/known-issues/{ki_id}/testing-reminder")
def testing_reminder(ki_id: int, user: User = Depends(current_user)) -> dict:
    from genie_ai import ki_testing

    try:
        return {"users": ki_testing.send_reminder(ki_id, user.id)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/known-issues/{ki_id}")
def get_one(ki_id: int, user: User = Depends(current_user)) -> dict:
    return _wrap(ki.get, ki_id, sees_user_ids(user))


@router.post("/known-issues/rebuild")
def rebuild(user: User = Depends(current_user)) -> dict:
    return ki.rebuild(user.id)


@router.post("/known-issues/{ki_id}/confirm")
def confirm(ki_id: int, body: ConfirmIn, user: User = Depends(current_user)) -> dict:
    return _wrap(ki.confirm, ki_id, user.id, raise_jira=body.raise_jira, jira_key=body.jira_key,
                 workaround=body.workaround)


@router.post("/known-issues/{ki_id}/l1-check")
def l1_check(ki_id: int, body: L1CheckIn, user: User = Depends(current_user)) -> dict:
    """L2 judges the L1 answer once for all runs of the known issue (accuracy + optional verified answer)."""
    _wrap(ki.check_l1, ki_id, user.id, verdict=body.verdict, corrected_category=body.corrected_category,
          steps=body.steps, note=body.note, approve=body.approve, overwrite=body.overwrite)
    return ki.get(ki_id, sees_user_ids(user))


@router.post("/known-issues/{ki_id}/reruns-ok")
def reruns_ok(ki_id: int, body: RerunCloseIn, user: User = Depends(current_user)) -> dict:
    """Every affected user reran OK: close the issue (no ticket) or raise a Jira ticket for the record."""
    _wrap(ki.close_after_reruns, ki_id, user.id, body.action)
    return ki.get(ki_id, sees_user_ids(user))


@router.post("/known-issues/{ki_id}/rerun-workaround")
def rerun_workaround(ki_id: int, user: User = Depends(current_user)) -> dict:
    """L2 approves "run the task once more" as the users' workaround (suggested after several recoveries)."""
    return _wrap(ki.add_rerun_workaround, ki_id, user.id)


@router.post("/known-issues/{ki_id}/update")
def update(ki_id: int, body: UpdateIn, user: User = Depends(current_user)) -> dict:
    return _wrap(ki.update, ki_id, user.id, title=body.title, workaround=body.workaround, l2_note=body.l2_note)


class AfterFixIn(BaseModel):
    action: str  # reopen | new
    jira_key: str = ""


@router.post("/known-issues/{ki_id}/after-fix")
def after_fix(ki_id: int, body: AfterFixIn, user: User = Depends(current_user)) -> dict:
    """Regression or ticket closed without a fix: L2 reopens the ticket or raises a new one linked to it."""
    return _wrap(ki.after_fix, ki_id, user.id, action=body.action, jira_key=body.jira_key)


@router.post("/known-issues/{ki_id}/status")
def set_status(ki_id: int, body: StatusIn, user: User = Depends(current_user)) -> dict:
    return _wrap(ki.set_status, ki_id, body.status, user.id)


@router.post("/known-issues/{ki_id}/merge")
def merge(ki_id: int, body: MergeIn, user: User = Depends(current_user)) -> dict:
    return _wrap(ki.merge, ki_id, body.into_id, user.id)


@router.post("/incidents/{inc_id}/known-issue")
def move(inc_id: int, body: MoveIn, user: User = Depends(current_user)) -> dict:
    return _wrap(ki.move_incident, inc_id, body.known_issue_id, user.id, body.reason)

