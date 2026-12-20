"""Known issues: one record – and one Jira ticket – per root cause, whichever user or task hit it.

Matching a new incident (rules first, no AI):
  1. rule      – same known-error rule in the same bot (e.g. FILE_LOCKED in IM)
  2. error     – same exception type + normalised message in the same bot, whatever the task
  3. similar   – AI-diagnosed errors whose wording differs a little: the masked error texts are ≥ 0.92 similar
                 (one small embedding, ~50 tokens)

Grouping is automatic, by confidence (Known issues → Grouping settings; no L2 confirmation needed):
  • high   – same rule, same cleaned error, or the same error in the same shared code in another bot → grouped and
             active straight away
  • medium – similar wording (≥ 0.92) → grouped and active, flagged "check grouping" for L2
  • low    – somewhat similar (≥ 0.85) → not grouped; shown on the incident as a suggestion
An issue starts:
  • bot defect / unknown / other: at the 2nd run with the same root cause, or as soon as a user asks for a ticket
  • user's PC / access / data: only as a pattern – 3 users or 5 runs within 7 days (e.g. the bot leaves Excel open)
A high-confidence bot defect raises its own Jira ticket at 3 users or 5 runs, even when nobody clicks Raise ticket.
L2 can split, move, merge or undo a grouping at any time.

Once it has a Jira ticket, every matching run tells its user "known issue <KEY>, L2 is working on it" (on top of
the L1 resolution and any L2 workaround), "Raise ticket" adds the user to the issue instead of raising another ticket, new
runs reach Jira as one summary comment per day, and everyone affected is emailed when the ticket is resolved.
A resolved issue that comes back is flagged as a regression on the same record.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta

import numpy as np
from sqlalchemy import func, select

from genie_ai.config import get_settings
from genie_ai.db import (
    ControlSetting,
    Incident,
    JiraTicket,
    KnownIssue,
    Run,
    TicketRequest,
    VerifiedAnswer,
    audit,
    session_scope,
    utcnow,
)
from genie_ai.masking.masker import get_masker

log = logging.getLogger(__name__)
USER_SIDE = {"ENVIRONMENT", "ACCESS", "DATA"}
OPEN = ("proposed", "confirmed")
# every affected user's rerun passed – L2 to close: no ticket yet (l1_resolved) / ticket open (reruns_ok)
RERUNS_OK = ("l1_resolved", "reruns_ok")
AFTER_FIX = ("fix_released", "regression", "closed_not_fixed")  # Jira closed – new runs still join the issue
FIXED_RESOLUTIONS = {"", "fixed", "done", "resolved", "complete", "completed", "fixed/completed"}
SIMILAR_SOURCES = {"ai", "ai_reuse", "none", "history", "kb"}
TESTING = ("in_testing", "testing_failed", "ready_to_close")  # L2's fix is being tested (see ki_testing.py)


class KnownIssueError(Exception):
    pass


# ── keys ──────────────────────────────────────────────────────────────────────────────
def error_key(bot: str, exception_type: str, message: str) -> str:
    """Cross-task signature: the task is left out on purpose (same defect in two tasks = one issue)."""
    return hashlib.sha1(f"{bot.lower()}|{exception_type}|{message.strip()}".encode()).hexdigest()[:40]


def _key(inc: Incident) -> tuple[str, str]:
    if inc.rule_id:
        return "rule", inc.rule_id[:100]
    if inc.exception_type or inc.error_message:
        return "error", error_key(inc.bot, inc.exception_type, inc.error_message)
    return "", ""


def _probe(inc: Incident) -> str:
    title = (inc.decision or {}).get("title", "")
    return f"{inc.exception_type}: {inc.error_message}".strip(": ")[:1000] or title


def _vector(text: str) -> list[float] | None:
    if not text:
        return None
    try:
        from genie_ai.kb.embedder import get_embedder

        v = np.asarray(get_embedder(get_settings()).embed([text])[0], dtype=np.float32)
        n = float(np.linalg.norm(v))
        return (v / n).round(5).tolist() if n else None
    except Exception as e:  # noqa: BLE001 – the similar match is optional; rules and error keys still work
        log.info("known-issue similarity unavailable: %s", type(e).__name__)
        return None


def _cos(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return float(np.dot(np.asarray(a), np.asarray(b)))


GROUPING_KEY = "ki_grouping"
SHARED_CODE_DEFAULT = ["Genie.Common.", "Genie.Shared.", "Genie.Core."]
_NS_RE = re.compile(r"^[A-Za-z_][\w.]{0,99}$")


def grouping_settings() -> dict:
    """Confidence levels and automatic tickets – kept in the database (Known issues → Grouping settings)."""
    s = get_settings()
    d = {"similar": float(s.known_issue_similarity), "suggest": 0.85, "auto_ticket": True, "auto_ticket_users": 3,
         "auto_ticket_runs": 5, "cross_bot": True, "shared_code": list(SHARED_CODE_DEFAULT)}
    with session_scope() as db:
        row = db.get(ControlSetting, GROUPING_KEY)
        if row is not None and isinstance(row.value, dict):
            d.update({k: v for k, v in row.value.items() if k in d})
    return d


def save_grouping_settings(values: dict, actor: str) -> dict:
    cur = grouping_settings()
    new = dict(cur)
    try:
        if "similar" in values:
            new["similar"] = round(float(values["similar"]), 3)
        if "suggest" in values:
            new["suggest"] = round(float(values["suggest"]), 3)
        for k in ("auto_ticket_users", "auto_ticket_runs"):
            if k in values:
                new[k] = int(values[k])
    except (TypeError, ValueError) as e:
        raise ValueError("numbers only") from e
    for k in ("auto_ticket", "cross_bot"):
        if k in values:
            new[k] = bool(values[k])
    if "shared_code" in values:
        items = [str(x).strip() for x in (values["shared_code"] or []) if str(x).strip()][:10]
        if any(not _NS_RE.match(x) for x in items):
            raise ValueError("shared code: namespaces such as Genie.Common. (letters, digits, dots)")
        new["shared_code"] = items
    if not 0.80 <= new["similar"] <= 0.99:
        raise ValueError("'Group automatically' similarity must be between 0.80 and 0.99")
    if not 0.70 <= new["suggest"] < new["similar"]:
        raise ValueError("'Suggest to L2' similarity must be at least 0.70 and below the automatic level")
    if not (1 <= new["auto_ticket_users"] <= 50 and 1 <= new["auto_ticket_runs"] <= 100):
        raise ValueError("automatic ticket: 1–50 users, 1–100 runs")
    with session_scope() as db:
        row = db.get(ControlSetting, GROUPING_KEY)
        if row is None:
            db.add(ControlSetting(key=GROUPING_KEY, value=new, updated_by=actor))
        else:
            row.value, row.updated_by = new, actor
        audit(db, actor, "known_issue.grouping_settings", "setting", GROUPING_KEY,
              **{k: new[k] for k in new if new[k] != cur.get(k)})
    return new


def shared_frame(frames: list[str] | None, prefixes: list[str]) -> str:
    """The first stack frame in shared Genie code (e.g. Genie.Common.IconLogin.Login) – '' when none."""
    for f in frames or []:
        t = str(f).strip()
        t = t[3:] if t.startswith("at ") else t
        method = t.split("(")[0].split(" in ")[0].strip()
        if method and any(method.startswith(p) for p in prefixes if p):
            return method[:300]
    return ""


def _frames(inc) -> list[str]:
    return list(getattr(inc, "frames", None) or (getattr(inc, "evidence", None) or {}).get("frames") or [])


def _same_error(a_type: str, a_msg: str, b_type: str, b_msg: str) -> bool:
    return bool(a_type or a_msg) and (a_type or "") == (b_type or "") and \
        " ".join((a_msg or "").split()).lower() == " ".join((b_msg or "").split()).lower()


def _eligible(inc: Incident) -> bool:
    return not inc.dependency_incident_id  # outages already get one alert for everyone (Systems & outages)


# ── matching ──────────────────────────────────────────────────────────────────────────
# ── L2's own match conditions ("this error belongs to KI-12 too") ──────────────────────
_cond_cache: list | None = None


def reset_condition_cache() -> None:
    global _cond_cache
    _cond_cache = None


def _conditions() -> list:
    """[(ki_id, bot, status, [compiled conditions])] of the issues that have conditions; cached until a change."""
    global _cond_cache
    if _cond_cache is None:
        from genie_ai.rules_store import compile_match

        with session_scope() as db:
            rows = db.execute(select(KnownIssue.id, KnownIssue.bot, KnownIssue.status, KnownIssue.conditions)
                              .where(KnownIssue.status.in_(OPEN + AFTER_FIX + TESTING))).all()
        out = []
        for ki_id, bot, status, conds in rows:
            compiled = []
            for c in conds or []:
                try:
                    compiled.append(compile_match(c))
                except Exception:  # noqa: BLE001 – a broken condition never stops the intake
                    log.error("known issue %s: condition skipped", ki_id)
            if compiled:
                out.append((ki_id, bot, status, compiled))
        _cond_cache = out
    return _cond_cache


def match_conditions(*, bot: str, task: str = "", exception_type: str = "", message: str = "", text: str = "",
                     failure_type: str = "", confirmed_only: bool = False) -> KnownIssue | None:
    """The known issue whose L2 conditions match this error (newest first). Read-only."""
    from genie_ai.rules_store import matches

    if not get_settings().known_issues_enabled:
        return None
    for ki_id, ki_bot, status, compiled in sorted(_conditions(), key=lambda t: -t[0]):
        if confirmed_only and status != "confirmed":
            continue
        for c in compiled:
            if not c["bots"] and ki_bot and ki_bot != bot:
                continue
            if matches(c, exception_type=exception_type, message=message, text=text, failure_type=failure_type,
                       bot=bot, task=task):
                with session_scope() as db:
                    ki = db.get(KnownIssue, ki_id)
                    if ki is not None:
                        db.expunge(ki)
                    return ki
    return None


class Match:
    """What a new run matched: the issue, how ('same rule', 'similar 0.94' …), the confidence, or only a suggestion."""

    def __init__(self, ki: KnownIssue | None = None, how: str = "", confidence: str = "", suggest: dict | None = None):
        self.ki, self.how, self.confidence, self.suggest = ki, how, confidence, suggest


def _open_statuses(k: KnownIssue, since_resolved) -> bool:
    return k.status in OPEN + AFTER_FIX + TESTING + RERUNS_OK or (
        k.status == "resolved" and k.resolved_at and _aware(k.resolved_at) >= since_resolved)


def match(inc) -> Match:
    """The open (or recently resolved) known issue this incident belongs to, with the confidence. Read-only."""
    s = get_settings()
    if not s.known_issues_enabled:
        return Match()
    if getattr(inc, "known_issue_id", None):  # the engine already matched L2's conditions
        with session_scope() as db:
            ki = db.get(KnownIssue, inc.known_issue_id)
            if ki is not None:
                db.expunge(ki)
                return Match(ki, "L2's match condition", "high")
    if getattr(inc, "dependency_incident_id", None) is None:
        hit = match_conditions(bot=inc.bot, task=getattr(inc, "task", "") or "",
                               exception_type=inc.exception_type or "", message=inc.error_message or "",
                               text=getattr(inc, "error_text", "") or inc.error_message or "",
                               failure_type=getattr(inc, "failure_type", "") or "")
        if hit is not None:
            return Match(hit, "L2's match condition", "high")
    if not _eligible(inc):
        return Match()
    g = grouping_settings()
    kind, key = _key(inc)
    since_resolved = utcnow() - timedelta(days=s.known_issue_regression_days)
    with session_scope() as db:
        every = [k for k in db.scalars(select(KnownIssue).where(KnownIssue.status != "dismissed")
                                       .order_by(KnownIssue.id.desc())) if _open_statuses(k, since_resolved)]
        for k in every:
            db.expunge(k)
    mine = [k for k in every if k.bot == inc.bot or inc.bot in (k.other_bots or [])]
    hit = next((k for k in mine if key and k.match_kind == kind and k.match_key == key), None)
    if hit is None and kind == "error":  # an issue first found via a rule may also hold the same error
        hit = next((k for k in mine if k.match_kind == "error" and k.match_key == key), None)
    if hit is None and kind == "error":  # the same error that joined from another bot
        hit = next((k for k in mine if k.bot != inc.bot and _same_error(
            k.exception_type, k.error_message, inc.exception_type, inc.error_message)), None)
    if hit is not None:
        return Match(hit, "same rule" if kind == "rule" else "same error", "high")
    suggest = None
    if kind == "error" and not inc.rule_id:  # the same error in another bot
        others = [k for k in every if k.bot != inc.bot and inc.bot not in (k.other_bots or []) and _same_error(
            k.exception_type, k.error_message, inc.exception_type, inc.error_message)]
        sf = shared_frame(_frames(inc), g["shared_code"])
        same_code = next((k for k in others if sf and k.shared_frame == sf), None)
        if same_code is not None and g["cross_bot"]:
            return Match(same_code, f"same error in shared code {sf}", "high")
        if same_code is not None or others:
            k = same_code or others[0]
            suggest = {"ki_id": k.id, "score": 1.0,
                       "why": f"the same error was grouped in bot {k.bot}" + (
                           "" if same_code is not None else " – but not in the same shared code")}
    if inc.source in SIMILAR_SOURCES and not inc.rule_id:
        vec = _vector(_probe(inc))
        best = max(((_cos(vec, k.vector), k) for k in mine if k.vector), default=(0.0, None), key=lambda t: t[0])
        if best[1] is not None and best[0] >= g["similar"]:
            return Match(best[1], f"similar wording {best[0]:.2f}", "medium")
        if best[1] is not None and best[0] >= g["suggest"] and suggest is None:
            suggest = {"ki_id": best[1].id, "score": round(best[0], 3), "why": "similar wording"}
    return Match(suggest=suggest)


def find_for(inc) -> KnownIssue | None:
    """The open (or recently resolved) known issue this incident belongs to, if any. Read-only."""
    return match(inc).ki


def _how(inc: Incident, ki: KnownIssue) -> tuple[str, str]:
    """How an already matched run belongs to the issue – without another embedding."""
    kind, key = _key(inc)
    if ki.match_kind == kind and ki.match_key == key:
        return ("same rule" if kind == "rule" else "same error"), "high"
    if ki.conditions:
        return "L2's match condition", "high"
    if inc.bot != ki.bot:
        return f"same error in shared code {ki.shared_frame or ''}".strip(), "high"
    if _same_error(ki.exception_type, ki.error_message, inc.exception_type, inc.error_message):
        return "same error", "high"
    return "similar wording", "medium"


def _aware(dt):
    from datetime import UTC

    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


REGRESSION_STATES = ("fix_released", "resolved", "closed_not_fixed", "regression")


def regression_info(jira_key: str, ki_id: int | None = None) -> dict:
    """The error came back after its ticket was closed: L2 is alerted and decides – the user raises nothing."""
    return {"id": ki_id or "", "jira_key": jira_key, "status": "Came back after the fix – L2 alerted", "workaround": "",
            "regression": True,
            "message": f"This problem came back after {jira_key} was closed. Genie L2 support has been alerted and "
                       f"will follow it up – you do not need to raise a ticket."}


def status_info(ki: KnownIssue | None) -> dict | None:
    """What GenieGuard shows: once L2 has confirmed the issue and a ticket exists – or, when the error comes back
    after the ticket was closed, that L2 has been alerted."""
    if ki is not None and ki.jira_key and ki.status in REGRESSION_STATES:
        info = regression_info(ki.jira_key, ki.id)
        info["workaround"] = ki.workaround
        return info
    if ki is not None and ki.jira_key and ki.status in TESTING:
        from genie_ai import ki_testing

        return ki_testing.status_info(ki)
    if ki is not None and ki.status == "confirmed" and not ki.jira_key:  # grouped automatically, no ticket yet
        with session_scope() as db:
            requested = bool(db.scalar(select(func.count(TicketRequest.id)).join(
                Incident, Incident.id == TicketRequest.incident_id).where(
                Incident.known_issue_id == ki.id, TicketRequest.status.in_(("pending", "failed")))))
        return {"id": ki.id, "jira_key": "", "status": "Known problem – ticket being raised" if requested else
                "Known problem", "workaround": ki.workaround, "requested": requested,
                "message": "Other users have hit this problem too. " + (
                    "A ticket is being raised for it – you will be added to it." if requested else
                    "Genie support can see all of them together.")}
    if ki is None or ki.status not in ("confirmed", "reruns_ok") or not ki.jira_key:
        return None
    return {"id": ki.id, "jira_key": ki.jira_key, "status": "L2 is working on it", "workaround": ki.workaround,
            "message": f"This is a known issue ({ki.jira_key}). Genie L2 support is already working on it – "
                       f"you do not need to raise a ticket."}


def apply_to_status(doc: dict, info: dict | None) -> dict:
    if not info:
        return doc
    doc["known_issue"] = info
    doc["answered_by"] = (f"Regression of {info['jira_key']} – L2 alerted" if info.get("regression") else
                          f"Fix in testing {info['jira_key']} – L2 alerted" if info.get("testing") else
                          f"Known issue (L2) – {info['jira_key']}" if info.get("jira_key") else
                          (f"{doc['answered_by']} · known problem KI-{info.get('id', '')}" if doc.get("answered_by")
                           else f"Known problem KI-{info.get('id', '')} (grouped automatically)"))
    doc["trace"] = [*doc.get("trace", []), f"matched known issue KI-{info.get('id', '')}".rstrip("-")]
    doc["message"] = (doc.get("message", "") + "\n\n" + info["message"]).strip()
    if info.get("workaround"):
        doc["user_steps"] = [info["workaround"], *doc.get("user_steps", [])][:5]
    t = dict(doc.get("ticket") or {})
    if not info.get("jira_key"):  # grouped, no ticket yet: Raise ticket raises the issue's one ticket
        t["known_issue"] = True
        if info.get("requested"):
            t.update(state="requested", action="none", recommended=False, auto_submit=False,
                     message="A ticket is being raised for this problem – you will be added to it.",
                     reason="another user already asked for a ticket")
        doc["ticket"] = t
        return doc
    t.update(key=info["jira_key"], known_issue=True, recommended=False, auto_submit=False,
             action="none" if info.get("regression") or info.get("testing") else "add_me",
             reason="came back after the ticket was closed – L2 alerted" if info.get("regression")
             else "failed while the fix is in testing – L2 alerted" if info.get("testing")
             else "known issue – L2 already has a ticket")
    if not (info.get("regression") or info.get("testing")):
        t.update(state="already_raised", message=f"Ticket already raised – {info['jira_key']}. Genie support is "
                                                 "working on it. You can ask to be added to it.")
    doc["ticket"] = t
    return doc


# ── attaching and proposing ───────────────────────────────────────────────────────────
def _stats(db, ki_id: int) -> dict:
    rows = db.execute(select(Incident.task, Run.user_id, Incident.created_at).join(Run, Run.run_id == Incident.run_id)
                      .where(Incident.known_issue_id == ki_id)).all()
    return {"runs": len(rows), "users": len({u for _, u, _ in rows if u}),
            "tasks": sorted({t for t, _, _ in rows if t})}


def attach(inc_id: int, ki_id: int, actor: str = "system", how: str = "", confidence: str = "") -> None:
    from genie_ai import ki_testing
    from genie_ai.notify import events

    regression = testing_fail = False
    fail_user = reverted = ""
    with session_scope() as db:
        inc = db.get(Incident, inc_id)
        ki = db.get(KnownIssue, ki_id)
        if inc is None or ki is None:
            return
        if ki.status in TESTING:  # the same error while L2's fix is in testing = the fix did not work for this run
            fail_user = db.scalar(select(Run.user_id).where(Run.run_id == inc.run_id)) or ""
            testing_fail = ki_testing.record_failure(db, ki, inc, fail_user)
        inc.known_issue_id = ki.id
        if not how:
            how, confidence = _how(inc, ki)
        inc.ki_match, inc.ki_suggest = how[:120], None
        if confidence == "medium" and not ki.needs_check:
            ki.needs_check = True  # joined by similar wording: L2 checks the grouping (the run is grouped already)
        if inc.bot and inc.bot != ki.bot and inc.bot not in (ki.other_bots or []):
            ki.other_bots = sorted({*(ki.other_bots or []), inc.bot})
            audit(db, actor, "known_issue.cross_bot", "known_issue", ki.id, bot=inc.bot, how=how)
        _apply_l1_verdict(inc, ki.l1_check)
        if ki.status in RERUNS_OK:  # the error is back before L2 closed it: back to where it was
            reverted = ki.status
            ki.status, ki.rerun_check = (ki.rerun_check or {}).get("from") or "proposed", None
            audit(db, actor, "known_issue.reruns_ok_reverted", "known_issue", ki.id, incident=inc_id, was=reverted)
        ki.last_seen = max(_aware(ki.last_seen), _aware(inc.created_at))
        if ki.status in ("fix_released", "resolved", "closed_not_fixed") and \
                _aware(inc.created_at) > _aware(ki.resolved_at or inc.created_at):
            # Same error after the fix: L2 decides (reopen the ticket or raise a new linked one) – users are not
            # told "known issue" until then.
            ki.status, ki.regression, regression = "regression", True, True
            audit(db, actor, "known_issue.regression", "known_issue", ki.id, incident=inc_id, jira_key=ki.jira_key)
        notify_user = ki.status == "confirmed" and bool(ki.jira_key)
        if ki.jira_key:  # the ticket's Users Affected / Log File Path(s) are refreshed by the worker
            jt = db.get(JiraTicket, ki.jira_key)
            if jt is not None:
                jt.desc_dirty = True
        # a user who asks for a ticket on a confirmed issue is added to it – no second ticket
        tr = db.scalar(select(TicketRequest).where(TicketRequest.incident_id == inc_id))
        if tr is not None and ki.jira_key and tr.status == "pending":
            tr.status, tr.jira_key, tr.handled_by = "linked", ki.jira_key, "known-issue"
    if regression:
        events.known_issue_regression(ki_id)
    if reverted:
        events.known_issue_reruns_reverted(ki_id)
    if testing_fail:
        events.known_issue_testing_failed(ki_id, fail_user)
        ki_testing._comment(ki_id, "failed")
    if notify_user:
        events.known_issue_matched(inc_id, ki_id)


def after_incident(inc_id: int, matched_id: int | None = None, force: bool = False, actor: str = "system") -> int | None:
    """Called once per new incident (and for a ticket request: force=True). Returns the known issue id, if any."""
    s = get_settings()
    if not s.known_issues_enabled:
        return None
    with session_scope() as db:
        inc = db.get(Incident, inc_id)
        if inc is None or not _eligible(inc):
            return None
        if inc.known_issue_id:
            return inc.known_issue_id
        db.expunge(inc)
    m = match(inc) if matched_id is None else Match()
    ki = m.ki
    removed = getattr(inc, "ki_removed_from", None)
    if removed and (matched_id or (ki.id if ki else None)) == removed:
        return None  # L2 took this run out of that issue: it is handled on its own
    if matched_id or ki:
        attach(inc_id, matched_id or ki.id, actor, m.how, m.confidence)
        maybe_auto_ticket(matched_id or ki.id)
        return matched_id or ki.id
    if m.suggest and m.suggest.get("ki_id") != removed:
        with session_scope() as db:
            db.get(Incident, inc_id).ki_suggest = m.suggest
    new = from_done_ticket(inc, actor) or _maybe_propose(inc, force, actor)
    if new:
        maybe_auto_ticket(new)
    return new


def grouping_checked(ki_id: int, actor: str) -> dict:
    with session_scope() as db:
        ki = _get(db, ki_id)
        ki.needs_check = False
        audit(db, actor, "known_issue.grouping_checked", "known_issue", ki_id)
    maybe_auto_ticket(ki_id)
    return get(ki_id)


def activate_proposed() -> int:
    """Once, after the upgrade: issues still waiting for L2's confirmation become active (grouped automatically);
    those grouped by similar wording are flagged for a check."""
    with session_scope() as db:
        if db.get(ControlSetting, "ki_auto_activated_v1") is not None:
            return 0
        n = 0
        for ki in db.scalars(select(KnownIssue).where(KnownIssue.status == "proposed")):
            similar = ki.match_kind == "similar"
            ki.status, ki.confirmed_by, ki.confirmed_at = "confirmed", "auto", utcnow()
            ki.confidence, ki.needs_check = ("medium" if similar else "high"), similar
            n += 1
        db.add(ControlSetting(key="ki_auto_activated_v1", value={"issues": n}, updated_by="system"))
        audit(db, "system", "known_issue.auto_activated", "known_issue", "all", issues=n)
    return n


def maybe_auto_ticket(ki_id: int) -> int | None:
    """A high-confidence bot defect raises its one Jira ticket at N users or M runs, even when nobody clicks Raise
    ticket (Known issues → Grouping settings). The request goes through the normal ticket flow."""
    g = grouping_settings()
    if not g["auto_ticket"]:
        return None
    with session_scope() as db:
        ki = db.get(KnownIssue, ki_id)
        if (ki is None or ki.status != "confirmed" or ki.jira_key or ki.needs_check or ki.confidence != "high"
                or ki.category in USER_SIDE):
            return None
        busy = db.scalar(select(func.count(TicketRequest.id)).join(Incident, Incident.id == TicketRequest.incident_id)
                         .where(Incident.known_issue_id == ki_id,
                                TicketRequest.status.in_(("pending", "failed", "raised", "linked"))))
        if busy:
            return None
        st = _stats(db, ki_id)
        if st["users"] < g["auto_ticket_users"] and st["runs"] < g["auto_ticket_runs"]:
            return None
        run_id = db.scalar(select(Incident.run_id).where(Incident.known_issue_id == ki_id)
                           .order_by(Incident.id.desc()))
        audit(db, "system", "known_issue.auto_ticket", "known_issue", ki_id, users=st["users"], runs=st["runs"])
    from genie_ai.intake.followup import create_ticket_request

    return create_ticket_request(run_id, source="auto", actor="known-issue") if run_id else None


def recent_done_ticket(bot: str, signature: str, before=None) -> JiraTicket | None:
    """A ticket raised for one incident with the same error, closed in Jira within the regression window."""
    s = get_settings()
    if not signature:
        return None
    since = utcnow() - timedelta(days=s.known_issue_regression_days)
    with session_scope() as db:
        q = (select(JiraTicket).where(JiraTicket.bot == bot, JiraTicket.signature == signature,
                                      JiraTicket.status_category == "done", JiraTicket.done_at >= since)
             .order_by(JiraTicket.done_at.desc()))
        for jt in db.scalars(q):
            if before is not None and _aware(jt.done_at) >= _aware(before):
                continue
            if db.scalar(select(KnownIssue.id).where(KnownIssue.jira_key == jt.key)):
                continue  # already followed as a known issue (matched above)
            db.expunge(jt)
            return jt
    return None


def from_done_ticket(inc: Incident, actor: str = "system") -> int | None:
    """The same error as a ticket that was closed: one known issue in "regression" around the old ticket, the old
    incidents and this one – L2 decides (reopen it, or a new ticket linked to it) and the Genie team is emailed once."""
    from genie_ai.notify import events

    jt = recent_done_ticket(inc.bot, inc.signature, before=inc.created_at)
    if jt is None:
        return None
    kind, key = _key(inc)
    fixed = (jt.resolution or "").strip().lower() in FIXED_RESOLUTIONS or not jt.resolution
    with session_scope() as db:
        old_ids = list(db.scalars(select(TicketRequest.incident_id).where(TicketRequest.jira_key == jt.key)))
        ki = KnownIssue(bot=inc.bot, match_kind=kind or "error", match_key=key,
                        title=((inc.decision or {}).get("title") or inc.exception_type or "Bot failure")[:255],
                        category=inc.category, exception_type=inc.exception_type[:255],
                        error_message=inc.error_message[:2000], vector=_vector(_probe(inc)), created_by=actor,
                        status="regression", regression=True, jira_key=jt.key, jira_resolution=jt.resolution[:100],
                        resolved_at=jt.done_at, first_seen=_aware(jt.created_at), last_seen=_aware(inc.created_at),
                        confirmed_by="system", confirmed_at=utcnow())
        db.add(ki)
        db.flush()
        for i in [*old_ids, inc.id]:
            row = db.get(Incident, i)
            if row is not None and not row.known_issue_id:
                row.known_issue_id = ki.id
        audit(db, actor, "known_issue.regression", "known_issue", ki.id, incident=inc.id, jira_key=jt.key,
              from_ticket=True, fixed=fixed)
        ki_id = ki.id
    events.known_issue_regression(ki_id)
    return ki_id


def repair_missed_regressions() -> int:
    """Once at start-up: incidents that came back after their ticket was closed but were treated as new failures."""
    s = get_settings()
    if not s.known_issues_enabled:
        return 0
    since = utcnow() - timedelta(days=s.known_issue_regression_days)
    with session_scope() as db:
        rows = list(db.scalars(select(Incident).where(Incident.known_issue_id.is_(None), Incident.created_at >= since,
                                                      Incident.dependency_incident_id.is_(None),
                                                      Incident.state.notin_(["RESOLVED", "CLOSED"]))
                               .order_by(Incident.created_at)))
        for r in rows:
            db.expunge(r)
    n = 0
    for inc in rows:
        with session_scope() as db:
            if db.get(Incident, inc.id).known_issue_id:
                continue
        kind, key = _key(inc)  # exact match only – no embedding calls at start-up
        with session_scope() as db:
            ki_id = db.scalar(select(KnownIssue.id).where(
                KnownIssue.bot == inc.bot, KnownIssue.match_kind == kind, KnownIssue.match_key == key,
                KnownIssue.status.in_(REGRESSION_STATES), KnownIssue.resolved_at < inc.created_at)) if key else None
        if ki_id:
            attach(inc.id, ki_id, "system")
            n += 1
        elif from_done_ticket(inc, "system"):
            n += 1
    return n


def _siblings(inc: Incident) -> list[tuple[Incident, str]]:
    """Recent incidents of the same bot with the same root cause that are not in a known issue yet."""
    s = get_settings()
    since = utcnow() - timedelta(days=s.known_issue_window_days)
    kind, key = _key(inc)
    g = grouping_settings()
    sf = shared_frame(_frames(inc), g["shared_code"]) if g["cross_bot"] and kind == "error" else ""
    with session_scope() as db:
        q = select(Incident, Run.user_id).join(Run, Run.run_id == Incident.run_id).where(
            Incident.known_issue_id.is_(None), Incident.created_at >= since,
            Incident.dependency_incident_id.is_(None), Run.origin != "replay", Incident.id != inc.id)
        rows = db.execute(q if sf else q.where(Incident.bot == inc.bot)).all()
        for i, _ in rows:
            db.expunge(i)
    out = [(i, u) for i, u in rows if i.bot == inc.bot and key and _key(i) == (kind, key)]
    if sf:  # the same error in the same shared code in another bot (high confidence)
        out += [(i, u) for i, u in rows if i.bot != inc.bot and i.ki_removed_from is None and _same_error(
            i.exception_type, i.error_message, inc.exception_type, inc.error_message)
            and shared_frame(_frames(i), g["shared_code"]) == sf]
    rows = [(i, u) for i, u in rows if i.bot == inc.bot]
    if not out and inc.source in SIMILAR_SOURCES and not inc.rule_id:
        vec = _vector(_probe(inc))
        if vec:
            for i, u in rows:
                if i.source in SIMILAR_SOURCES and not i.rule_id and _cos(vec, _vector(_probe(i))) >= s.known_issue_similarity:
                    out.append((i, u))
    return out


def _maybe_propose(inc: Incident, force: bool, actor: str) -> int | None:
    s = get_settings()
    kind, key = _key(inc)
    if not key and not force:
        return None
    sib = _siblings(inc)
    with session_scope() as db:
        run = db.get(Run, inc.run_id)
        me = run.user_id if run else ""
    runs = len(sib) + 1
    users = len({u for _, u in sib if u} | ({me} if me else set()))
    if inc.category in USER_SIDE:
        due = runs >= s.known_issue_user_side_min_runs or users >= s.known_issue_user_side_min_users
    else:
        due = runs >= s.known_issue_defect_min_runs or force
    if not due:
        return None
    similar = not any(_key(i) == (kind, key) or i.bot != inc.bot for i, _ in sib) and bool(sib)
    g = grouping_settings()
    sf = shared_frame(_frames(inc), g["shared_code"])
    others = sorted({i.bot for i, _ in sib if i.bot and i.bot != inc.bot})
    with session_scope() as db:  # active straight away – L2 no longer has to confirm; medium is flagged for a check
        ki = KnownIssue(bot=inc.bot, match_kind="similar" if similar else (kind or "error"), match_key=key,
                        title=((inc.decision or {}).get("title") or inc.exception_type or "Bot failure")[:255],
                        category=inc.category, exception_type=inc.exception_type[:255],
                        error_message=inc.error_message[:2000], vector=_vector(_probe(inc)), created_by=actor,
                        first_seen=min([_aware(inc.created_at)] + [_aware(i.created_at) for i, _ in sib]),
                        last_seen=_aware(inc.created_at), status="confirmed", confirmed_by="auto",
                        confirmed_at=utcnow(), confidence="medium" if similar else "high", needs_check=similar,
                        other_bots=others or None, shared_frame=sf or None)
        db.add(ki)
        db.flush()
        for i, _ in sib:
            row = db.get(Incident, i.id)
            row.known_issue_id, row.ki_suggest = ki.id, None
            row.ki_match = ("similar wording" if similar else
                            f"same error in shared code {sf}" if i.bot != inc.bot else
                            "same rule" if kind == "rule" else "same error")[:120]
        me_row = db.get(Incident, inc.id)
        me_row.known_issue_id, me_row.ki_suggest = ki.id, None
        me_row.ki_match = "first run of the issue"
        audit(db, actor, "known_issue.auto_grouped", "known_issue", ki.id, bot=inc.bot, runs=runs, users=users,
              kind=ki.match_kind, confidence=ki.confidence, other_bots=others)
        return ki.id


# ── L2 actions ────────────────────────────────────────────────────────────────────────
def _get(db, ki_id: int) -> KnownIssue:
    ki = db.get(KnownIssue, ki_id)
    if ki is None:
        raise KnownIssueError("Known issue not found")
    return ki


def confirm(ki_id: int, actor: str, *, raise_jira: bool = False, jira_key: str = "", workaround: str | None = None) -> dict:
    """L2 confirms the issue: raise ONE Jira ticket for it, or link a ticket L2 already has."""
    from genie_ai.integrations import jira
    from genie_ai.notify import events

    jira_key = jira_key.strip().upper()
    if jira_key and not jira.KEY_RE.match(jira_key):
        raise KnownIssueError(f"'{jira_key}' is not a Jira key")
    with session_scope() as db:
        ki = _get(db, ki_id)
        if workaround is not None:
            ki.workaround = get_masker().mask(workaround.strip()).text[:2000]
        if not (raise_jira or jira_key or ki.jira_key):
            raise KnownIssueError("Raise a Jira ticket or enter the key of an existing one")
    if raise_jira and not jira_key:
        jira_key = jira.create_known_issue_ticket(ki_id, actor)
    with session_scope() as db:
        ki = _get(db, ki_id)
        if jira_key:
            ki.jira_key = jira_key
            jira.track_ticket(db, jira_key, ki)
        ki.status, ki.regression = "confirmed", False
        ki.confirmed_by, ki.confirmed_at = actor, utcnow()
        ki.last_digest_at = ki.last_digest_at or utcnow()
        for tr in db.scalars(select(TicketRequest).join(Incident, Incident.id == TicketRequest.incident_id)
                             .where(Incident.known_issue_id == ki_id, TicketRequest.status == "pending")):
            tr.status, tr.jira_key, tr.handled_by = "linked", ki.jira_key, actor
        for inc in db.scalars(select(Incident).where(Incident.known_issue_id == ki_id,
                                                     Incident.state.in_(["DIAGNOSED", "AWAITING_RERUN", "FIX_FAILED", "TICKET_REQUESTED"]))):
            inc.state = "TICKET_RAISED"
        audit(db, actor, "known_issue.confirmed", "known_issue", ki_id, jira_key=ki.jira_key)
        inc_ids = list(db.scalars(select(Incident.id).where(Incident.known_issue_id == ki_id)))
    for i in inc_ids:  # everyone affected so far hears it is known and owned (once per user)
        events.known_issue_matched(i, ki_id)
    return get(ki_id)


def update(ki_id: int, actor: str, *, title: str | None = None, workaround: str | None = None,
           l2_note: str | None = None) -> dict:
    m = get_masker()
    with session_scope() as db:
        ki = _get(db, ki_id)
        if title is not None:
            ki.title = m.mask(title.strip()).text[:255] or ki.title
        if workaround is not None:
            ki.workaround = m.mask(workaround.strip()).text[:2000]
        if l2_note is not None:
            ki.l2_note = m.mask(l2_note.strip()).text[:2000]
        audit(db, actor, "known_issue.updated", "known_issue", ki_id)
    return get(ki_id)


def set_status(ki_id: int, status: str, actor: str) -> dict:
    if status not in ("dismissed", "resolved", "proposed", "confirmed"):
        raise KnownIssueError(f"unknown status '{status}'")
    with session_scope() as db:
        ki = _get(db, ki_id)
        if status == "confirmed" and not ki.jira_key:
            raise KnownIssueError("Confirm it with a Jira ticket first")
        ki.status = status
        if status == "resolved":
            ki.resolved_at = ki.fix_closed_at = utcnow()
        if status == "dismissed":  # not one issue after all: the incidents go back to being separate
            for inc in db.scalars(select(Incident).where(Incident.known_issue_id == ki_id)):
                inc.known_issue_id = None
        audit(db, actor, f"known_issue.{status}", "known_issue", ki_id)
    if status == "resolved":
        from genie_ai.notify import events

        events.known_issue_resolved(ki_id)
    return get(ki_id)


def merge(src_id: int, into_id: int, actor: str) -> dict:
    if src_id == into_id:
        raise KnownIssueError("Choose another known issue to merge into")
    with session_scope() as db:
        src, dst = _get(db, src_id), _get(db, into_id)
        if src.bot != dst.bot:
            raise KnownIssueError("Known issues of different bots are not merged")
        for inc in db.scalars(select(Incident).where(Incident.known_issue_id == src_id)):
            inc.known_issue_id = into_id
        dst.first_seen = min(_aware(dst.first_seen), _aware(src.first_seen))
        dst.last_seen = max(_aware(dst.last_seen), _aware(src.last_seen))
        src.status = "dismissed"
        src.l2_note = (src.l2_note + f"\nMerged into known issue {into_id}").strip()
        audit(db, actor, "known_issue.merged", "known_issue", src_id, into=into_id)
    return get(into_id)


def move_incident(inc_id: int, ki_id: int | None, actor: str, reason: str = "") -> dict:
    """L2 takes a run out of its known issue (different cause), optionally into another one.

    The run never joins the old issue again (not by a new grouping, not by "Group again"). Taken out with no new
    issue, it is handled on its own: it gets back its own L2 decision, and the old issue's Jira ticket is refreshed.
    """
    reason = (reason or "").strip()[:300]
    removed_from_key = ""
    with session_scope() as db:
        inc = db.get(Incident, inc_id)
        if inc is None:
            raise KnownIssueError("Incident not found")
        old = inc.known_issue_id
        if ki_id is not None:
            _get(db, ki_id)
            if ki_id == old:
                raise KnownIssueError("The incident is already in this known issue")
        if old is None and ki_id is None:
            raise KnownIssueError("The incident is not in a known issue")
        inc.known_issue_id = None
        if old is not None:
            inc.ki_removed_from = old
            okie = db.get(KnownIssue, old)
            if okie is not None and okie.jira_key:
                jt = db.get(JiraTicket, okie.jira_key)
                if jt is not None:
                    jt.desc_dirty = True  # Users Affected / Log File Path(s) without this run
                removed_from_key = okie.jira_key
            if not inc.reviewed_by:  # the group's verdict no longer applies – L2 decides this run on its own
                inc.review_verdict = ""
            tr = db.scalar(select(TicketRequest).where(TicketRequest.incident_id == inc_id))
            if tr is not None and tr.status == "linked" and tr.handled_by == "known-issue":
                tr.status, tr.jira_key, tr.handled_by = "pending", "", ""  # the user's ticket request is open again
        audit(db, actor, "known_issue.incident_removed" if ki_id is None else "known_issue.incident_moved",
              "incident", inc_id, old=old, new=ki_id, reason=reason)
    if removed_from_key:  # counts only: no employee number, no reason text typed by L2
        _jira_comment(removed_from_key, f"Genie AI Support – INC-{inc_id} was taken out of this ticket by L2 (different "
                      "cause). Users Affected and Log File Path(s) are updated without it.")
    if ki_id is not None:
        attach(inc_id, ki_id, actor)
    return {"incident_id": inc_id, "removed_from": old, "known_issue_id": ki_id}


def rebuild(actor: str) -> dict:
    """Group the incidents that are not in a known issue yet (e.g. after the first install). Oldest first."""
    with session_scope() as db:
        ids = list(db.scalars(select(Incident.id).join(Run, Run.run_id == Incident.run_id).where(
            Incident.known_issue_id.is_(None), Incident.ki_removed_from.is_(None), Run.origin != "replay")
            .order_by(Incident.id)))
    grouped = 0
    for i in ids:
        if after_incident(i, actor=actor):
            grouped += 1
    with session_scope() as db:
        n = db.scalar(select(func.count()).select_from(KnownIssue).where(KnownIssue.status.in_(OPEN)))
        audit(db, actor, "known_issue.rebuild", "known_issue", "", incidents=len(ids), grouped=grouped)
    return {"incidents_checked": len(ids), "grouped": grouped, "open_known_issues": n}


# ── Jira lifecycle ────────────────────────────────────────────────────────────────────
def on_ticket_created(inc_id: int, key: str, actor: str) -> None:
    """L2 created a ticket for an incident of a known issue that had none: it becomes the issue's ticket."""
    with session_scope() as db:
        inc = db.get(Incident, inc_id)
        ki = db.get(KnownIssue, inc.known_issue_id) if inc and inc.known_issue_id else None
        if ki is None or ki.jira_key:
            return
        ki.jira_key, ki.status = key, "confirmed"
        ki.confirmed_by, ki.confirmed_at = ki.confirmed_by or actor, ki.confirmed_at or utcnow()
        ki.last_digest_at = utcnow()
        audit(db, actor, "known_issue.confirmed", "known_issue", ki.id, jira_key=key, via="ticket request")


def on_jira_done(key: str, resolution: str = "", description: str = "") -> list[int]:
    """The known issue's ticket reached Done. Fixed → every open incident waits for its user's rerun and each user
    gets one email (L2's Resolution description, then "fixed, please rerun"). Won't Do / Duplicate … → L2 only."""
    from genie_ai.kb.description_sections import normalize_layout, split_sections
    from genie_ai.kb.preprocess import clean_jira_markup
    from genie_ai.notify import events

    fixed = resolution.strip().lower() in FIXED_RESOLUTIONS
    fix_text = split_sections(clean_jira_markup(normalize_layout(description or ""))).resolution if description else ""
    fix_text = get_masker().mask(fix_text).text[:2000] if fix_text else ""
    now = utcnow()
    with session_scope() as db:
        ids = list(db.scalars(select(KnownIssue.id).where(KnownIssue.jira_key == key,
                                                          KnownIssue.status.in_(["confirmed", "regression", "reruns_ok",
                                                                                 *TESTING]))))
        quiet = []  # after In Testing the users were already asked to rerun – no second "fixed" email
        for ki_id in ids:
            ki = db.get(KnownIssue, ki_id)
            was_testing = ki.status in TESTING
            ki.jira_resolution, ki.resolved_at, ki.regression = resolution[:100], now, False
            if fix_text:
                ki.fix_text = fix_text
            if was_testing:
                from genie_ai import ki_testing

                ki_testing.on_done(db, ki, fixed)
                if fixed:
                    quiet.append(ki_id)
            elif ki.status == "reruns_ok":  # every user had already rerun OK – nothing to wait for, no emails
                ki.status, ki.fix_closed_at = "resolved", now
                quiet.append(ki_id)
            elif fixed:
                ki.status = "fix_released"
                for inc in db.scalars(select(Incident).where(Incident.known_issue_id == ki_id,
                                                             Incident.state.notin_(["RESOLVED", "CLOSED"]))):
                    inc.state, inc.wait_from = "TICKET_RESOLVED", now
            else:
                ki.status = "closed_not_fixed"
            audit(db, "system", "known_issue.jira_done", "known_issue", ki_id, jira_key=key, resolution=resolution,
                  fixed=fixed, fix_text=bool(fix_text))
    if fixed:
        from genie_ai.intake.processor import update_status_for_known_issue

        for ki_id in ids:
            try:
                update_status_for_known_issue(ki_id, "done")
            except Exception as e:  # noqa: BLE001 – best effort
                log.warning("GenieGuard status not updated: %s", type(e).__name__)
    for ki_id in ids:
        if ki_id in quiet:
            continue
        if fixed:
            events.known_issue_resolved(ki_id, resolution)
        else:
            events.known_issue_not_fixed(ki_id, resolution)
    return ids


def on_jira_reopened(key: str) -> list[int]:
    """Someone moved the ticket back from Done in Jira: the known issue is open again (no user emails)."""
    with session_scope() as db:
        ids = list(db.scalars(select(KnownIssue.id).where(KnownIssue.jira_key == key,
                                                          KnownIssue.status.in_(AFTER_FIX + ("resolved",)))))
        for ki_id in ids:
            ki = db.get(KnownIssue, ki_id)
            ki.status, ki.regression, ki.fix_closed_at = "confirmed", False, None
            for inc in db.scalars(select(Incident).where(Incident.known_issue_id == ki_id,
                                                         Incident.state == "TICKET_RESOLVED")):
                inc.state, inc.wait_from = "TICKET_RAISED", None
            audit(db, "system", "known_issue.jira_reopened", "known_issue", ki_id, jira_key=key)
    return ids


def finalize(client=None) -> dict:
    """Fix released and every user has rerun (or 2 days passed) → resolved, with one counts-only Jira comment."""
    from genie_ai.intake import lifecycle

    lifecycle.expire_waiting()
    from genie_ai import ki_testing

    try:
        ki_testing.tick()
    except Exception as e:  # noqa: BLE001 – testing follow-up must never stop the worker
        log.error("known issue testing check failed: %s", type(e).__name__)
    try:
        check_all_reruns()
    except Exception as e:  # noqa: BLE001
        log.error("known issue rerun check failed: %s", type(e).__name__)
    s = get_settings()
    done = []
    with session_scope() as db:
        for ki in db.scalars(select(KnownIssue).where(KnownIssue.status == "fix_released")):
            states = [st for st in db.scalars(select(Incident.state).where(Incident.known_issue_id == ki.id))]
            if "TICKET_RESOLVED" in states:
                continue
            ki.status, ki.fix_closed_at = "resolved", utcnow()
            c = fix_counts(db, ki.id)
            audit(db, "system", "known_issue.fix_verified", "known_issue", ki.id, **c)
            done.append((ki.id, ki.jira_key, c))
    if s.jira_enabled and done:
        from genie_ai.connectors.jira import JiraClient

        for _ki_id, key, c in done:
            if not key:
                continue
            try:
                client = client or JiraClient()
                client.comment(key, f"Genie AI Support Service – fix check finished: {c['rerun_ok']} successful "
                                    f"reruns, {c['rerun_failed']} failed, {c['no_rerun']} users did not rerun "
                                    "within 2 days. (Counts only.)")
            except Exception as e:  # noqa: BLE001 – the comment is informational
                log.warning("fix-check comment on %s failed: %s", key, type(e).__name__)
    return {"verified": len(done)}


def fix_counts(db, ki_id: int) -> dict:
    rows = list(db.execute(select(Incident.state, Incident.outcome, Incident.wait_from)
                           .where(Incident.known_issue_id == ki_id)).all())
    after = [(st, o or {}) for st, o, w in rows if w]
    return {"waiting": sum(1 for st, _ in after if st == "TICKET_RESOLVED"),
            "rerun_ok": sum(1 for st, o in after if o.get("result") == "success"),
            "rerun_failed": sum(1 for st, o in after if o.get("result") == "failed"),
            "no_rerun": sum(1 for st, o in after if o.get("result") == "not_rerun")}


def _regression_counts(ki_id: int, since) -> str:
    with session_scope() as db:
        rows = db.execute(select(Run.user_id).join(Incident, Incident.run_id == Run.run_id)
                          .where(Incident.known_issue_id == ki_id,
                                 *( [Incident.created_at >= since] if since else []))).all()
    return f"{len(rows)} run(s), {len({u for (u,) in rows if u})} user(s) since it was closed"


def after_fix(ki_id: int, actor: str, *, action: str, jira_key: str = "") -> dict:
    """L2's decision on a regression (or a ticket closed as not fixed):
    reopen  – the same ticket is followed again (reopened in Jira when the connector can, else L2 does it there);
    new     – a new ticket that names the earlier one (or a key L2 raised by hand)."""
    from genie_ai.connectors.jira import JiraClient
    from genie_ai.integrations import jira
    from genie_ai.notify import events

    if action not in ("reopen", "new"):
        raise KnownIssueError(f"unknown action '{action}'")
    jira_key = jira_key.strip().upper()
    if jira_key and not jira.KEY_RE.match(jira_key):
        raise KnownIssueError(f"'{jira_key}' is not a Jira key")
    with session_scope() as db:
        ki = _get(db, ki_id)
        if ki.status not in AFTER_FIX + ("resolved",):
            raise KnownIssueError("Only a regression or a ticket closed in Jira can be reopened or replaced")
        old, since = ki.jira_key, ki.resolved_at
    s = get_settings()
    reopened_in_jira, jira_note = False, ""
    if action == "reopen":
        if not old:
            raise KnownIssueError("This known issue has no ticket to reopen")
        # Comment only – the service never changes a ticket's status. L2 moves it back to an open status in Jira.
        jira_note = f"Comment added to {old}. Move it back to an open status in Jira – the service never changes a ticket's status."
        if s.jira_enabled:
            try:
                JiraClient().comment(old, f"Genie Pulse: the same error came back after this ticket was closed "
                                          f"({_regression_counts(ki_id, since)}). L2 chose to reopen this ticket – "
                                          f"new runs are added here as a daily summary.")
            except Exception as e:  # noqa: BLE001 – the console still follows the ticket
                log.warning("commenting on %s failed: %s", old, type(e).__name__)
                jira_note = f"Could not comment on {old} ({type(e).__name__}) – reopen it in Jira and add a note by hand."
        else:
            jira_note = f"Jira integration is off – reopen {old} in Jira by hand."
        new_key = old
    else:
        new_key = jira_key or (jira.create_known_issue_ticket(ki_id, actor, regression_of=old) if s.jira_enabled else "")
        if not new_key:
            raise KnownIssueError("Jira integration is off – raise the ticket by hand and enter its key")
        if s.jira_enabled and old:
            try:
                client = JiraClient()
                link = getattr(client, "link", None)  # connector method (copy it into your own connectors/jira.py)
                if callable(link):
                    link(new_key, old)
                else:
                    jira_note = f"{new_key} names {old} in its description; add the Jira link by hand (connector has no link())."
            except Exception as e:  # noqa: BLE001 – the new ticket already names the old one
                log.warning("linking %s to %s failed: %s", new_key, old, type(e).__name__)
                jira_note = f"Could not link {new_key} to {old} ({type(e).__name__}) – the new ticket names it; link it by hand."
            for k, body in ((old, f"Genie Pulse: the error came back after this ticket was closed – followed up in "
                                  f"{new_key}."),
                            (new_key, f"Genie Pulse: regression of {old} – the same error came back after it was closed.")):
                try:
                    JiraClient().comment(k, body)
                except Exception as e:  # noqa: BLE001
                    log.warning("commenting on %s failed: %s", k, type(e).__name__)
    with session_scope() as db:
        ki = _get(db, ki_id)
        if new_key != old and old:
            ki.previous_keys = [*(ki.previous_keys or []), old]
        ki.jira_key = new_key
        jira.track_ticket(db, new_key, ki)
        # reopen: the ticket stays as Jira has it (Done) until L2 reopens it there; the sync follows known-issue
        # tickets whatever their age, so the reopen and the next Done are both seen.
        ki.status, ki.regression, ki.fix_closed_at = "confirmed", False, None
        ki.confirmed_by, ki.confirmed_at, ki.last_digest_at = actor, utcnow(), utcnow()
        for inc in db.scalars(select(Incident).where(Incident.known_issue_id == ki_id,
                                                     Incident.state.in_(["DIAGNOSED", "AWAITING_RERUN", "FIX_FAILED",
                                                                         "TICKET_REQUESTED", "TICKET_RESOLVED"]))):
            inc.state, inc.wait_from = "TICKET_RAISED", None
        for tr in db.scalars(select(TicketRequest).join(Incident, Incident.id == TicketRequest.incident_id)
                             .where(Incident.known_issue_id == ki_id, TicketRequest.status == "pending")):
            tr.status, tr.jira_key, tr.handled_by = "linked", new_key, actor
        audit(db, actor, f"known_issue.{'reopened' if action == 'reopen' else 'new_ticket'}", "known_issue", ki_id,
              jira_key=new_key, previous=old, reopened_in_jira=reopened_in_jira)
        # users who failed since the fix hear it is known again (users before the fix were already told)
        recent = list(db.scalars(select(Incident.id).where(Incident.known_issue_id == ki_id,
                                                           Incident.created_at >= since))) if since else []
    for i in recent:
        events.known_issue_matched(i, ki_id)
    out = get(ki_id)
    out["reopened_in_jira"] = reopened_in_jira
    out["jira_note"] = jira_note
    return out


def digest(client=None) -> dict:
    """New occurrences of confirmed issues → one summary comment per issue per period (not one per run)."""
    s = get_settings()
    out = {"comments": 0, "errors": 0}
    if not (s.known_issues_enabled and s.jira_enabled):
        return out
    due = utcnow() - timedelta(hours=s.known_issue_digest_hours)
    with session_scope() as db:
        kis = [(k.id, k.jira_key, k.last_digest_at, k.status) for k in db.scalars(select(KnownIssue).where(
            KnownIssue.status.in_(("confirmed", "regression")), KnownIssue.jira_key != ""))]
    for ki_id, key, last, ki_status in kis:
        if last and _aware(last) > due:
            continue
        with session_scope() as db:
            rows = db.execute(select(Incident.task, Run.user_id, Incident.run_id).join(Run, Run.run_id == Incident.run_id)
                              .where(Incident.known_issue_id == ki_id,
                                     Incident.created_at > (last or utcnow() - timedelta(days=36500)))).all()
            total = _stats(db, ki_id)
            since = (_aware(last) if last else None)
            clean = {u for u, o in db.execute(select(Run.user_id, Incident.outcome).join(Run, Run.run_id == Incident.run_id)
                                              .where(Incident.known_issue_id == ki_id))
                     if (o or {}).get("result") == "clean_run" and (o or {}).get("at")
                     and (since is None or datetime.fromisoformat(o["at"]) > since)}
        if not rows and not clean:
            continue
        users = len({u for _, u, _ in rows if u})
        tasks = sorted({t for t, _, _ in rows if t})
        parts = ["Genie AI Support Service – update on this known issue:"]
        if rows:
            parts.append(f"{len(rows)} more failed run(s) since the last update, {users} user(s)"
                         + (f", task(s): {', '.join(tasks)}" if tasks else "") + ".")
        if clean:
            parts.append(f"{len(clean)} affected user(s) have since run the task cleanly.")
        parts.append(f"Total so far: {total['runs']} runs, {total['users']} users. "
                     + ("This ticket is closed but the error came back – L2 is deciding whether to reopen it or raise "
                        "a new linked ticket. Affected users were told L2 has been alerted."
                        if ki_status == "regression" else
                        "Affected users were told this is a known issue and that L2 is working on it."))
        text = " ".join(parts)
        try:
            if client is None:
                from genie_ai.connectors.jira import JiraClient

                client = JiraClient()
            client.comment(key, text)
        except Exception as e:  # noqa: BLE001 – retried next period
            out["errors"] += 1
            log.warning("known-issue digest for %s failed: %s", key, type(e).__name__)
            continue
        with session_scope() as db:
            db.get(KnownIssue, ki_id).last_digest_at = utcnow()
        out["comments"] += 1
    return out


# ── read ──────────────────────────────────────────────────────────────────────────────
def _row(db, k: KnownIssue) -> dict:
    st = _stats(db, k.id)
    jt = db.get(JiraTicket, k.jira_key) if k.jira_key else None
    jira_status = ""
    if jt is not None:
        jira_status = jt.status or {"new": "Open", "indeterminate": "In progress", "done": "Done"}.get(jt.status_category, "")
        if jt.status_category == "done" and jt.resolution:
            jira_status += f" ({jt.resolution})"
    return {"id": k.id, "bot": k.bot, "title": k.title, "category": k.category, "status": k.status,
            "match_kind": k.match_kind, "exception_type": k.exception_type, "error_message": k.error_message,
            "jira_key": k.jira_key, "workaround": k.workaround, "l2_note": k.l2_note, "regression": k.regression,
            "first_seen": k.first_seen, "last_seen": k.last_seen, "confirmed_by": k.confirmed_by,
            "confirmed_at": k.confirmed_at, "resolved_at": k.resolved_at, "fix_text": k.fix_text or "",
            "jira_resolution": k.jira_resolution or "", "previous_keys": k.previous_keys or [],
            "fix_closed_at": k.fix_closed_at, "jira_status": jira_status,
            "jira_done": bool(jt is not None and jt.status_category == "done"),
            "l1_check": k.l1_check or None, "rerun_check": k.rerun_check or None,
            "confidence": k.confidence or ("" if k.confirmed_by == "auto" else "l2"), "needs_check": bool(k.needs_check),
            "auto": k.confirmed_by == "auto", "other_bots": k.other_bots or [], "shared_frame": k.shared_frame or "",
            **st}


def get(ki_id: int, show_users: bool = False) -> dict:
    """show_users: real employee numbers for L2 / managers; viewers get "User 1", "User 2"…"""
    with session_scope() as db:
        k = _get(db, ki_id)
        out = _row(db, k)
        rows = db.execute(select(Incident, Run.user_id, Run.origin, Run.source_key).join(Run, Run.run_id == Incident.run_id)
                          .where(Incident.known_issue_id == ki_id).order_by(Incident.id.desc()).limit(200)).all()
        labels: dict[str, str] = {}

        def who(u: str | None) -> str:
            if not u:
                return "unknown"
            return u if show_users else labels.setdefault(u, f"User {len(labels) + 1}")

        out["incidents"] = [{"id": i.id, "created_at": i.created_at, "task": i.task or "", "state": i.state,
                             "source": i.source, "title": (i.decision or {}).get("title", ""), "user": who(u),
                             "bot": i.bot, "how": i.ki_match or "",
                             # original log can be downloaded by L2 / managers (replays keep only the file name)
                             "log_available": bool(show_users and src and origin != "replay")}
                            for i, u, origin, src in rows]
        per_user: dict[str, dict] = {}
        rows = [(i, u) for i, u, _o, _s in rows]
        for i, u in rows:
            e = per_user.setdefault(who(u), {"user": who(u), "runs": 0, "last_seen": i.created_at, "tasks": set()})
            e["runs"] += 1
            e["last_seen"] = max(e["last_seen"], i.created_at)
            if i.task:
                e["tasks"].add(i.task)
        out["affected_users"] = sorted(({**e, "tasks": sorted(e["tasks"])} for e in per_user.values()),
                                       key=lambda e: -e["runs"])
        out["user_ids_shown"] = show_users
        per_task: dict[tuple[str, str], dict] = {}
        for i, u in rows:
            e = per_task.setdefault((i.bot or k.bot or "", i.task or ""), {"bot": i.bot or k.bot or "", "task": i.task or "",
                                    "runs": 0, "users": set(), "first": i.created_at, "last": i.created_at})
            e["runs"] += 1
            e["users"].add(who(u))
            e["first"], e["last"] = min(e["first"], i.created_at), max(e["last"], i.created_at)
        out["by_task"] = sorted(({**e, "user_count": len(e["users"]), "users": sorted(e["users"])} for e in per_task.values()),
                                key=lambda e: (-e["runs"], -e["user_count"]))
        out["grouping"] = grouping(k, [i for i, _ in rows])
        out["l1_answers"] = l1_answers([i for i, _ in rows])
        out["reruns"] = rerun_summary(db, ki_id)
        out["recovered"] = recovered_count(db, ki_id)
        out["suggest_rerun_workaround"] = (out["recovered"] >= RERUN_SUGGEST_MIN
                                           and RERUN_WORKAROUND not in (out.get("workaround") or ""))
        out["fix_check"] = fix_counts(db, ki_id)
        if k.testing:
            from genie_ai import ki_testing

            t = ki_testing.progress(db, k)
            if not show_users:  # viewers: no user IDs
                t["rows"] = [{**r, "user_id": f"User {n}"} for n, r in enumerate(t["rows"], 1)]
            out["testing"] = {**t, "active": k.status in TESTING}
        out["conditions"] = list(k.conditions or [])

        jt = db.get(JiraTicket, k.jira_key) if k.jira_key else None
        out["jira"] = {"status": jt.status, "assignee": bool(jt.assignee), "resolution": jt.resolution} if jt else None
        return out


def grouping(k: KnownIssue, incs: list[Incident]) -> dict:
    """Why these incidents are one known issue: the shared root cause, and the error texts grouped under it."""
    head = f"{k.exception_type}: {k.error_message}".strip(": ")[:300]
    reason = {
        "rule": f"Same known-error rule “{k.match_key}” in bot {k.bot} – whatever the task or user.",
        "error": f"Same error in bot {k.bot} – the same exception type and message, whatever the task or user.",
        "similar": f"Similar error wording in bot {k.bot} (masked error texts at least "
                   f"{grouping_settings()['similar']:.0%} alike), whatever the task or user.",
    }.get(k.match_kind, "Grouped by L2.")
    if k.other_bots:
        reason += (f" Also in bot(s) {', '.join(k.other_bots)}: the same error in the same shared code "
                   f"{k.shared_frame}." if k.shared_frame else f" Also in bot(s) {', '.join(k.other_bots)}.")
    variants: dict[tuple[str, str], int] = {}
    cats: dict[str, int] = {}
    for i in incs:
        key = (i.exception_type or "", (i.error_message or "")[:300])
        variants[key] = variants.get(key, 0) + 1
        cats[i.category] = cats.get(i.category, 0) + 1
    return {"kind": k.match_kind, "reason": reason, "common_error": head, "rule_id": k.match_key if k.match_kind == "rule" else "",
            "extra_conditions": len(k.conditions or []),
            "variants": [{"exception_type": e, "message": m, "runs": n}
                         for (e, m), n in sorted(variants.items(), key=lambda kv: -kv[1])][:10],
            "categories": cats, "tasks": len({i.task for i in incs if i.task})}


def listing(status: str = "", bot: str = "") -> list[dict]:
    with session_scope() as db:
        q = select(KnownIssue)
        if status == "open":  # not finished: L2 to act, or L2 working on it (a released fix waits for reruns)
            q = q.where(KnownIssue.status.in_(("proposed", "confirmed", "regression", "closed_not_fixed", *TESTING,
                                               *RERUNS_OK)))
        elif status == "needs_l2":
            q = q.where(KnownIssue.status.in_(("proposed", "regression", "closed_not_fixed", "testing_failed",
                                               "ready_to_close", *RERUNS_OK)))
        elif status == "testing":
            q = q.where(KnownIssue.status.in_(TESTING))
        elif status:
            q = q.where(KnownIssue.status == status)
        else:
            q = q.where(KnownIssue.status != "dismissed")
        if bot:
            q = q.where(KnownIssue.bot == bot)
        order = {"regression": 0, "testing_failed": 0, "closed_not_fixed": 1, "ready_to_close": 1, "l1_resolved": 1, "reruns_ok": 1, "proposed": 2,
                 "confirmed": 3, "in_testing": 3, "fix_released": 4, "resolved": 5, "dismissed": 6}
        rows = [_row(db, k) for k in db.scalars(q.order_by(KnownIssue.last_seen.desc()))]
    return sorted(rows, key=lambda r: (not r["regression"], order.get(r["status"], 9)))


# ── L2 check of the L1 answer, once for the whole group ─────────────────────────────────
L1_VERDICTS = ("correct", "wrong", "partial")


def _apply_l1_verdict(inc: Incident, check: dict | None) -> None:
    """Give an incident the group's verdict (feeds the POC accuracy figure). Never overrides a per-run review."""
    if not check or inc.review_verdict:
        return
    v = check.get("verdict")
    inc.review_verdict = "wrong" if v == "wrong" else "correct"
    inc.corrected_category = check.get("corrected_category", "") if v == "wrong" else ""
    inc.reviewed_by, inc.reviewed_at = check.get("by", ""), utcnow()
    inc.review_note = f"Known issue KI-{inc.known_issue_id}: L1 answer {v}"


def l1_answers(incs: list[Incident]) -> list[dict]:
    """The distinct L1 answers the grouped runs got, most common first."""
    groups: dict[tuple, dict] = {}
    for i in incs:
        d = i.decision or {}
        steps = list(d.get("answer_steps") or d.get("user_steps") or [])  # the general answer, not the ticket wording
        key = (i.category, d.get("title", ""), tuple(steps))
        g = groups.setdefault(key, {"category": i.category, "source": i.source, "title": d.get("title", ""),
                                    "message": d.get("message", ""), "user_steps": steps,
                                    "rerun_safe": bool(d.get("rerun_safe")), "runs": 0, "incident_id": i.id,
                                    "signatures": set(), "reviewed": {"correct": 0, "wrong": 0}})
        g["runs"] += 1
        if i.signature:
            g["signatures"].add(i.signature)
        if i.review_verdict in ("correct", "wrong"):
            g["reviewed"][i.review_verdict] += 1
    out = sorted(groups.values(), key=lambda g: -g["runs"])
    for g in out:
        g["signatures"] = sorted(g["signatures"])
    return out[:10]


def check_l1(ki_id: int, actor: str, *, verdict: str, corrected_category: str = "", steps: list[str] | None = None,
             note: str = "", approve: bool = False, overwrite: bool = False) -> None:
    """L2 judges the L1 answer once for every run in the known issue.

    correct – all runs marked correct; approve = the most common answer becomes the verified answer for the
              group's error signature(s), so new runs get it straight away.
    wrong   – all runs marked wrong with the right category; the corrected steps become the workaround users see,
              and (approve) the verified answer.
    partial – the answer stands (counted correct) but the steps are added to the workaround.
    """
    from genie_ai.masking.masker import LeakGate
    from genie_ai.triage.knowledge import CATEGORIES

    if verdict not in L1_VERDICTS:
        raise KnownIssueError("Choose correct, wrong or partly right")
    if verdict == "wrong" and corrected_category not in CATEGORIES:
        raise KnownIssueError("Choose the correct category")
    m = get_masker()
    steps = [m.mask(x.strip()).text[:300] for x in (steps or []) if x and x.strip()][:5]
    note = m.mask(note.strip()).text[:1000]
    if verdict in ("wrong", "partial") and not steps:
        raise KnownIssueError("Type the corrected steps users should follow")
    if LeakGate().scan(" ".join([*steps, note])):
        raise KnownIssueError("The text still contains personal data – remove it")
    approved: list[str] = []
    with session_scope() as db:
        ki = _get(db, ki_id)
        incs = list(db.scalars(select(Incident).where(Incident.known_issue_id == ki_id)))
        if not incs:
            raise KnownIssueError("This known issue has no runs yet")
        top = l1_answers(incs)[0]
        ki.l1_check = {"verdict": verdict, "corrected_category": corrected_category if verdict == "wrong" else "",
                       "steps": steps, "note": note, "by": actor, "at": utcnow().isoformat(),
                       "answer_checked": {"category": top["category"], "title": top["title"], "source": top["source"]}}
        if steps:
            ki.workaround = "\n".join(steps)[:2000]
        if verdict == "wrong":
            ki.category = corrected_category
        for inc in incs:
            if overwrite:
                inc.review_verdict = ""
            _apply_l1_verdict(inc, ki.l1_check)
        if approve:
            answer = {"category": corrected_category if verdict == "wrong" else top["category"],
                      "title": (top["title"] if verdict != "wrong" else ki.title)[:200],
                      "message": (note or top["message"] or ki.title)[:800],
                      "user_steps": (steps if verdict == "wrong" else [*steps, *top["user_steps"]])[:5],
                      "rerun_safe": top["rerun_safe"] and verdict != "wrong", "technical_summary": ""}
            sigs = sorted({i.signature for i in incs if i.signature})
            for sig in sigs:
                va = db.get(VerifiedAnswer, sig) or VerifiedAnswer(signature=sig, approved_by=actor)
                if va.answer != answer:  # a changed answer has to prove itself again
                    va.proven_count, va.failed_count = 0, 0
                va.bot, va.answer, va.approved_by, va.approved_at, va.enabled = ki.bot, answer, actor, utcnow(), True
                db.add(va)
            approved = sigs
            ki.l1_check = {**ki.l1_check, "approved": approved}
        audit(db, actor, "known_issue.l1_checked", "known_issue", ki_id, verdict=verdict,
              corrected=corrected_category, runs=len(incs), approved=len(approved))


# ── every affected user reran OK → L2 closes (no ticket yet: close or raise one for the record) ──
OK_RESULTS = ("success", "clean_run")


def rerun_summary(db, ki_id: int) -> dict:
    """Per user and task: did the latest rerun after the failure(s) pass? Replays never count."""
    rows = db.execute(select(Incident, Run.user_id).join(Run, Run.run_id == Incident.run_id)
                      .where(Incident.known_issue_id == ki_id, Run.origin != "replay")).all()
    pairs: dict[tuple, list[Incident]] = {}
    for i, u in rows:
        pairs.setdefault((u or "", i.task or ""), []).append(i)
    ok = failed = pending = 0
    for incs in pairs.values():
        done = [(str((i.outcome or {}).get("at", "")), (i.outcome or {}).get("result")) for i in incs
                if (i.outcome or {}).get("result")]
        if not done:
            pending += 1
            continue
        at, result = max(done)
        later = [i for i in incs if not (i.outcome or {}).get("result") and _aware(i.created_at).isoformat() > at]
        if later:
            pending += 1  # failed again after the last rerun
        elif result in OK_RESULTS:
            ok += 1
        else:
            failed += 1
    return {"pairs": len(pairs), "ok": ok, "failed": failed, "pending": pending, "runs": len(rows),
            "users": len({u for u, _t in pairs}), "tasks": len({t for _u, t in pairs if t}),
            "all_ok": bool(pairs) and ok == len(pairs)}


def check_reruns_for_incident(inc_id: int) -> None:
    with session_scope() as db:
        ki_id = db.scalar(select(Incident.known_issue_id).where(Incident.id == inc_id))
    if ki_id:
        check_reruns(ki_id)
    else:
        single_rerun_ok(inc_id)


def single_rerun_ok(inc_id: int) -> bool:
    """An incident outside any known issue reran OK after the L1 resolution: a pending ticket request is no longer
    needed, an open ticket can be moved to Done (one counts-only comment), and Prod Support gets ONE email."""
    from genie_ai.db import TicketRequest
    from genie_ai.notify import events

    with session_scope() as db:
        inc = db.get(Incident, inc_id)
        if inc is None or inc.known_issue_id:
            return False
        out = dict(inc.outcome or {})
        if out.get("result") not in OK_RESULTS or out.get("team_told"):
            return False
        run = db.get(Run, inc.run_id)
        if run is None or run.origin == "replay":
            return False
        tr = db.scalar(select(TicketRequest).where(TicketRequest.incident_id == inc_id))
        case, key = "none", ""
        if tr is not None and tr.jira_key:
            case, key = "jira", tr.jira_key
            last = db.scalar(select(func.max(Incident.created_at)).where(
                Incident.bot == inc.bot, Incident.signature == inc.signature)) if inc.signature else inc.created_at
            if not _quiet_since(last):
                return False  # recovered while the ticket is open: tell L2 only after the quiet period
        elif tr is not None and tr.status in ("pending", "failed"):
            case = "request"
            tr.status, tr.handled_by = "not_needed", "rerun-ok"
            if inc.state == "TICKET_REQUESTED":
                inc.state = "RESOLVED"
        inc.outcome = {**out, "team_told": True}
        audit(db, "system", "incident.rerun_ok", "incident", inc_id, case=case, jira_key=key)
    events.incident_rerun_ok(inc_id, case)
    if key and get_settings().jira_enabled:
        try:
            from genie_ai.connectors.jira import JiraClient

            JiraClient().comment(key, f"Genie Pulse – the user ran the task successfully without a fix being released "
                                      f"(INC-{inc_id}) and there has been no new failure since. This looks intermittent. "
                                      "Please review: close it as intermittent or keep it open. (Counts only.)")
        except Exception as e:  # noqa: BLE001 – the comment is informational
            log.warning("rerun-ok comment on %s failed: %s", key, type(e).__name__)
    return True


def check_all_reruns() -> int:
    from genie_ai.intake.lifecycle import RECOVERED

    with session_scope() as db:
        ids = list(db.scalars(select(KnownIssue.id).where(KnownIssue.status.in_(("proposed", "confirmed")))))
        singles = [i.id for i in db.scalars(select(Incident).where(
            Incident.known_issue_id.is_(None), Incident.closed_reason == RECOVERED))
            if not (i.outcome or {}).get("team_told")]
    return sum(1 for i in ids if check_reruns(i)) + sum(1 for i in singles if single_rerun_ok(i))


def _quiet_since(last: datetime | None) -> bool:
    """No new failure for QUIET_BUSINESS_DAYS business days after `last`."""
    from genie_ai.intake.lifecycle import QUIET_BUSINESS_DAYS
    from genie_ai.sla import add_business_days

    return last is None or utcnow() >= add_business_days(_aware(last), QUIET_BUSINESS_DAYS)


def user_on_ticket(user_id: str, key: str, exclude_run: str = "") -> bool:
    """The user is already on this open ticket: they raised it, were added to it, or an earlier run of theirs is
    grouped in the known issue that owns it."""
    from genie_ai.db import TicketRequest

    with session_scope() as db:
        q = (select(TicketRequest.id).join(Incident, Incident.id == TicketRequest.incident_id)
             .join(Run, Run.run_id == Incident.run_id)
             .where(TicketRequest.jira_key == key, Run.user_id == user_id, Run.run_id != exclude_run))
        if db.scalar(q.limit(1)):
            return True
        ki_id = db.scalar(select(KnownIssue.id).where(KnownIssue.jira_key == key))
        if ki_id is None:
            return False
        return bool(db.scalar(select(Incident.id).join(Run, Run.run_id == Incident.run_id)
                              .where(Incident.known_issue_id == ki_id, Run.user_id == user_id,
                                     Run.run_id != exclude_run).limit(1)))


def recovered_count(db, ki_id: int) -> int:
    from genie_ai.intake.lifecycle import RECOVERED

    return len(list(db.scalars(select(Incident.id).where(Incident.known_issue_id == ki_id,
                                                         Incident.closed_reason == RECOVERED))))


RERUN_WORKAROUND = "Run the task once more – this problem often clears on a second run."
RERUN_SUGGEST_MIN = 3


def check_reruns(ki_id: int) -> bool:
    """proposed (no ticket): every affected user's rerun passed → L2 decides at once.
    confirmed (ticket open, not In Testing): every affected user recovered without a fix AND no new failure for
    QUIET_BUSINESS_DAYS → "looks intermittent" for L2. Tells the team once and adds one counts-only Jira comment.
    Never changes a Jira status."""
    from genie_ai.notify import events

    with session_scope() as db:
        ki = db.get(KnownIssue, ki_id)
        if ki is None or ki.status not in ("proposed", "confirmed"):
            return False
        r = rerun_summary(db, ki_id)
        if not r["all_ok"]:
            return False
        rc0 = ki.rerun_check or {}
        last = db.scalar(select(func.max(Incident.created_at)).where(Incident.known_issue_id == ki_id))
        intermittent = bool(ki.jira_key)
        if intermittent:
            kept = rc0.get("kept_open_at")
            if kept and (last is None or _aware(last).isoformat() <= kept):
                return False  # L2 chose "keep open" and nothing failed since
            if not _quiet_since(last):
                return False  # recovered, but wait for the quiet period before calling it intermittent
        before = ki.status
        ki.status = "reruns_ok" if ki.jira_key else "l1_resolved"
        from genie_ai.db import TicketRequest

        for tr in db.scalars(select(TicketRequest).join(Incident, Incident.id == TicketRequest.incident_id)
                             .where(Incident.known_issue_id == ki_id, TicketRequest.status.in_(("pending", "failed")))):
            tr.status, tr.handled_by = "not_needed", "rerun-ok"  # every user reran OK – L2 decides on the issue
            inc = db.get(Incident, tr.incident_id)
            if inc.state == "TICKET_REQUESTED":
                inc.state = "RESOLVED"
        ki.rerun_check = {"from": before, "at": utcnow().isoformat(), "users": r["users"], "runs": r["runs"],
                          "tasks": r["tasks"], "intermittent": intermittent}
        key = ki.jira_key
        audit(db, "system", "known_issue.reruns_ok", "known_issue", ki_id, **{k: r[k] for k in ("users", "runs", "tasks")})
    events.known_issue_reruns_ok(ki_id)
    if key:
        _rerun_comment(key, r, intermittent=True)
    return True


def _jira_comment(key: str, text: str) -> None:
    if not get_settings().jira_enabled:
        return
    try:
        from genie_ai.connectors.jira import JiraClient

        JiraClient().comment(key, text)
    except Exception as e:  # noqa: BLE001 – the comment is informational
        log.warning("comment on %s failed: %s", key, type(e).__name__)


def _rerun_comment(key: str, r: dict, intermittent: bool = False) -> None:
    if not get_settings().jira_enabled:
        return
    try:
        from genie_ai.connectors.jira import JiraClient
        from genie_ai.intake.lifecycle import QUIET_BUSINESS_DAYS

        JiraClient().comment(key, (
            f"Genie Pulse – every affected user has run the task successfully without a fix being released "
            f"({r['users']} user(s), {r['tasks']} task(s), {r['runs']} failed run(s) before), and there has been no new "
            f"failure for {QUIET_BUSINESS_DAYS} business days. This looks intermittent. Please review: close it as "
            "intermittent or keep it open. (Counts only.)") if intermittent else (
            f"Genie Pulse – every affected user has rerun the task successfully "
            f"({r['users']} user(s), {r['tasks']} task(s), {r['runs']} failed run(s) before). "
            "Please review and move the ticket to Done. (Counts only.)"))
    except Exception as e:  # noqa: BLE001 – the comment is informational
        log.warning("reruns-ok comment on %s failed: %s", key, type(e).__name__)


def close_after_reruns(ki_id: int, actor: str, action: str) -> None:
    """L2's choice for an issue every user reran OK: close it (no ticket) or raise a Jira ticket for the record."""
    from genie_ai.integrations import jira

    if action in ("intermittent", "keep"):
        return _intermittent_decision(ki_id, actor, action)
    if action not in ("close", "jira"):
        raise KnownIssueError("Choose close or jira")
    with session_scope() as db:
        ki = _get(db, ki_id)
        if ki.status not in RERUNS_OK:
            raise KnownIssueError("Only for a known issue whose users all reran OK")
        if action == "jira" and ki.jira_key:
            raise KnownIssueError(f"{ki.jira_key} already exists – close it in Jira")
    with session_scope() as db:
        r0 = rerun_summary(db, ki_id)
    key = jira.create_known_issue_ticket(ki_id, actor, record=r0) if action == "jira" else ""
    with session_scope() as db:
        ki = _get(db, ki_id)
        if not ki.l1_check:  # every user reran OK after the L1 resolution – the answer was right
            ki.l1_check = {"verdict": "correct", "corrected_category": "", "steps": [], "by": actor,
                           "at": utcnow().isoformat(), "note": "All affected users reran OK after the L1 resolution"}
        for inc in db.scalars(select(Incident).where(Incident.known_issue_id == ki_id)):
            _apply_l1_verdict(inc, ki.l1_check)
        if action == "close":
            ki.status, ki.resolved_at, ki.fix_closed_at = "resolved", utcnow(), utcnow()
            for inc in db.scalars(select(Incident).where(Incident.known_issue_id == ki_id,
                                                         Incident.state.notin_(["RESOLVED", "CLOSED"]))):
                inc.state, inc.closed_reason, inc.closed_at = "CLOSED", "Resolved by L1 resolution – all reruns OK", utcnow()
        else:
            ki.jira_key, ki.status = key, "reruns_ok"
            ki.confirmed_by, ki.confirmed_at = actor, utcnow()
            ki.rerun_check = {**(ki.rerun_check or {}), "from": "confirmed"}
            jira.track_ticket(db, key, ki)
            for inc in db.scalars(select(Incident).where(Incident.known_issue_id == ki_id,
                                                         Incident.state.in_(["DIAGNOSED", "AWAITING_RERUN",
                                                                             "TICKET_REQUESTED"]))):
                inc.state = "TICKET_RAISED"
        r = rerun_summary(db, ki_id)
        audit(db, actor, f"known_issue.reruns_ok_{action}", "known_issue", ki_id, jira_key=key)
    if key:
        _rerun_comment(key, r)


def _intermittent_decision(ki_id: int, actor: str, action: str) -> None:
    """Open ticket, every user recovered without a fix: L2 closes it as intermittent (a comment – L2 moves the ticket
    in Jira) or keeps it open (no new suggestion until it fails again)."""
    with session_scope() as db:
        ki = _get(db, ki_id)
        if ki.status != "reruns_ok" or not (ki.rerun_check or {}).get("intermittent") or not ki.jira_key:
            raise KnownIssueError("Only for an open ticket whose affected users all recovered without a fix")
        key, now = ki.jira_key, utcnow().isoformat()
        if action == "keep":
            ki.status = "confirmed"
            ki.rerun_check = {**(ki.rerun_check or {}), "kept_open_at": now, "kept_by": actor}
        else:
            ki.rerun_check = {**(ki.rerun_check or {}), "l2": "intermittent", "l2_by": actor, "l2_at": now}
        audit(db, actor, f"known_issue.intermittent_{action}", "known_issue", ki_id, jira_key=key)
    _jira_comment(key, "Genie Pulse – L2 closed this as intermittent: every affected user ran the task successfully "
                       "without a fix. Please move the ticket to Done in Jira." if action == "intermittent" else
                       "Genie Pulse – L2 keeps this ticket open although every affected user recovered. "
                       "Genie Pulse will tell L2 again only if the problem comes back.")


def add_rerun_workaround(ki_id: int, actor: str) -> dict:
    """L2 approves the suggestion: users who hit this issue are told to run the task once more."""
    with session_scope() as db:
        ki = _get(db, ki_id)
        if RERUN_WORKAROUND not in (ki.workaround or ""):
            ki.workaround = (RERUN_WORKAROUND + ("\n" + ki.workaround if ki.workaround else ""))[:2000]
        audit(db, actor, "known_issue.rerun_workaround", "known_issue", ki_id)
    return get(ki_id)
