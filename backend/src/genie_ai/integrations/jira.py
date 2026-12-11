"""Genie L2 tickets in Jira (gojira, REST v2): create, link duplicates, and sync status back for user updates."""

from __future__ import annotations

import logging
import re
from datetime import timedelta

import httpx
from sqlalchemy import select

from genie_ai.config import get_settings
from genie_ai.db import Incident, JiraTicket, Run, TicketRequest, audit, session_scope, utcnow
from genie_ai.http import IntegrationError, make_client, safe_error
from genie_ai.masking.masker import get_masker

log = logging.getLogger(__name__)
KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
TOKEN_RE = re.compile(r"<([A-Z][A-Z_]*)_\d+>")
CATEGORY_LABEL = {"EXTERNAL_DEPENDENCY": "System / API down", "ENVIRONMENT": "User's PC", "ACCESS": "Access",
                  "DATA": "Input data", "BOT_DEFECT": "Bot defect", "UNKNOWN": "Unknown"}


# ── REST client ──────────────────────────────────────────────────────────────────────
class JiraClient:
    def __init__(self) -> None:
        s = self.s = get_settings()
        if not (s.jira_base_url and s.jira_project_key):
            raise IntegrationError("Jira is not configured (GENIE_JIRA_BASE_URL, GENIE_JIRA_PROJECT_KEY)")
        self.base = s.jira_base_url.rstrip("/") + "/rest/api/2"
        if s.jira_auth == "pat":
            if not s.jira_pat:
                raise IntegrationError("GENIE_JIRA_PAT is not set")
            self.auth_headers = {"Authorization": f"Bearer {s.jira_pat.get_secret_value()}"}
            self.auth = None
        else:
            if not (s.jira_username and s.jira_password):
                raise IntegrationError("Jira username / password are not set")
            self.auth_headers = {}
            self.auth = httpx.BasicAuth(s.jira_username, s.jira_password.get_secret_value())

    def _req(self, method: str, path: str, ok: tuple[int, ...] = (200,), **kw) -> httpx.Response:
        headers = {"Accept": "application/json", **self.auth_headers, **kw.pop("headers", {})}
        try:
            with make_client(self.s.jira_timeout_s) as c:
                r = c.request(method, self.base + path, headers=headers, auth=self.auth, **kw)
        except httpx.HTTPError as e:
            raise IntegrationError(f"Jira unreachable ({type(e).__name__})") from None
        if r.status_code not in ok:
            raise safe_error("Jira", r)
        return r

    def myself(self) -> dict:
        return self._req("GET", "/myself").json()

    def project(self) -> dict:
        return self._req("GET", f"/project/{self.s.jira_project_key}").json()

    def search(self, jql: str, fields: str = "status,resolution,assignee", limit: int = 50) -> list[dict]:
        return self._req("GET", "/search", params={"jql": jql, "fields": fields, "maxResults": limit}).json().get(
            "issues", [])

    def create(self, fields: dict) -> str:
        return self._req("POST", "/issue", ok=(200, 201), json={"fields": fields}).json()["key"]

    def comment(self, key: str, body: str) -> None:
        self._req("POST", f"/issue/{key}/comment", ok=(200, 201), json={"body": body})

    def add_watcher(self, key: str, username: str) -> None:
        self._req("POST", f"/issue/{key}/watchers", ok=(200, 204), json=username)

    def attach(self, key: str, filename: str, data: bytes) -> None:
        self._req("POST", f"/issue/{key}/attachments", headers={"X-Atlassian-Token": "no-check"},
                  files={"file": (filename, data, "text/plain")})


# ── ticket content (Jira wiki markup) ───────────────────────────────────────────────
def _inline(text: str, limit: int = 500) -> str:
    text = " ".join(str(text or "").split())[:limit]
    return re.sub(r"([{}\[\]|*_^+?~-])", r"\\\1", text)


def _block(text: str) -> str:
    return "{noformat}\n" + str(text or "").replace("{noformat}", "{ noformat}") + "\n{noformat}"


def _label(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", text).strip("-")[:100]


def raw_log_key(run: Run | None) -> str:
    """S3 key of the unmasked log: GenieGuard runs store the meta.json key, log-folder runs the log itself."""
    if not run or not run.source_key or run.origin == "replay":  # replays keep only the uploaded file name
        return ""
    return run.source_key[:-len("meta.json")] + "log.txt" if run.source_key.endswith("/meta.json") else run.source_key


def _unmasker(mapping: dict[str, str] | None):
    """Replace only allowed placeholder types (D-16) with their real values; everything else stays masked."""
    allowed = set(get_settings().jira_unmask_types)
    keep = {tok: v for tok, v in (mapping or {}).items() if (m := TOKEN_RE.fullmatch(tok)) and m.group(1) in allowed}
    return lambda text: TOKEN_RE.sub(lambda m: keep.get(m.group(0), m.group(0)), str(text or ""))


def log_unmasker(run: Run | None):
    """Rebuild the placeholder map by masking the same raw log again (deterministic). Held in memory only."""
    key = raw_log_key(run)
    if not key or not get_settings().jira_unmask_types:
        return None
    try:
        from genie_ai.storage import get_store

        s = get_settings()
        raw = get_store(s).get(key, s.intake_max_log_bytes).decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001 – ticket is still raised, with identifiers masked
        log.info("raw log for %s unavailable: %s", key, type(e).__name__)
        return None
    return _unmasker(get_masker().mask(raw, keep_mapping=True).mapping)


def jira_comments(raw: str) -> str:
    """The user's own text, by the D-16 rule: business ids real, other personal data masked."""
    if not raw:
        return ""
    cm = get_masker().mask(raw[:2000], keep_mapping=True)
    return _unmasker(cm.mapping)(cm.text)


def build_fields(inc: Incident, run: Run | None, tr: TicketRequest, preview: bool = False) -> dict:
    """The Jira ticket for L2. preview=True keeps every identifier masked (console preview, nothing leaves)."""
    s = get_settings()
    d = inc.decision or {}
    unmask = None if preview else log_unmasker(run)
    real = unmask or (lambda x: str(x or ""))
    comments = tr.comments_masked if preview else jira_comments(tr.comments_raw)
    title = d.get("title") or inc.exception_type or "Bot failure"
    bot = inc.bot or "unknown bot"
    lines = [
        "h3. What happened",
        f"*Bot:* {_inline(bot)} {_inline(run.bot_version) if run and run.bot_version else ''} | "
        f"*Mode:* {_inline(run.mode if run else '')} | *Run:* {_inline(inc.run_id)}",
        f"*Reported by (employee no.):* {_inline(tr.user_id or (run.user_id if run else ''))} | *Requested by:* "
        f"{'unattended run (automatic)' if tr.source == 'auto' else 'the user, after reviewing the template'}",
        f"*AI service diagnosis:* {CATEGORY_LABEL.get(inc.category, inc.category)} "
        f"(source: {_inline(inc.source)}{', rule ' + _inline(inc.rule_id) if inc.rule_id else ''})",
        f"*Error:* {_inline(inc.exception_type)} – {_inline(real(inc.error_message), 800)}",
        f"*Last step:* {_inline(run.last_step if run else '')} | "
        f"*Write step reached:* {'yes' if run and run.write_step_reached else 'no'}",
    ]
    if d.get("user_steps"):
        lines += ["h3. Advice already given to the user"] + [f"# {_inline(x)}" for x in d["user_steps"]]
    if inc.outcome and inc.outcome.get("result"):
        lines += ["h3. Fix check", f"Rerun after the advice: *{_inline(inc.outcome['result'])}*"]
    if comments:
        lines += ["h3. User comments", _block(comments)]
    excerpt = (inc.evidence or {}).get("log_excerpt") or []
    if excerpt:
        lines += ["h3. Log excerpt" + (" (failed item identifiers shown; other personal data masked)" if unmask
                                       else " (personal data masked)" if preview
                                       else " (personal data masked – raw log not available)"),
                  _block("\n".join(f"{x.get('line')}  {x.get('level', '')}  {real(x.get('text', ''))}" for x in excerpt[-40:]))]
    lines += ["h3. Links"]
    if s.console_base_url:
        lines.append(f"Genie AI console: {s.console_base_url.rstrip('/')}/incidents/{inc.id}")
    if raw_log_key(run):
        lines.append(f"Full log (unmasked, S3): {_inline(raw_log_key(run))}")
    labels = [*s.jira_labels, f"genie-run-{_label(inc.run_id)}", f"genie-bot-{_label(bot)}"]
    if inc.signature:
        labels.append(f"genie-sig-{inc.signature[:12]}")
    fields: dict = {
        "project": {"key": s.jira_project_key},
        "issuetype": {"name": s.jira_issue_type},
        "summary": " ".join(f"[Genie] {bot}: {title}".split())[:250],
        "description": "\n".join(lines),
        "labels": [x for x in labels if x],
    }
    if s.jira_components:
        fields["components"] = [{"name": c} for c in s.jira_components]
    if tr.urgency == "urgent" and s.jira_priority_urgent:
        fields["priority"] = {"name": s.jira_priority_urgent}
    return fields


# ── create / link ─────────────────────────────────────────────────────────────────────
def _open_duplicate(bot: str, signature: str) -> str | None:
    s = get_settings()
    if not (s.jira_link_duplicates and signature):
        return None
    since = utcnow() - timedelta(days=s.jira_duplicate_days)
    with session_scope() as db:
        jt = db.scalar(select(JiraTicket).where(JiraTicket.bot == bot, JiraTicket.signature == signature,
                                                JiraTicket.status_category != "done", JiraTicket.created_at >= since)
                       .order_by(JiraTicket.created_at.desc()))
        return jt.key if jt else None


def process_request(tr_id: int, actor: str = "system") -> dict:
    """Create (or link) the Jira ticket for one ticket request. Safe to call again after a failure."""
    from genie_ai.notify import events

    s = get_settings()
    if not s.jira_enabled:
        raise IntegrationError("Jira integration is switched off (GENIE_JIRA_ENABLED)")
    with session_scope() as db:
        tr = db.get(TicketRequest, tr_id)
        if tr is None:
            raise IntegrationError("ticket request not found")
        if tr.status not in ("pending", "failed"):
            return {"status": tr.status, "jira_key": tr.jira_key}
        inc = db.get(Incident, tr.incident_id)
        run = db.get(Run, tr.run_id)
        for o in (tr, inc, run):
            if o is not None:
                db.expunge(o)
    assert inc is not None
    try:
        client = JiraClient()
        dup = _open_duplicate(inc.bot, inc.signature)
        if dup:
            client.comment(dup, f"Another occurrence reported by the Genie AI Support Service: run "
                                f"{_inline(inc.run_id)}, user {_inline(tr.user_id)}, "
                                f"{'unattended' if tr.source == 'auto' else 'attended'}"
                                + (f"\nUser comments:\n{_block(jira_comments(tr.comments_raw))}" if tr.comments_raw else ""))
            key, status = dup, "linked"
        else:
            key = ""
            if tr.jira_attempts:  # a previous attempt may have created it before failing – never create twice
                found = client.search(f'project = "{s.jira_project_key}" AND labels = "genie-run-{_label(inc.run_id)}"',
                                      fields="status", limit=1)
                key = found[0]["key"] if found else ""
            key = key or client.create(build_fields(inc, run, tr))
            status = "raised"
            if s.jira_attach_raw_log and raw_log_key(run):
                try:
                    from genie_ai.storage import get_store

                    client.attach(key, f"{inc.run_id}.log", get_store(s).get(raw_log_key(run), s.intake_max_log_bytes))
                except Exception as e:  # noqa: BLE001 – ticket exists; the attachment is a bonus
                    log.warning("attachment for %s failed: %s", key, type(e).__name__)
        if s.jira_add_watcher and tr.user_id:
            try:
                client.add_watcher(key, tr.user_id)
            except IntegrationError as e:
                log.info("watcher not added to %s: %s", key, e)
    except IntegrationError as e:
        with session_scope() as db:
            t = db.get(TicketRequest, tr_id)
            t.jira_attempts += 1
            t.jira_error = str(e)[:1000]
            if t.jira_attempts >= s.jira_max_attempts:
                t.status = "failed"
            audit(db, actor, "jira.failed", "ticket_request", tr_id, error=t.jira_error, attempts=t.jira_attempts)
        raise
    with session_scope() as db:
        t = db.get(TicketRequest, tr_id)
        t.status, t.jira_key, t.jira_error, t.handled_by = status, key, "", actor
        t.jira_attempts += 1
        i = db.get(Incident, t.incident_id)
        if i.state != "CLOSED":
            i.state = "TICKET_RAISED"
        jt = db.get(JiraTicket, key)
        if jt is None:
            db.add(JiraTicket(key=key, bot=inc.bot, signature=inc.signature,
                              summary=(inc.decision or {}).get("title", "")[:255], status="Open"))
        else:
            jt.occurrences += 1
        audit(db, actor, f"jira.{status}", "ticket_request", tr_id, jira_key=key)
    events.ticket_raised(tr_id, linked=status == "linked")
    return {"status": status, "jira_key": key}


def register_manual(tr_id: int, key: str) -> None:
    """L2 raised the ticket by hand: track it like ours (status sync + duplicate linking)."""
    with session_scope() as db:
        tr = db.get(TicketRequest, tr_id)
        inc = db.get(Incident, tr.incident_id) if tr else None
        if inc is None:
            return
        jt = db.get(JiraTicket, key)
        if jt is None:
            db.add(JiraTicket(key=key, bot=inc.bot, signature=inc.signature, created_by_service=False,
                              summary=(inc.decision or {}).get("title", "")[:255]))
        else:
            jt.occurrences += 1


def process_pending(limit: int = 20) -> dict:
    s = get_settings()
    from genie_ai import pilot

    out = {"raised": 0, "linked": 0, "errors": 0}
    if not (s.jira_enabled and s.jira_create_mode == "auto") or pilot.is_shadow() or not pilot.get("jira_auto_create"):
        return out  # shadow: requests are kept for comparison; L2 can still create one by hand
    with session_scope() as db:
        ids = list(db.scalars(select(TicketRequest.id).where(
            TicketRequest.status == "pending", TicketRequest.jira_attempts < s.jira_max_attempts)
            .order_by(TicketRequest.id).limit(limit)))
    for tid in ids:
        try:
            st = process_request(tid)["status"]
            out[st] = out.get(st, 0) + 1
        except IntegrationError:
            out["errors"] += 1
    return out


# ── status sync ───────────────────────────────────────────────────────────────────────
def sync(actor: str = "system") -> dict:
    """Poll open tickets; tell users when L2 picks one up and when it is resolved."""
    from genie_ai.notify import events

    s = get_settings()
    if not s.jira_enabled:
        return {"checked": 0}
    with session_scope() as db:
        keys = [k for k in db.scalars(select(JiraTicket.key).where(JiraTicket.status_category != "done"))
                if KEY_RE.match(k)]
    client = JiraClient()
    checked = assigned = resolved = 0
    for i in range(0, len(keys), 50):
        chunk = keys[i:i + 50]
        for issue in client.search(f"key in ({','.join(chunk)})", limit=len(chunk)):
            f = issue.get("fields") or {}
            st = f.get("status") or {}
            cat = (st.get("statusCategory") or {}).get("key", "new")
            assignee = (f.get("assignee") or {}).get("displayName", "") if f.get("assignee") else ""
            resolution = (f.get("resolution") or {}).get("name", "") if f.get("resolution") else ""
            newly_assigned = newly_done = False
            with session_scope() as db:
                jt = db.get(JiraTicket, issue["key"])
                if jt is None:
                    continue
                newly_assigned = bool(assignee) and not jt.assignee
                newly_done = cat == "done" and jt.status_category != "done"
                jt.status, jt.status_category, jt.resolution, jt.assignee = st.get("name", ""), cat, resolution, assignee
                jt.synced_at = utcnow()
                if newly_done:
                    for inc in db.scalars(select(Incident).join(TicketRequest, TicketRequest.incident_id == Incident.id)
                                          .where(TicketRequest.jira_key == jt.key)):
                        if inc.state == "TICKET_RAISED":
                            inc.state = "TICKET_RESOLVED"
                    audit(db, actor, "jira.resolved", "jira_ticket", jt.key, resolution=resolution)
            checked += 1
            if newly_assigned and not newly_done:
                events.ticket_assigned(issue["key"])
                assigned += 1
            if newly_done:
                events.ticket_resolved(issue["key"], resolution)
                resolved += 1
    return {"checked": checked, "assigned": assigned, "resolved": resolved}
