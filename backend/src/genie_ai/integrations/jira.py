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
    return get_log_store(s) if run is not None and run.origin == "log_fallback" else get_store(s)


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


# Same layout as the team's own tickets, so the knowledge base finds the fix in the description once L2 fills it in.
RESOLUTION_NOTE = ("_L2: when resolving, replace \"To be updated\" below with what fixed it – the Genie AI knowledge "
                   "base learns from this section._")
RESOLUTION_PLACEHOLDER = "To be updated"


def build_fields(inc: Incident, run: Run | None, tr: TicketRequest, preview: bool = False) -> dict:
    """The Jira ticket for L2. preview=True keeps every identifier masked (console preview, nothing leaves)."""
    s = get_settings()
    d = inc.decision or {}
    unmask = None if preview else log_unmasker(run)
    real = unmask or (lambda x: str(x or ""))
    comments = tr.comments_masked if preview else jira_comments(tr.comments_raw)
    title = d.get("title") or inc.exception_type or "Bot failure"
    bot = inc.bot or "unknown bot"
    task = inc.task or ""
    lines = [
        "h3. Problem statement:",
        f"*Bot:* {_inline(bot)} {_inline(run.bot_version) if run and run.bot_version else ''} | "
        + (f"*Task:* {_inline(task)} | " if task else "") +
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
    lines.append(RESOLUTION_NOTE)
    lines += ["h3. Resolution description:", RESOLUTION_PLACEHOLDER]
    labels = [*s.jira_labels, f"genie-run-{_label(inc.run_id)}", f"genie-bot-{_label(bot)}"]
    if task:
        labels.append(f"genie-task-{_label(task)}")
    if inc.signature:
        labels.append(f"genie-sig-{inc.signature[:12]}")
    fields: dict = {
        "project": {"key": s.jira_project_key},
        "issuetype": {"name": s.jira_issue_type},
        "summary": " ".join(f"[Genie] {bot}{' – ' + task if task else ''}: {title}".split())[:250],
        "description": "\n".join(lines),
        "labels": [x for x in labels if x],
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
                    client.attach(key, f"{inc.run_id}.log", raw_log_store(run).get(raw_log_key(run), s.intake_max_log_bytes))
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
            db.add(JiraTicket(key=key, bot=inc.bot, task=inc.task or "", signature=inc.signature,
                              summary=(inc.decision or {}).get("title", "")[:255], status="Open"))
        else:
            jt.occurrences += 1
        audit(db, actor, f"jira.{status}", "ticket_request", tr_id, jira_key=key)
    if status == "raised" and inc.known_issue_id:
        from genie_ai import known_issues

        known_issues.on_ticket_created(inc.id, key, actor)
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
        keys = [k for k in db.scalars(select(JiraTicket.key).where(or_(
            JiraTicket.status_category != "done", JiraTicket.done_at >= recent))) if KEY_RE.match(k)]
        ki_keys = set(db.scalars(select(KnownIssue.jira_key).where(KnownIssue.jira_key != "")))
    client = JiraClient()
    checked = assigned = resolved = reopened = 0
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
            with session_scope() as db:
                jt = db.get(JiraTicket, issue["key"])
                if jt is None:
                    continue
                newly_assigned = bool(assignee) and not jt.assignee
                newly_done = cat == "done" and jt.status_category != "done"
                newly_reopened = cat != "done" and jt.status_category == "done"
                if newly_done:
                    jt.done_at = utcnow()
                if newly_reopened:
                    jt.done_at = None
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
            from genie_ai import known_issues

            if newly_done:
                if issue["key"] not in ki_keys:  # a known issue's users get one email with the fix (below)
                    events.ticket_resolved(issue["key"], resolution)
                known_issues.on_jira_done(issue["key"], resolution, f.get("description") or "")
                resolved += 1
            if newly_reopened:
                known_issues.on_jira_reopened(issue["key"])
                reopened += 1
    return {"checked": checked, "assigned": assigned, "resolved": resolved, "reopened": reopened}


# ── known issues: one ticket per root cause ───────────────────────────────────────────
def track_ticket(db, key: str, ki: KnownIssue) -> None:
    """Make sure the status sync follows the known issue's ticket."""
    if db.get(JiraTicket, key) is None:
        db.add(JiraTicket(key=key, bot=ki.bot, task="", signature=f"ki-{ki.id}", summary=ki.title[:255],
                          status="Open", created_by_service=False))


def build_known_issue_fields(ki_id: int) -> dict:
    """The ticket for a known issue: the pattern (runs, users, tasks) + one example run (same format as single tickets)."""
    from types import SimpleNamespace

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
    example_tr = SimpleNamespace(comments_masked="", comments_raw="", source="user", user_id="", urgency="normal")
    example = build_fields(ex, run, example_tr)
    head = [
        "h3. Problem statement:",
        "_Known issue, grouped by the Genie AI Support Service._",
        f"*Bot:* {_inline(info['bot'])} | *Diagnosis:* {CATEGORY_LABEL.get(info['category'], info['category'])} | "
        f"*Matched by:* {_inline(info['match_kind'])}",
        f"*Failed runs:* {info['runs']} | *Users affected:* {info['users']} | "
        f"*Tasks:* {_inline(', '.join(info['tasks']) or '–')}",
        f"*First seen:* {info['first_seen']:%Y-%m-%d %H:%M} | *Last seen:* {info['last_seen']:%Y-%m-%d %H:%M}",
        f"*Error:* {_inline(info['exception_type'])} – {_inline(info['error_message'], 800)}",
    ]
    if info["workaround"]:
        head += ["*Workaround given to users:* " + _inline(info["workaround"], 800)]
    head += ["Users who hit this issue are told it is known and that L2 is working on it; new runs are added to this "
             "ticket as one summary comment per day.", "h3. Example run"]
    labels = [x for x in example["labels"] if not x.startswith(("genie-run-", "genie-task-"))] + [f"genie-ki-{ki_id}"]
    example.update(
        summary=" ".join(f"[Genie] {info['bot']}: {info['title']} (known issue – {info['runs']} runs, "
                         f"{info['users']} users)".split())[:250],
        description="\n".join(head) + "\n" + example["description"].split("\n", 1)[1],
        labels=labels)
    return example


def create_known_issue_ticket(ki_id: int, actor: str, regression_of: str = "") -> str:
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
        found = client.search(f'project = "{s.jira_project_key}" AND labels = "genie-ki-{ki_id}"', fields="status", limit=1)
        if found:
            return found[0]["key"]
    fields = build_known_issue_fields(ki_id)
    if regression_of:  # a new ticket after a regression names the closed one
        fields["summary"] = f"[Regression of {regression_of}] {fields['summary']}"[:250]
        fields["description"] = (f"h3. Regression\nThe same error came back after {regression_of} was closed. "
                                 f"Earlier ticket: {regression_of}\n" + fields["description"])
        fields["labels"] = [*fields.get("labels", []), f"genie-regression-of-{_label(regression_of)}"]
    key = client.create(fields)
    with session_scope() as db:
        audit(db, actor, "jira.raised", "known_issue", ki_id, jira_key=key)
    return key
