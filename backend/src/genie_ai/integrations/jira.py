"""Genie L2 tickets in Jira (gojira, REST v2): create, link duplicates, and sync status back for user updates."""

from __future__ import annotations

import logging
import re
from datetime import timedelta

from sqlalchemy import or_, select

from genie_ai.config import get_settings
from genie_ai.connectors.jira import JiraClient
from genie_ai.contracts import IntegrationError
from genie_ai.db import Incident, JiraTicket, KnownIssue, Run, TicketRequest, audit, session_scope, utcnow
from genie_ai.intake.log_text import decode_log
from genie_ai.integrations import jira_format as jf
from genie_ai.masking.masker import get_masker

log = logging.getLogger(__name__)
KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
TOKEN_RE = re.compile(r"<([A-Z][A-Z_]*)_\d+>")
CATEGORY_LABEL = {"EXTERNAL_DEPENDENCY": "System / API down", "ENVIRONMENT": "User's PC", "ACCESS": "Access",
                  "DATA": "Input data", "BOT_DEFECT": "Bot defect", "UNKNOWN": "Unknown"}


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


def raw_log_store(run: Run | None):
    """Log-folder runs are in the log bucket; GenieGuard uploads are in the service's own bucket."""
    from genie_ai.connectors.storage import get_log_store, get_store

    s = get_settings()
    return get_log_store(s) if run is not None and run.origin in ("log_fallback", "wrapper_log") else get_store(s)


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
        s = get_settings()
        raw = decode_log(raw_log_store(run).get(key, s.intake_max_log_bytes))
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


# The standard layout (jira_format): L2 fills "L2 RCA" / "L2 Resolution"; the knowledge base learns from them.
RESOLUTION_PLACEHOLDER = jf.L2_PLACEHOLDER


def members_for(incident_ids: list[int] | None = None, ki_id: int | None = None,
                jira_key: str = "") -> list[jf.Member]:
    """The incidents on a ticket: a known issue's incidents, or the incidents whose ticket requests link to the key."""
    with session_scope() as db:
        conds = []
        if ki_id:
            conds.append(Incident.known_issue_id == ki_id)
        if incident_ids:
            conds.append(Incident.id.in_(incident_ids))
        if jira_key:
            conds.append(Incident.id.in_(select(TicketRequest.incident_id).where(TicketRequest.jira_key == jira_key)))
        if not conds:
            return []
        from genie_ai.intake.lifecycle import RECOVERED

        rows = db.execute(select(Incident.id, Incident.created_at, Run.user_id, Incident.task, Incident.bot,
                                 Incident.closed_reason, Run.mode)
                          .join(Run, Run.run_id == Incident.run_id).where(or_(*conds))).all()
        asked = set(db.scalars(select(TicketRequest.incident_id).where(
            TicketRequest.incident_id.in_([r[0] for r in rows]), TicketRequest.source == "user",
            TicketRequest.status.in_(("pending", "raised", "linked", "handled"))))) if rows else set()
    # listed in Users Affected: the user clicked Raise ticket / Add me, or the run was overnight (nobody could click)
    return [jf.Member(i, c, u or "", t or "", b or "", i in asked, cr == RECOVERED, (md or "") == "unattended")
            for i, c, u, t, b, cr, md in rows]


CATEGORY_NAMES = {"EXTERNAL_DEPENDENCY": "System / API down", "ENVIRONMENT": "User's PC", "ACCESS": "Access",
                  "DATA": "Input data", "BOT_DEFECT": "Bot defect", "UNKNOWN": "Not identified"}
SOURCE_NAMES = {"dependency": "Outage detection", "verified": "Approved answer (L2)", "rule": "Known-error rule",
                "history": "Knowledge base", "kb": "Knowledge base", "ai": "AI", "ai_reuse": "AI (earlier answer)",
                "none": "Not identified"}


def _row(name: str, value: str) -> str:
    """One row of a two-column Jira table: ||Field|Value|."""
    return f"||{name}|{value or '–'}|"


def _problem(inc: Incident, run: Run | None, real, comments: str, unmask, preview: bool, heading: bool = True) -> str:
    err = f"{{{{{_inline(inc.exception_type)}}}}}" if inc.exception_type else ""
    msg = _inline(real(inc.error_message), 800)
    rows = [
        _row("Bot", _inline(inc.bot or "unknown") + (f" (version {_inline(run.bot_version)})" if run and run.bot_version else "")),
        _row("Task", _inline(inc.task or "–")),
        _row("Error", f"{err} {msg}".strip()),
        _row("Last step reached", _inline(run.last_step if run and run.last_step else "–")),
        _row("Records written before the failure", "Yes" if run and run.write_step_reached else "No"),
        _row("Incident", f"INC-{inc.id}" if inc.id else "–"),
        _row("Run reference", _inline(inc.run_id)),
    ]
    if run and run.mode and run.mode != "unknown":
        rows.insert(2, _row("Run mode", _inline(run.mode)))
    lines = (["The Genie bot run below failed and was diagnosed by Genie Pulse (AI L1 Production Support)."]
             if heading else []) + rows
    out = inc.outcome or {}
    if out.get("result") == "failed" and out.get("at"):  # happened before the ticket – a fact that cannot go stale
        lines.append(f"\n*Note:* the user applied the L1 resolution and reran the task on "
                     f"{_inline(str(out['at'])[:10])}; it failed again with the same error.")
    if comments:
        lines += ["\n*Comments from the user:*", _block(comments)]
    # No log lines here: the logs are reached through "Log File Path(s)" (console links). Rerun results are added
    # as Jira comments when they happen (rerun_comment), so this snapshot never goes stale.
    return "\n".join(lines)


def _l1(inc: Incident, workaround: str = "") -> str:
    d = inc.decision or {}
    rows = [_row("Diagnosis", CATEGORY_NAMES.get(inc.category, _inline(inc.category or "–"))),
            _row("Identified by", SOURCE_NAMES.get(inc.source, _inline(inc.source or "–"))),
            _row("Summary", _inline(d.get("title") or "–"))]
    lines = ["The following L1 resolution was provided to the user:", *rows]
    if d.get("message"):
        lines += ["", _inline(d["message"], 1200)]
    steps = d.get("user_steps") or []
    if workaround:
        lines += ["", f"*Workaround from L2:* {_inline(workaround, 800)}"]
    if steps:
        lines += ["", "*Steps given to the user:*", *[f"# {_inline(x)}" for x in steps]]
    return "\n".join(lines)


def build_fields(inc: Incident, run: Run | None, tr: TicketRequest, preview: bool = False) -> dict:
    """The Jira ticket for L2. preview=True keeps every identifier masked (console preview, nothing leaves)."""
    s = get_settings()
    d = inc.decision or {}
    unmask = None if preview else log_unmasker(run)
    real = unmask or (lambda x: str(x or ""))
    comments = tr.comments_masked if preview else jira_comments(tr.comments_raw)
    title = d.get("title") or inc.exception_type or "Bot failure"
    members = members_for([inc.id]) or [jf.Member(inc.id or 0, inc.created_at or utcnow(),
                                                  getattr(tr, "user_id", "") or (run.user_id if run else ""), inc.task or "",
                                                  inc.bot or "")]
    sections = {"problem": _problem(inc, run, real, comments, unmask, preview),
                "l1": _l1(inc), "users": jf.users_section(members), "logs": jf.logs_section(members)}
    fields: dict = {
        "project": {"key": s.jira_project_key},
        "issuetype": {"name": s.jira_issue_type},
        "summary": jf.summary(inc.bot, inc.task or "", title),
        "description": jf.render(sections, jf.reference(run_id=inc.run_id)),
        "labels": jf.labels(),
    }
    for k, v in s.jira_extra_fields.items():
        fields.setdefault(k, v)
    if s.jira_components:
        fields["components"] = [{"name": c} for c in s.jira_components]
    if s.jira_epic_key:  # Server/DC: Epic Link custom field; Cloud: parent
        if s.jira_epic_link_field:
            fields[s.jira_epic_link_field] = s.jira_epic_key
        else:
            fields["parent"] = {"key": s.jira_epic_key}
    if tr.urgency == "urgent" and s.jira_priority_urgent:
        fields["priority"] = {"name": s.jira_priority_urgent}
    return fields


# ── create / link ─────────────────────────────────────────────────────────────────────
# Fields Jira fills itself or that the service always sends.
_AUTO_FIELDS = {"project", "issuetype", "summary", "description", "labels", "reporter", "attachment", "issuelinks"}


def check_create_fields(client) -> dict:
    """Compare the project's create screen with what build_fields sends. Read-only; no ticket is created."""
    s = get_settings()
    if not hasattr(client, "create_fields"):
        return {"checked": False, "problems": [], "note": "connector has no create_fields(); not checked"}
    fields = client.create_fields(s.jira_issue_type)
    ids = {f["id"] for f in fields}
    sent = _AUTO_FIELDS | set(s.jira_extra_fields) | ({"components"} if s.jira_components else set())
    problems = []
    if s.jira_epic_key:
        ef = s.jira_epic_link_field or "parent"
        sent.add(ef)
        if ef != "parent" and ef not in ids:
            names = [f"{f['id']} ({f['name']})" for f in fields if "epic" in f["name"].lower()]
            problems.append(f"GENIE_JIRA_EPIC_LINK_FIELD={ef} is not on the '{s.jira_issue_type}' create screen"
                            + (f"; epic fields there: {', '.join(names)}" if names else "; no epic field found there"))
    for k in sorted(set(s.jira_extra_fields) - ids):
        problems.append(f"GENIE_JIRA_EXTRA_FIELDS key {k} is not on the create screen")
    if s.jira_components and "components" not in ids:
        problems.append("GENIE_JIRA_COMPONENTS is set but Component is not on the create screen")
    missing = [f"{f['id']} ({f['name']})" for f in fields
               if f["required"] and not f["has_default"] and f["id"] not in sent]
    if missing:
        problems.append("required fields the service does not fill: " + ", ".join(missing)
                        + " – add them to GENIE_JIRA_EXTRA_FIELDS")
    return {"checked": True, "problems": problems, "required_missing": missing}


def _open_duplicate(bot: str, signature: str, task: str = "") -> str | None:
    s = get_settings()
    if not (s.jira_link_duplicates and signature):
        return None
    since = utcnow() - timedelta(days=s.jira_duplicate_days)
    with session_scope() as db:
        same_task = JiraTicket.task == task if task else or_(JiraTicket.task.is_(None), JiraTicket.task == "")
        jt = db.scalar(select(JiraTicket).where(JiraTicket.bot == bot, same_task, JiraTicket.signature == signature,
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
    if (tr.kind or "support") == "access":
        return _process_access(tr_id, tr, inc, actor)
    if inc.dependency_incident_id:  # requests from before the outage rule: an open outage never gets a ticket per run
        from genie_ai.intake.followup import _open_outage

        with session_scope() as db:
            di_id = _open_outage(db, inc)
            if di_id:
                t = db.get(TicketRequest, tr_id)
                t.status, t.handled_by = "handled", "outage"
                t.note = f"No ticket – outage #{di_id} is open; the user is emailed when the system is back."
                audit(db, actor, "ticket.outage", "ticket_request", tr_id, outage=di_id)
        if di_id:
            return {"status": "handled", "jira_key": ""}
    ki_key = ""
    if inc.known_issue_id:  # one ticket per known issue: a confirmed issue's ticket is reused, no comment per run
        with session_scope() as db:
            ki = db.get(KnownIssue, inc.known_issue_id)
            ki_key = ki.jira_key if ki and ki.status in ("confirmed", "resolved") else ""
    try:
        client = JiraClient()
        dup = None if ki_key else _open_duplicate(inc.bot, inc.signature, inc.task or "")
        if ki_key:
            key, status = ki_key, "linked"
        elif dup:
            client.comment(dup, f"Another occurrence reported by the Genie AI Support Service: run "
                                f"{_inline(inc.run_id)}, {'unattended' if tr.source == 'auto' else 'attended'} "
                                "(the user is shown in the Genie AI console)"
                                + (f"\nUser comments:\n{_block(jira_comments(tr.comments_raw))}" if tr.comments_raw else ""))
            key, status = dup, "linked"
        else:
            key = ""
            if tr.jira_attempts:  # a previous attempt may have created it before failing – never create twice
                key = find_by_reference(client, jf.reference(run_id=inc.run_id)) or ""
            key = key or client.create(build_fields(inc, run, tr))
            status = "raised"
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
            db.add(JiraTicket(key=key, bot=inc.bot, task=inc.task or "", signature=inc.signature,
                              summary=(inc.decision or {}).get("title", "")[:255], status="Open",
                              layout=jf.LAYOUT if status == "raised" else ""))
        else:
            jt.occurrences += 1
            jt.desc_dirty = True
        audit(db, actor, f"jira.{status}", "ticket_request", tr_id, jira_key=key)
    if status == "raised" and inc.known_issue_id:
        from genie_ai import known_issues

        known_issues.on_ticket_created(inc.id, key, actor)
        try:  # the ticket was built from one run: list every user of the known problem in Users Affected at once
            refresh_descriptions(force_key=key)
        except Exception as e:  # noqa: BLE001
            log.warning("Users Affected for %s not filled: %s", key, type(e).__name__)
    events.ticket_raised(tr_id, linked=status == "linked")
    if status == "linked":  # a user asked to be added: their employee number goes into Users Affected now, at once
        try:
            refresh_descriptions(force_key=key)
        except Exception as e:  # noqa: BLE001 – the regular refresh retries
            log.warning("Users Affected refresh for %s failed: %s", key, e)
    try:  # FR-21: the requester's GenieGuard shows the ticket; others with the same problem see "already raised"
        from genie_ai.intake.processor import update_status_for_ticket

        update_status_for_ticket(inc.id, key, linked=status == "linked")
    except Exception as e:  # noqa: BLE001 – the ticket stands; GenieGuard just isn't told
        log.warning("status update after ticket failed: %s", type(e).__name__)
    return {"status": status, "jira_key": key}


def _process_access(tr_id: int, tr: TicketRequest, inc: Incident, actor: str) -> dict:
    """An access request: its own small ticket for the Genie team (no logs, no names), one per user + bot + task."""
    from genie_ai import access_requests
    from genie_ai.intake.processor import update_status_for_access

    s = get_settings()
    try:
        key = JiraClient().create(access_requests.build_fields(inc, tr))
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
        t.status, t.jira_key, t.jira_error, t.handled_by = "raised", key, "", actor
        t.jira_attempts += 1
        i = db.get(Incident, t.incident_id)
        if i.state != "CLOSED":
            i.state = "TICKET_RAISED"
        access_requests.after_created(db, key, inc)
        # later requests for the same user + bot + task that were waiting for this key
        for other in db.scalars(select(TicketRequest).where(TicketRequest.kind == "access",
                                                            TicketRequest.handled_by == "access-already-requested",
                                                            TicketRequest.jira_key == "",
                                                            TicketRequest.user_id == t.user_id)):
            other.jira_key = key
        audit(db, actor, "jira.access_raised", "ticket_request", tr_id, jira_key=key)
    access_requests.team_email(tr_id, key)
    try:
        update_status_for_access(inc.id, key, already=False)
    except Exception as e:  # noqa: BLE001
        log.warning("status update after access request failed: %s", type(e).__name__)
    return {"status": "raised", "jira_key": key}


def register_manual(tr_id: int, key: str) -> None:
    """L2 raised the ticket by hand: track it like ours (status sync + duplicate linking)."""
    with session_scope() as db:
        tr = db.get(TicketRequest, tr_id)
        inc = db.get(Incident, tr.incident_id) if tr else None
        if inc is None:
            return
        jt = db.get(JiraTicket, key)
        if jt is None:
            db.add(JiraTicket(key=key, bot=inc.bot, task=inc.task or "", signature=inc.signature, created_by_service=False,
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
    recent = utcnow() - timedelta(days=14)  # closed tickets are re-checked for two weeks, to spot a reopen
    with session_scope() as db:
        open_ki = select(KnownIssue.jira_key).where(KnownIssue.jira_key != "",
                                                    KnownIssue.status.in_(("confirmed", "regression", "in_testing",
                                                                           "testing_failed", "ready_to_close")))
        keys = [k for k in db.scalars(select(JiraTicket.key).where(or_(
            JiraTicket.status_category != "done", JiraTicket.done_at >= recent, JiraTicket.key.in_(open_ki))))
            if KEY_RE.match(k)]
        ki_keys = set(db.scalars(select(KnownIssue.jira_key).where(KnownIssue.jira_key != "")))
    from genie_ai import ki_testing

    tcfg = ki_testing.settings()
    client = JiraClient()
    checked = assigned = resolved = reopened = testing = 0
    for i in range(0, len(keys), 50):
        chunk = keys[i:i + 50]
        for issue in client.search(f"key in ({','.join(chunk)})", fields="status,resolution,assignee,description",
                                   limit=len(chunk)):
            f = issue.get("fields") or {}
            st = f.get("status") or {}
            cat = (st.get("statusCategory") or {}).get("key", "new")
            assignee = (f.get("assignee") or {}).get("displayName", "") if f.get("assignee") else ""
            resolution = (f.get("resolution") or {}).get("name", "") if f.get("resolution") else ""
            newly_assigned = newly_done = newly_reopened = False
            in_testing_now = cat != "done" and ki_testing.is_testing_status(st.get("name", ""), tcfg)
            with session_scope() as db:
                jt = db.get(JiraTicket, issue["key"])
                if jt is None:
                    continue
                was_testing = ki_testing.is_testing_status(jt.status or "", tcfg) and jt.status_category != "done"
                newly_assigned = bool(assignee) and not jt.assignee
                newly_done = cat == "done" and jt.status_category != "done"
                newly_reopened = cat != "done" and jt.status_category == "done"
                if newly_done:
                    jt.done_at = utcnow()
                if newly_reopened:
                    jt.done_at = None
                now = utcnow()
                if jt.picked_at is None and (assignee or cat != "new"):
                    jt.picked_at = now  # SLA: picked up (seen at this sync – at most one sync interval late)
                if jt.status and st.get("name", "") != jt.status:
                    jt.status_changed_at = now  # SLA: an L2 update (the service never changes a ticket's status)
                jt.status, jt.status_category, jt.resolution, jt.assignee = st.get("name", ""), cat, resolution, assignee
                jt.synced_at = utcnow()
                if newly_done:
                    for inc in db.scalars(select(Incident).join(TicketRequest, TicketRequest.incident_id == Incident.id)
                                          .where(TicketRequest.jira_key == jt.key)):
                        if inc.state == "TICKET_RAISED":
                            ok = (inc.outcome or {}).get("result") in ("success", "clean_run")
                            inc.state = "RESOLVED" if ok else "TICKET_RESOLVED"  # already reran OK: nothing to wait for
                    audit(db, actor, "jira.resolved", "jira_ticket", jt.key, resolution=resolution)
            checked += 1
            if newly_assigned and not newly_done:
                events.ticket_assigned(issue["key"])
                assigned += 1
            from genie_ai import known_issues

            if newly_done:
                from genie_ai.db import CodeFinding

                with session_scope() as db:  # a code finding's ticket closed → the finding is fixed
                    for cf in db.scalars(select(CodeFinding).where(CodeFinding.jira_key == issue["key"],
                                                                   CodeFinding.status.in_(("new", "acknowledged")))):
                        cf.status = "fixed"
                        audit(db, actor, "code_finding.fixed_in_jira", "code_finding", cf.id, jira_key=issue["key"])
                with session_scope() as db:
                    jt_kind = (db.get(JiraTicket, issue["key"]).kind or "support")
                if jt_kind == "access":  # granted or declined – never a "please rerun"
                    from genie_ai import access_requests

                    access_requests.on_done(issue["key"], resolution)
                    resolved += 1
                    continue
                if issue["key"] not in ki_keys:  # a known issue's users get one email with the fix (below)
                    events.ticket_resolved(issue["key"], resolution)
                known_issues.on_jira_done(issue["key"], resolution, f.get("description") or "")
                resolved += 1
            if newly_reopened:
                known_issues.on_jira_reopened(issue["key"])
                reopened += 1
            if issue["key"] in ki_keys:  # L2 put the fix in testing (or took it back)
                if in_testing_now:
                    testing += len(ki_testing.on_jira_testing(issue["key"], f.get("description") or "",
                                                              fresh=not was_testing))
                elif was_testing and cat != "done":
                    ki_testing.on_jira_left_testing(issue["key"])
    return {"checked": checked, "assigned": assigned, "resolved": resolved, "reopened": reopened, "testing": testing}


# ── known issues: one ticket per root cause ───────────────────────────────────────────
def track_ticket(db, key: str, ki: KnownIssue) -> None:
    """Make sure the status sync follows the known issue's ticket."""
    if db.get(JiraTicket, key) is None:
        db.add(JiraTicket(key=key, bot=ki.bot, task="", signature=f"ki-{ki.id}", summary=ki.title[:255],
                          status="Open", created_by_service=False))


def known_issue_sections(ki_id: int) -> tuple[dict, dict, Incident, Run | None]:
    """(sections, info, example incident, its run) for a known issue's ticket – used to create and to refresh it."""
    from genie_ai import known_issues

    info = known_issues.get(ki_id)
    with session_scope() as db:
        ex = db.scalar(select(Incident).where(Incident.known_issue_id == ki_id).order_by(Incident.id.desc()))
        if ex is None:
            raise IntegrationError("The known issue has no incidents")
        run = db.get(Run, ex.run_id)
        db.expunge(ex)
        if run is not None:
            db.expunge(run)
        workaround = (db.get(KnownIssue, ki_id).workaround or "")
    unmask = log_unmasker(run)
    real = unmask or (lambda x: str(x or ""))
    members = members_for(ki_id=ki_id)
    tasks = jf.ticket_tasks(members) or info["tasks"]
    info = {**info, "ticket_tasks": tasks}
    match = {"rule": "a known-error rule", "error": "the same error", "similar": "a similar error"}.get(
        info["match_kind"], _inline(info["match_kind"]))
    err = f"{{{{{_inline(info['exception_type'])}}}}}" if info["exception_type"] else ""
    problem = "\n".join([
        f"Genie Pulse grouped {info['runs']} failed run(s) of {info['users']} user(s) into known issue *KI-{ki_id}* "
        f"(matched by {match}). One ticket covers all of them.",
        _row("Known issue", f"KI-{ki_id}"),
        _row("Bot", _inline(info["bot"])),
        _row("Task(s)" if len(tasks) != 1 else "Task", _inline(", ".join(tasks) or "–")),
        _row("Error", f"{err} {_inline(info['error_message'], 800)}".strip()),
        "", "*Most recent run:*", _problem(ex, run, real, "", unmask, False, heading=False)])
    users = jf.users_section(members, f"KI-{ki_id}")
    if len(tasks) > 1:  # the summary names the bot only – the tasks are listed here
        users = f"*Tasks affected ({len(tasks)}):* {_inline(', '.join(tasks))}\n" + users
    sections = {"problem": problem, "l1": _l1(ex, workaround), "users": users, "logs": jf.logs_section(members)}
    return sections, info, ex, run


def build_known_issue_fields(ki_id: int, regression_of: str = "", record: dict | None = None) -> dict:
    """The ticket for a known issue: one ticket for every run, user and task that hit the same root cause."""
    s = get_settings()
    sections, info, ex, _run = known_issue_sections(ki_id)
    if regression_of:
        sections["problem"] = (f"*Regression:* the same error came back after {regression_of} was closed.\n"
                               + sections["problem"])
    if record:  # every affected user already reran OK – raised by L2 for the record, nothing is broken now
        sections["problem"] = (f"*Resolved by L1 resolution – raised for the record:* all {record.get('users', 0)} affected "
                               f"user(s) reran the task successfully after the L1 resolution ({record.get('runs', 0)} "
                               f"failed run(s) before, {record.get('tasks', 0)} task(s)). Nothing is failing now. "
                               "Raised for the record – review and close.\n"
                               + sections["problem"])
        sections["l2_rca"] = sections["l2_fix"] = jf.L2_NOT_REQUIRED
    tasks = info["ticket_tasks"]
    fields: dict = {
        "project": {"key": s.jira_project_key},
        "issuetype": {"name": s.jira_issue_type},
        "summary": jf.summary(info["bot"], tasks[0] if len(tasks) == 1 else "", info["title"] or ex.exception_type,
                              suffix=f"(regression of {regression_of})" if regression_of else
                              "(resolved by L1 resolution – for the record)" if record else ""),
        "description": jf.render(sections, jf.reference(ki_id=ki_id)),
        "labels": jf.labels(ki_id),
    }
    for k, v in s.jira_extra_fields.items():
        fields.setdefault(k, v)
    if s.jira_components:
        fields["components"] = [{"name": c} for c in s.jira_components]
    if s.jira_epic_key:
        if s.jira_epic_link_field:
            fields[s.jira_epic_link_field] = s.jira_epic_key
        else:
            fields["parent"] = {"key": s.jira_epic_key}
    return fields


def create_known_issue_ticket(ki_id: int, actor: str, regression_of: str = "", record: dict | None = None) -> str:
    s = get_settings()
    if not s.jira_enabled:
        raise IntegrationError("Jira integration is switched off (GENIE_JIRA_ENABLED) – enter the key of a ticket "
                               "raised by hand instead")
    client = JiraClient()
    with session_scope() as db:
        ki = db.get(KnownIssue, ki_id)
        attempts = ki.jira_attempts
        ki.jira_attempts += 1
    if attempts:  # an earlier attempt may have created it before failing – never create twice
        found = find_by_reference(client, jf.reference(ki_id=ki_id))
        if found:
            return found
    fields = build_known_issue_fields(ki_id, regression_of, record)
    key = client.create(fields)
    with session_scope() as db:
        mark_layout(db, key, bot=fields["summary"].split(" - ")[0], signature=f"ki-{ki_id}", summary=fields["summary"])
        audit(db, actor, "jira.raised", "known_issue", ki_id, jira_key=key)
    from genie_ai.notify import events

    events.known_issue_ticket_raised(ki_id, key, regression_of, record)  # the Genie team hears about every new ticket
    return key


# ── finding and refreshing our own tickets ────────────────────────────────────────────
def find_by_reference(client, ref: str) -> str:
    """Our ticket for a reference (KI-12 / R-<run>), found by the description footer – no extra labels needed."""
    s = get_settings()
    found = client.search(f'project = "{s.jira_project_key}" AND text ~ "\\"Genie reference: {ref}\\""',
                          fields="status", limit=1)
    return found[0]["key"] if found else ""


def mark_layout(db, key: str, **kw) -> None:
    jt = db.get(JiraTicket, key)
    if jt is None:
        jt = JiraTicket(key=key, status="Open", **{k: v for k, v in kw.items() if v is not None})
        db.add(jt)
    jt.layout = jf.LAYOUT


REFRESH_EVERY_MIN = 1  # Users Affected follows new runs within about a minute


def refresh_descriptions(force_key: str = "") -> dict:
    """Rewrite Users Affected / Log File Path(s) of our v2 tickets that got new incidents (at most once a minute).
    L2's sections and anything else L2 typed are kept. Tickets created before the standard layout are never touched."""
    s = get_settings()
    if not s.jira_enabled:
        return {"updated": 0}
    cutoff = utcnow() - timedelta(minutes=REFRESH_EVERY_MIN)
    _mark_all_once()
    _mark_tasks_logs_once()
    with session_scope() as db:
        q = select(JiraTicket).where(JiraTicket.layout == jf.LAYOUT, JiraTicket.status_category != "done")
        q = q.where(JiraTicket.key == force_key) if force_key else q.where(JiraTicket.desc_dirty.is_(True))
        due = [(t.key, t.signature) for t in db.scalars(q)
               if force_key or t.desc_updated_at is None or _aware(t.desc_updated_at) <= cutoff]
    if not due:
        return {"updated": 0}
    client = JiraClient()
    updated, commented = 0, 0
    for key, sig in due:
        try:
            ki_id = int(sig[3:]) if sig.startswith("ki-") and sig[3:].isdigit() else None
            if not ki_id:  # a ticket raised from one incident that a known problem later took over
                with session_scope() as db:
                    ki_id = db.scalar(select(KnownIssue.id).where(KnownIssue.jira_key == key))
            tasks: list[str] = []
            bot = ""
            if ki_id:
                sections, info, _ex, _run = known_issue_sections(ki_id)
                tasks, bot = info["ticket_tasks"], info["bot"]
            else:
                members = members_for(jira_key=key)
                sections = {"users": jf.users_section(members), "logs": jf.logs_section(members)}
            current = client.search(f'key = "{key}"', fields="description,summary", limit=1)
            desc = ((current[0].get("fields") or {}).get("description") or "") if current else ""
            summary_now = ((current[0].get("fields") or {}).get("summary") or "") if current else ""
            _summary_follows_tasks(client, key, bot, tasks, summary_now)
            merged = jf.merge(desc, sections)
            if merged is not None and merged != desc and hasattr(client, "update"):
                client.update(key, {"description": merged})
                updated += 1
            elif merged is None or not hasattr(client, "update"):  # L2 changed the layout / connector cannot edit
                client.comment(key, "Genie AI Support – ticket updated:\n" + sections["users"])
                commented += 1
            _layout_note_once(client, key)
            with session_scope() as db:
                t = db.get(JiraTicket, key)
                t.desc_dirty, t.desc_updated_at = False, utcnow()
        except IntegrationError as e:
            log.warning("description refresh for %s failed: %s", key, e)
    return {"updated": updated, "commented": commented}


def _summary_follows_tasks(client, key: str, bot: str, tasks: list[str], summary_now: str) -> bool:
    """"IM - Task A - issue" becomes "IM - issue" once users of a second task are on the ticket (the tasks are then
    listed under Users Affected). Only a summary still in the service's own "bot - task - issue" form is changed –
    one L2 rewrote in Jira is left alone."""
    if len(tasks) < 2 or not bot or not summary_now or not hasattr(client, "update"):
        return False
    prefix = next((f"{bot} - {x} - " for x in tasks if summary_now.startswith(f"{bot} - {x} - ")), "")
    if not prefix:
        return False
    new = (f"{bot} - " + summary_now[len(prefix):])[:255]
    client.update(key, {"summary": new})
    client.comment(key, f"Genie AI Support – users of {len(tasks)} tasks of {bot} are on this ticket "
                        f"({', '.join(tasks)}). The summary now names the bot only; the tasks are listed under "
                        "Users Affected.")
    with session_scope() as db:
        t = db.get(JiraTicket, key)
        if t is not None:
            t.summary = new
        audit(db, "genie-ai", "jira.summary_tasks", "jira", key, tasks=tasks)
    return True


USERS_LAYOUT_KEY = "jira_users_asked_only_v2"  # Dec 2026: only users who asked are listed; the rest are counted
USERS_NOTE = ("Genie AI Support – Users Affected now lists only users who clicked Raise ticket or Add me in GenieGuard "
              "(or whose run was overnight). Everyone else who hit the problem is shown as a count. Listed users get "
              "the e-mails about this ticket.")


def _mark_all_once() -> int:
    """Once: every open ticket in the standard layout gets the per-task Users Affected table on the next refresh."""
    from genie_ai.db import ControlSetting

    with session_scope() as db:
        if db.get(ControlSetting, USERS_LAYOUT_KEY) is not None:
            return 0
        n = 0
        made_before = utcnow() - timedelta(minutes=5)  # tickets raised just now already have the new table
        for t in db.scalars(select(JiraTicket).where(JiraTicket.layout == jf.LAYOUT, JiraTicket.status_category != "done")):
            if t.created_at is not None and _aware(t.created_at) > made_before:
                continue
            t.desc_dirty, t.desc_updated_at = True, None
            n += 1
        keys = [t.key for t in db.scalars(select(JiraTicket).where(JiraTicket.desc_dirty.is_(True),
                                                                   JiraTicket.desc_updated_at.is_(None)))]
        db.add(ControlSetting(key=USERS_LAYOUT_KEY, value={"tickets": n, "note_pending": keys}, updated_by="system"))
        audit(db, "system", "jira.users_layout_refresh", "jira", "users-affected", tickets=n)
        return n


TASKS_LOGS_KEY = "jira_tasks_logs_v1"  # Dec 2026: summary follows the tasks; logs only of users on the ticket


def _mark_tasks_logs_once() -> int:
    """Once: every open standard-layout ticket is refreshed (summary and Log File Path(s)), without a comment."""
    from genie_ai.db import ControlSetting

    with session_scope() as db:
        if db.get(ControlSetting, TASKS_LOGS_KEY) is not None:
            return 0
        n = 0
        for t in db.scalars(select(JiraTicket).where(JiraTicket.layout == jf.LAYOUT, JiraTicket.status_category != "done")):
            t.desc_dirty, t.desc_updated_at, n = True, None, n + 1
        db.add(ControlSetting(key=TASKS_LOGS_KEY, value={"tickets": n}, updated_by="system"))
        audit(db, "system", "jira.tasks_logs_refresh", "jira", "tickets", tickets=n)
        return n


def _layout_note_once(client, key: str) -> None:
    """One explanatory comment on each existing ticket whose Users Affected was rewritten (Dec 2026)."""
    from genie_ai.db import ControlSetting

    with session_scope() as db:
        row = db.get(ControlSetting, USERS_LAYOUT_KEY)
        pending = list(((row.value or {}) if row else {}).get("note_pending") or [])
        if key not in pending:
            return
    client.comment(key, USERS_NOTE)
    with session_scope() as db:
        row = db.get(ControlSetting, USERS_LAYOUT_KEY)
        v = dict(row.value or {})
        v["note_pending"] = [k for k in v.get("note_pending") or [] if k != key]
        row.value = v


def _aware(dt):
    from datetime import UTC

    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
