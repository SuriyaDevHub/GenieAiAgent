"""Email outbox: queue now, resolve recipients and send later (worker).

DEV: team mailbox only (user mails are previews). UAT: team mailbox + UAT test users. PROD/pilot: team + users."""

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


def _user_rule(uid: str = "", email: str = "") -> str:
    """'' = send; otherwise why this real person only gets a preview (DEV / UAT non-tester / shadow / switched off)."""
    from genie_ai import pilot

    s = get_settings()
    if s.env == "dev":
        return "DEV – user e-mails are never sent"
    if not pilot.get("user_emails"):
        return "user e-mails are switched off (Pilot control)"
    if s.env == "uat":
        testers = set(s.test_users)
        return "" if (uid and uid.lower() in testers) or (email and email.lower() in testers) else "not a UAT test user"
    if pilot.is_shadow():
        return "shadow mode – users are not e-mailed yet"
    return ""


def resolve(targets: list[str]) -> tuple[list[str], list[str], list[str]]:
    """targets → (addresses to send to, previews: who would have got it and why not, problems).

    The Genie team mailbox always gets its mail. Real people (bot users, system owners) are e-mailed by the rules
    in _user_rule; otherwise the e-mail is kept as a preview. Nothing is ever re-addressed to someone else."""
    s = get_settings()
    from genie_ai.triage.knowledge import get_knowledge

    team = split_addresses(s.prod_support_email)
    out: list[str] = []
    previews: list[str] = []
    problems: list[str] = []
    for t in targets:
        if t == "prod_support":
            (out.extend(team) if team else problems.append("prod_support_email not set"))
        elif t.startswith("user:"):
            uid = t[5:]
            why = _user_rule(uid)  # in UAT a tester may be listed by e-mail: look the address up first
            if why and why != "not a UAT test user":
                previews.append(f"user {uid}: {why}")
                continue
            try:
                found = directory.lookup(uid)
            except IntegrationError as e:
                problems.append(f"directory: {e}")
                continue
            if not found:
                problems.append(f"no email for user {uid}")
            elif why := _user_rule(uid, found[0]):
                previews.append(f"user {uid}: {why}")
            else:
                out.append(found[0])
        elif t.startswith("owner:"):
            dep = get_knowledge(s).dependencies.get(t[6:])
            addr = dep.owner_email if dep else ""
            if not addr:
                problems.append(f"no owner email for {t[6:]}")
            elif addr.lower() in {a.lower() for a in team_addresses()}:
                out.append(addr)
            elif why := _user_rule(email=addr):
                previews.append(f"owner of {t[6:]}: {why}")
            else:
                out.append(addr)
        elif "@" in t:
            if t.lower() in {a.lower() for a in team_addresses()} or not (why := _user_rule(email=t)):
                out.append(t)
            else:
                previews.append(f"{t}: {why}")
    return list(dict.fromkeys(a.strip() for a in out if a.strip()))[:MAX_RECIPIENTS], previews, problems


def split_addresses(value: str) -> list[str]:
    return [a.strip() for a in value.replace(";", ",").split(",") if a.strip()]


def team_addresses() -> list[str]:
    """The configured Genie team mailbox(es): "Email to recipient" + "Email cc recipient"."""
    s = get_settings()
    return split_addresses(s.prod_support_email) + [a.strip() for a in s.prod_support_cc if a.strip()]


def send_one(n: Notification) -> None:
    """Resolve and send one notification (mutates n; caller commits). A test e-mail goes to the typed address."""
    s = get_settings()
    n.attempts += 1
    if n.kind == "test":
        addresses, previews, problems = [t for t in n.targets if "@" in t], [], []
    else:
        addresses, previews, problems = resolve(n.targets)
    n.redirected = 0
    n.recipients = addresses
    notes = ([f"Preview only – {'; '.join(previews)}"] if previews else []) + problems
    n.error = "; ".join(notes)[:1000]
    if not addresses:
        n.status = "preview" if previews and not problems else "skipped"
        return
    subject = n.subject if s.env == "prod" else f"[{s.env.upper()}] {n.subject}"
    # Genie team / L2 mails also copy the "Email cc recipient" list
    cc = [a for a in dict.fromkeys(x.strip() for x in s.prod_support_cc if x.strip()) if a not in addresses] \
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
                      recipients=len(n.recipients))
    return counts
