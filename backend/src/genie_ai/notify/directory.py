"""Employee number (Windows / AD login) → email address, cached in SQL."""

from __future__ import annotations

import re
from datetime import timedelta

import yaml

from genie_ai.config import get_settings
from genie_ai.contracts import IntegrationError
from genie_ai.db import DirectoryEntry, session_scope, utcnow

USER_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")  # also blocks OData injection in the Graph filter
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _static(user_id: str) -> tuple[str, str] | None:
    path = get_settings().directory_static_file
    if not path or not path.is_file():
        raise IntegrationError("directory_static_file is not set or missing")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    e = data.get(user_id)
    if isinstance(e, str):
        return e, ""
    if isinstance(e, dict) and e.get("email"):
        return e["email"], e.get("name", "")
    return None


def lookup(user_id: str, *, refresh: bool = False) -> tuple[str, str] | None:
    """(email, display name) or None. Raises IntegrationError when the directory itself fails."""
    s = get_settings()
    user_id = (user_id or "").strip()
    if not USER_ID_RE.match(user_id):
        return None
    with session_scope() as db:  # the address from the user's own sign-in token wins and does not expire
        e = db.get(DirectoryEntry, user_id)
        if e is not None and e.source == "sso" and e.found and e.email:
            return e.email, e.display_name
    if s.directory_provider == "none":
        return None
    if not refresh:
        with session_scope() as db:
            e = db.get(DirectoryEntry, user_id)
            fetched = e.fetched_at.replace(tzinfo=utcnow().tzinfo) if e and e.fetched_at.tzinfo is None else (
                e.fetched_at if e else None)
            if e and fetched and utcnow() - fetched < timedelta(hours=s.directory_cache_hours):
                return (e.email, e.display_name) if e.found else None
    if s.directory_provider == "static":
        found = _static(user_id)
    elif s.directory_provider == "ews":
        from genie_ai.connectors.ews_mail import find_user as ews_find

        found = ews_find(user_id)
    else:
        from genie_ai.connectors.graph import find_user

        found = find_user(s.directory_graph_filter.format(user_id=user_id))
    if found and not EMAIL_RE.match(found[0] or ""):
        found = None
    with session_scope() as db:
        e = db.get(DirectoryEntry, user_id) or DirectoryEntry(user_id=user_id)
        e.email, e.display_name = (found or ("", ""))
        e.found, e.source, e.fetched_at = bool(found), s.directory_provider, utcnow()
        db.merge(e)
    return found
