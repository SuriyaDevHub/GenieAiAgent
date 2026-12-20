"""Per-user open incidents for GenieGuard: incidents/users/<employee no.>/open.json (FR-23).

GenieGuard reads it at start-up and just before each task, so it knows about a failure that is still waiting even
when the window was closed or the PC was replaced. One entry per bot + task (the latest open incident):

    {"user_id": "...", "updated_at": "...", "tasks": [{"bot", "task", "incident", "run_id", "failed_at", "title",
      "phase": waiting_rerun | ticket | fix_ready | with_support, "ticket": "GIAT-1" | "", "message"}]}

No names, e-mails, paths or log text – the employee number is already in the bot log file names.
Written only when the content changed; an empty list is written once when the last open incident is settled.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from genie_ai.db import ControlSetting, Incident, KnownIssue, Run, TicketRequest, session_scope, utcnow

log = logging.getLogger(__name__)

PREFIX = "incidents/users/"
_STATE_KEY = "user_open_hashes"
_USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
OPEN_STATES = ("DIAGNOSED", "AWAITING_RERUN", "FIX_FAILED", "TICKET_REQUESTED", "TICKET_RAISED", "TICKET_RESOLVED")


def key_for(user_id: str) -> str:
    return f"{PREFIX}{user_id}/open.json"


def _phase(s, inc: Incident) -> tuple[str, str]:
    from genie_ai.intake import lifecycle
    from genie_ai.ki_testing import TESTING

    ki = s.get(KnownIssue, inc.known_issue_id) if inc.known_issue_id else None
    if inc.state == "TICKET_RESOLVED" or (ki is not None and ki.status in (*TESTING, "fix_released")):
        return "fix_ready", (ki.jira_key if ki is not None else "") or _own_key(s, inc)
    if inc.state in ("TICKET_REQUESTED", "TICKET_RAISED") or lifecycle._with_l2(s, inc):
        return "ticket", (ki.jira_key if ki is not None and ki.jira_key else "") or _own_key(s, inc)
    if inc.state == "FIX_FAILED":
        return "with_support", ""
    return "waiting_rerun", ""


def _own_key(s, inc: Incident) -> str:
    return s.scalar(select(TicketRequest.jira_key).where(TicketRequest.incident_id == inc.id,
                                                         TicketRequest.jira_key != "").limit(1)) or ""


def _message(e: dict) -> str:
    when = e["failed_at"][:10]
    if e["phase"] == "fix_ready":
        return f"A fix is ready for {e['task'] or e['bot']} – run the task now."
    if e["phase"] == "ticket":
        t = f"Ticket {e['ticket']}" if e["ticket"] else "A ticket"
        return (f"{t} is open for your failure of {when}. Genie support will email you when it is fixed – "
                "you can keep running your tasks.")
    if e["phase"] == "with_support":
        return f"Your failure of {when} is with Genie support. You can keep running your tasks."
    return f"Your last run of {e['task'] or e['bot']} on {when} failed: {e['title']}. This run will count as your rerun."


def build(s, user_id: str) -> list[dict]:
    rows = s.execute(select(Incident, Run).join(Run, Run.run_id == Incident.run_id).where(
        Run.user_id == user_id, Run.origin != "replay", Incident.state.in_(OPEN_STATES))
        .order_by(Incident.id.desc())).all()
    out: dict[tuple[str, str], dict] = {}
    for inc, run in rows:
        k = (inc.bot, inc.task or "")
        if k in out:
            continue  # the latest open incident of this task only
        phase, ticket = _phase(s, inc)
        e = {"bot": inc.bot, "task": inc.task or "", "incident": inc.id, "run_id": run.run_id,
             "failed_at": (inc.created_at.replace(tzinfo=inc.created_at.tzinfo or UTC)).isoformat(),
             "title": str((inc.decision or {}).get("title") or "the bot stopped")[:120], "phase": phase, "ticket": ticket}
        e["message"] = _message(e)
        out[k] = e
    return sorted(out.values(), key=lambda e: (e["bot"], e["task"]))


def publish(store=None, days: int = 30) -> dict:
    """Rewrite open.json for every user whose open incidents changed. Cheap: content hashes are remembered."""
    since = utcnow() - timedelta(days=days)
    with session_scope() as s:
        users = {u for u in s.scalars(select(Run.user_id).join(Incident, Incident.run_id == Run.run_id).where(
            Incident.updated_at >= since)) if u and _USER_RE.match(u)}
        row = s.get(ControlSetting, _STATE_KEY)
        hashes: dict = dict((row.value or {}) if row else {})
        users |= {u for u, h in hashes.items() if h != _EMPTY}  # users whose list may have become empty
        docs = {u: build(s, u) for u in users}
    if not docs:
        return {"written": 0}
    if store is None:
        from genie_ai.config import get_settings
        from genie_ai.connectors.storage import get_store

        store = get_store(get_settings())
    written = 0
    for u, tasks in docs.items():
        h = _hash(tasks)
        if hashes.get(u) == h:
            continue
        doc = {"user_id": u, "updated_at": datetime.now(UTC).isoformat(), "tasks": tasks}
        try:
            store.put(key_for(u), json.dumps(doc, indent=1).encode())
        except Exception as e:  # noqa: BLE001 – next pass retries
            log.warning("open.json for a user failed: %s", type(e).__name__)
            continue
        hashes[u] = h
        written += 1
    hashes = {u: h for u, h in hashes.items() if h != _EMPTY or u in docs}
    with session_scope() as s:
        row = s.get(ControlSetting, _STATE_KEY)
        if row is None:
            s.add(ControlSetting(key=_STATE_KEY, value=hashes))
        else:
            row.value = hashes
    return {"written": written, "users": len(docs)}


def _hash(tasks: list[dict]) -> str:
    return hashlib.sha256(json.dumps(tasks, sort_keys=True).encode()).hexdigest()[:16]


_EMPTY = _hash([])
