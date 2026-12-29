"""Console login (GENIE_AUTH_MODE=login): roles, sessions, failed-login lockout and the permission table.

The identity check itself is in connectors/sso.py; everything here is core, so the rules apply whichever
connector is in place. Roles: viewer < admin < manager.
  viewer  – dashboard, incidents, outages (read only)
  admin   – L2 production support and the Genie bot team: review, tickets, outages, Log Lab, integrations, audit
  manager – also the knowledge base and embeddings (training / tuning), rules and pilot control
"""

from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from genie_ai.config import get_settings
from genie_ai.db import UserSession, audit, session_scope, utcnow

ROLES = ("viewer", "admin", "manager")
RANK = {r: i for i, r in enumerate(ROLES)}
COOKIE = "genie_session"

# ── permissions: first matching rule wins; anything not listed needs "manager" (new endpoints are closed) ─────
# (methods, path regex relative to /api/v1, minimum role)
POLICY: list[tuple[set[str], re.Pattern[str], str]] = [
    ({"GET"}, re.compile(r"^/(meta|jobs/\d+)$"), "viewer"),
    ({"GET"}, re.compile(r"^/(dashboard|console/summary)$"), "viewer"),
    ({"GET"}, re.compile(r"^/incidents(/\d+)?$"), "viewer"),
    ({"GET"}, re.compile(r"^/incidents/lookup$"), "viewer"),
    ({"GET"}, re.compile(r"^/incidents/\d+/log$"), "admin"),  # original log with personal data: L2 and managers
    ({"GET"}, re.compile(r"^/(dependencies|usage/summary|bots)$"), "viewer"),
    ({"GET"}, re.compile(r"^/(correlation|known-issues/\d+/related)$"), "viewer"),  # counts only, no user IDs
    ({"GET"}, re.compile(r"^/pulse/time-zones$"), "viewer"),
    ({"POST"}, re.compile(r"^/correlation/links$"), "admin"),
    ({"GET"}, re.compile(r"^/long-runs(/\d+|/limits)?$"), "admin"),  # user IDs: L2 only
    ({"PUT"}, re.compile(r"^/long-runs/limits$"), "manager"),
    ({"GET"}, re.compile(r"^/bots/profiles$"), "admin"),
    ({"PUT", "POST"}, re.compile(r"^/bots/profiles/(test|[^/]+)$"), "admin"),  # how GenieGuard reads a bot
    ({"GET"}, re.compile(r"^/monitor/(bots|trends)$"), "viewer"),  # counts; user lanes / filter for L2 only  # counts per bot and task; user IDs for L2 only
    ({"GET"}, re.compile(r"^/monitor/(live|users|runs|runs/[\w-]+)$"), "admin"),
    ({"GET"}, re.compile(r"^/known-issues(/\d+)?$"), "viewer"),
    ({"GET"}, re.compile(r"^/work$"), "admin"),
    ({"POST"}, re.compile(r"^/work/(claim|release)$"), "admin"),
    ({"GET"}, re.compile(r"^/(pulse/(health|overview|command-centre)|incidents/\d+/journey)$"), "viewer"),
    ({"GET"}, re.compile(r"^/pulse/(sla|reruns|metrics)$"), "admin"),
    ({"POST"}, re.compile(r"^/pulse/health/check$"), "admin"),
    # manager (default): /pulse/ai-calls (masked prompts – every view audited), /pulse/platform, PUT /pulse/sla/targets
    # L2 / bot team
    ({"POST"}, re.compile(r"^/kb/search$"), "admin"),
    ({"GET"}, re.compile(r"^/kb/review$"), "admin"),  # L2 reviews fixes too (Tier B is visible to L2 only)
    ({"POST"}, re.compile(r"^/kb/documents/\d+/review$"), "admin"),
    ({"GET"}, re.compile(r"^/kb/(overview|articles|articles/\d+|pairs|pairs/metrics)$"), "admin"),
    ({"PUT"}, re.compile(r"^/kb/articles/\d+$"), "admin"),
    ({"POST"}, re.compile(r"^/kb/articles/(\d+/(publish|status|grouping-ok|restore|merge|split)|move)$"), "admin"),
    ({"POST"}, re.compile(r"^/kb/(pairs/label|ask|ask/explain|ask/explain/estimate)$"), "admin"),
    ({"POST"}, re.compile(r"^/kb/documents/\d+/extract(/estimate)?$"), "admin"),  # one ticket, on click
    ({"POST"}, re.compile(r"^/kb/articles/\d+/(ai-fix(/estimate)?|ai-fix-proven|ai-cause/(use|dismiss))$"), "admin"),  # one article, on click
    # Review queue (L2): buckets, publish several / undo, AI drafts (cost shown first, cost limit), value filter
    ({"GET"}, re.compile(r"^/kb/(queue|filtered)$"), "admin"),
    ({"GET"}, re.compile(r"^/kb/(duplicates|articles/\d+/merges)$"), "admin"),
    ({"POST"}, re.compile(r"^/kb/(duplicates/(not-same|ai-same(/estimate)?)|merge(/preview)?|merges/\d+/undo)$"), "admin"),
    ({"POST"}, re.compile(r"^/kb/(articles/publish-many|publish-batches/[\w-]+/undo|drafts(/estimate)?|documents/\d+/keep)$"),
     "admin"),
    ({"POST"}, re.compile(r"^/incidents/\d+/l2-suggestion$"), "admin"),
    ({"GET"}, re.compile(r"^/incidents/\d+/l2-suggestion/estimate$"), "admin"),
    ({"GET", "POST"}, re.compile(r"^/lab/"), "admin"),
    ({"GET"}, re.compile(r"^/incidents/\d+/ticket-preview$"), "admin"),
    ({"POST"}, re.compile(r"^/incidents/(replay|\d+/(verify|review|close|decide))$"), "admin"),
    ({"GET"}, re.compile(r"^/review/queue$"), "admin"),
    ({"POST"}, re.compile(r"^/known-issues/(rebuild|\d+/(confirm|update|status|merge|after-fix|testing-reminder|l1-check|reruns-ok|rerun-workaround|grouping-ok))$"),
     "admin"),
    ({"GET"}, re.compile(r"^/known-issues/(testing|grouping)-settings$"), "admin"),
    ({"GET"}, re.compile(r"^/code-findings(/\d+)?$"), "admin"),
    ({"GET", "POST"}, re.compile(r"^/plain-language/(check|config|review|rewrite(/estimate)?)$"), "admin"),
    ({"POST"}, re.compile(r"^/code-findings/\d+(/jira|/ai-suggestion)?$"), "admin"),
    ({"POST"}, re.compile(r"^/code-findings/\d+/code-fix(/check|/accept)?$"), "admin"),
    ({"GET"}, re.compile(r"^/code-findings/\d+/(code-fix/patch|jira-preview)$"), "admin"),
    ({"GET"}, re.compile(r"^/code-fix/settings$"), "admin"),
    ({"POST"}, re.compile(r"^/code-fix/settings$"), "manager"),
    ({"GET"}, re.compile(r"^/data-warnings/keywords$"), "admin"),
    ({"POST"}, re.compile(r"^/data-warnings/keywords$"), "admin"),
    ({"POST"}, re.compile(r"^/incidents/\d+/rerun-log$"), "admin"),
    ({"POST"}, re.compile(r"^/incidents/\d+/known-issue$"), "admin"),
    ({"POST"}, re.compile(r"^/ticket-requests/\d+(/jira)?$"), "admin"),
    ({"POST"}, re.compile(r"^/incidents/\d+/raise-ticket$"), "admin"),
    ({"POST"}, re.compile(r"^/intake/(poll|simulate-submission/\d+)$"), "admin"),
    ({"GET"}, re.compile(r"^/intake/status$"), "admin"),
    ({"GET", "POST"}, re.compile(r"^/intake/fetch/(config|scan|process|job)$"), "admin"),
    ({"PUT"}, re.compile(r"^/intake/fetch/wrapper-prefix$"), "manager"),
    # marking a system down / recovered: L2 or the system's outage contacts – checked in the handler
    ({"POST"}, re.compile(r"^/(dependencies/[^/]+/declare|dependency-incidents/\d+/recover)$"), "viewer"),
    ({"POST"}, re.compile(r"^/(systems/[^/]+/declare|outages/\d+/recover)$"), "viewer"),
    ({"GET"}, re.compile(r"^/systems(/[^/]+/versions)?$"), "viewer"),
    ({"PUT", "POST"}, re.compile(r"^/systems/[^/]+(/active|/restore/\d+)?$"), "admin"),
    ({"GET"}, re.compile(r"^/(rules|rules-export|rules/[^/]+/versions|rules/draft-from-incident/\d+)$"), "admin"),
    ({"PUT", "POST"}, re.compile(r"^/rules/(reorder|test|[^/]+(/active|/restore/\d+)?)$"), "admin"),
    ({"PUT"}, re.compile(r"^/known-issues/\d+/conditions$"), "admin"),
    ({"GET"}, re.compile(r"^/triage/rules$"), "admin"),
    ({"GET"}, re.compile(r"^/known-errors/(unexplained|unused)$"), "admin"),
    ({"POST"}, re.compile(r"^/known-errors/ai-draft(/estimate)?$"), "admin"),
    ({"GET"}, re.compile(r"^/(ai-suggestions|glossary)$"), "admin"),
    ({"POST"}, re.compile(r"^/ai-suggestions/\d+/(approve|reject)$"), "admin"),
    ({"POST"}, re.compile(r"^/glossary(/test)?$"), "admin"),
    ({"PUT", "DELETE"}, re.compile(r"^/glossary/\d+$"), "admin"),
    ({"GET", "POST"}, re.compile(r"^/(integrations/|notifications)"), "admin"),
    ({"GET"}, re.compile(r"^/jira/tickets$"), "admin"),
    ({"GET"}, re.compile(r"^/access-requests$"), "admin"),
    ({"GET"}, re.compile(r"^/audit$"), "admin"),
    # manager: everything else – /rules-import (UAT → PROD), /kb/* (imports, Jira, AI extraction, documents, embeddings, index), /pilot/*, /reports/*, /triage/reload
]


def required_role(method: str, path: str) -> str:
    for methods, pattern, role in POLICY:
        if method in methods and pattern.search(path):
            return role
    return "manager"


def allowed(role: str, method: str, path: str) -> bool:
    return RANK.get(role, -1) >= RANK[required_role(method, path)]


def role_for(authorities: list[str]) -> str | None:
    """Highest role whose AD groups intersect the user's authorities (exact, case-insensitive match)."""
    have = {a.strip().lower() for a in authorities}
    groups = get_settings().role_groups
    for role in reversed(ROLES):
        if have & {g.strip().lower() for g in groups.get(role, []) if g.strip()}:
            return role
    return None


# ── failed-login lockout (one service process, so memory is enough; resets on restart) ──────────────────────
_fail_lock = threading.Lock()
_failures: dict[str, list[float]] = {}


def locked(username: str) -> bool:
    s = get_settings()
    window = s.login_lock_minutes * 60
    with _fail_lock:
        recent = [t for t in _failures.get(username.lower(), []) if time.time() - t < window]
        _failures[username.lower()] = recent
        return len(recent) >= s.login_max_failures


def record_failure(username: str) -> None:
    with _fail_lock:
        _failures.setdefault(username.lower(), []).append(time.time())


def clear_failures(username: str) -> None:
    with _fail_lock:
        _failures.pop(username.lower(), None)


# ── sessions ──────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class SessionUser:
    user_id: str
    display_name: str
    role: str
    expires_at: datetime


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def create_session(user_id: str, display_name: str, role: str) -> tuple[str, SessionUser]:
    token = secrets.token_urlsafe(32)
    expires = utcnow() + timedelta(hours=get_settings().session_hours)
    with session_scope() as s:
        s.add(UserSession(token_hash=_hash(token), user_id=user_id, display_name=display_name, role=role,
                          expires_at=expires))
        audit(s, user_id, "auth.login", "user", user_id, role=role)
    return token, SessionUser(user_id, display_name, role, expires)


def resolve_session(token: str | None) -> SessionUser | None:
    if not token or len(token) > 200:
        return None
    st = get_settings()
    now = utcnow()
    with session_scope() as s:
        row = s.scalar(select(UserSession).where(UserSession.token_hash == _hash(token)))
        if row is None or row.revoked:
            return None
        if now >= _aware(row.expires_at) or now - _aware(row.last_seen) > timedelta(minutes=st.session_idle_minutes):
            row.revoked = True
            return None
        if now - _aware(row.last_seen) > timedelta(seconds=60):  # avoid a write on every request
            row.last_seen = now
        return SessionUser(row.user_id, row.display_name, row.role, _aware(row.expires_at))


def end_session(token: str | None) -> str | None:
    if not token:
        return None
    with session_scope() as s:
        row = s.scalar(select(UserSession).where(UserSession.token_hash == _hash(token)))
        if row is None or row.revoked:
            return None
        row.revoked = True
        audit(s, row.user_id, "auth.logout", "user", row.user_id)
        return row.user_id


def end_user_sessions(user_id: str) -> None:
    with session_scope() as s:
        s.execute(update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked.is_(False))
                  .values(revoked=True))
