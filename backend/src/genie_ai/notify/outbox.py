"""Email outbox: queue now, resolve recipients and send later (worker), with the non-PROD allow-list."""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from genie_ai.config import get_settings
from genie_ai.contracts import IntegrationError
from genie_ai.db import Notification, audit, session_scope, utcnow
from genie_ai.notify import directory

log = logging.getLogger(__name__)
MAX_RECIPIENTS = 50


def enqueue(kind: str, dedupe_key: str, targets: list[str], subject: str, body_html: str,
            incident_id: int | None = None, ref: str = "") -> int | None:
    """Queue one email. Same dedupe_key twice = sent once (e.g. one alert per outage). Returns id or None."""
    if get_settings().notify_provider == "none" or not targets:
        return None
    try:
        with session_scope() as s:
            if s.scalar(select(Notification.id).where(Notification.dedupe_key == dedupe_key)):
                return None
            n = Notification(kind=kind, dedupe_key=dedupe_key[:200], targets=list(dict.fromkeys(targets)),
                             subject=subject[:255], body_html=body_html, incident_id=incident_id, ref=ref[:100])
            s.add(n)
            s.flush()
            return n.id
    except IntegrityError:  # raced with another enqueue of the same key
        return None


def _allowed(addr: str, allowlist: list[str]) -> bool:
    a = addr.lower()
    return any(a == x.lower() or (x.startswith("@") and a.endswith(x.lower())) for x in allowlist)


def resolve(targets: list[str]) -> tuple[list[str], list[str]]:
    """targets → (addresses, problems)."""
    s = get_settings()
    from genie_ai import pilot
    from genie_ai.triage.knowledge import get_knowledge

    dev = s.env == "dev"
    users_off = dev or pilot.is_shadow() or not pilot.get("user_emails")
    out: list[str] = []
    problems: list[str] = []
    for t in targets:
        if t.startswith("user:") and dev:
            # DEV never emails users: the team mailbox gets the user's email instead, so it can be checked
            team = split_addresses(s.prod_support_email)
            (out.extend(team) if team else problems.append("prod_support_email not set"))
            problems.append(f"DEV: sent to the team mailbox instead of user {t[5:]}")
            continue
        if t.startswith("user:") and users_off:
            problems.append("user emails are off (shadow mode or switched off)")
            continue
        if t.startswith("user:"):
            uid = t[5:]
            try:
                found = directory.lookup(uid)
            except IntegrationError as e:
                problems.append(f"directory: {e}")
                continue
            if found:
                out.append(found[0])
            else:
                problems.append(f"no email for user {uid}")
        elif t == "prod_support":
            team = split_addresses(s.prod_support_email)
            (out.extend(team) if team else problems.append("prod_support_email not set"))
        elif t.startswith("owner:"):
            dep = get_knowledge(s).dependencies.get(t[6:])
            (out.append(dep.owner_email) if dep and dep.owner_email else problems.append(f"no owner email for {t[6:]}"))
        elif "@" in t:
            out.append(t)
    return list(dict.fromkeys(a.strip() for a in out if a.strip()))[:MAX_RECIPIENTS], problems


def split_addresses(value: str) -> list[str]:
    return [a.strip() for a in value.replace(";", ",").split(",") if a.strip()]


def team_addresses() -> list[str]:
    """The configured Genie team mailbox(es): "Email to recipient" + "Email cc recipient"."""
    s = get_settings()
    return split_addresses(s.prod_support_email) + [a.strip() for a in s.prod_support_cc if a.strip()]


def apply_allowlist(addresses: list[str]) -> tuple[list[str], int]:
    """Outside PROD: keep allow-listed addresses, redirect or drop the rest. Returns (addresses, n_changed).

    In DEV the configured team addresses (GENIE_PROD_SUPPORT_EMAIL / _CC) always count as allowed,
    because DEV never emails users (see resolve) and the team mailbox is the developer's own."""
    s = get_settings()
    if s.env == "prod":
        return addresses, 0
    allow = list(s.notify_allowlist)
    if s.env == "dev":
        allow += team_addresses()
    kept = [a for a in addresses if _allowed(a, allow)]
    changed = len(addresses) - len(kept)
    if changed and s.notify_redirect_to:
        kept.append(s.notify_redirect_to)
    return list(dict.fromkeys(kept)), changed


def send_one(n: Notification) -> None:
    """Resolve, filter and send one notification (mutates n; caller commits)."""
    s = get_settings()
    n.attempts += 1
    addresses, problems = resolve(n.targets)
    addresses, n.redirected = apply_allowlist(addresses)
    n.recipients = addresses
    n.error = "; ".join(problems)[:1000]
    if not addresses:
        n.status = "suppressed" if n.redirected else "skipped"
        return
    subject = n.subject if s.env == "prod" else f"[{s.env.upper()}] {n.subject}"
    # Genie team / L2 mails also copy the "Email cc recipient" list (same allow-list outside PROD).
    cc = [a for a in apply_allowlist(list(s.prod_support_cc))[0] if a not in addresses] \
        if "prod_support" in n.targets else []
    n.recipients = addresses + [f"cc:{a}" for a in cc]
    if s.notify_provider == "log":
        n.status, n.sent_at = "logged", utcnow()
        return
    try:
        if s.notify_provider == "ews":
            from genie_ai.connectors.ews_mail import send_mail as ews_send

            ews_send(addresses, subject, n.body_html, cc=cc)
        else:
            from genie_ai.connectors.graph import send_mail

            send_mail(addresses + cc, subject, n.body_html)  # Graph connector has no cc: they go in To
        n.status, n.sent_at = "sent", utcnow()
    except IntegrationError as e:
        n.error = str(e)[:1000]
        n.status = "failed" if n.attempts >= s.notify_max_attempts else "queued"


def dispatch(limit: int = 50) -> dict:
    s = get_settings()
    counts: dict[str, int] = {}
    if s.notify_provider == "none":
        return counts
    with session_scope() as db:
        ids = list(db.scalars(select(Notification.id).where(Notification.status == "queued")
                              .order_by(Notification.id).limit(limit)))
    for nid in ids:
        with session_scope() as db:
            n = db.get(Notification, nid)
            if n is None or n.status != "queued":
                continue
            try:
                send_one(n)
            except Exception as e:  # noqa: BLE001 – one bad message must not block the queue
                n.error, n.status = f"{type(e).__name__}", ("failed" if n.attempts >= s.notify_max_attempts else "queued")
                log.warning("notification %s failed: %s", nid, type(e).__name__)
            counts[n.status] = counts.get(n.status, 0) + 1
            if n.status in ("sent", "logged", "failed"):
                audit(db, "system", f"notification.{n.status}", "notification", n.id, kind=n.kind,
                      recipients=len(n.recipients), redirected=n.redirected)
    return counts
