"""Triage engine – TECHNICAL_WORKFLOW §4 decision order. The first confident answer wins.

  1. dependency  – OPEN outage of a system this bot uses, dependency evidence in the log, or many users at once
  2. verified    – Prod Support-approved answer for this error signature          (0 tokens)
  3. rule        – known-error rule                                               (0 tokens)
  4. history     – very similar past ticket (≥ high threshold) with a clear category (≈ 50 embedding tokens)
  5. ai          – one masked GPT call with similar tickets as context            (≈ 1.5–3k tokens)
  6. none        – UNKNOWN → ticket for L2

The AI only advises: an AI answer never triggers an automatic rerun or ticket on its own.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import timedelta

from sqlalchemy import select

from genie_ai.config import Settings
from genie_ai.db import (
    DEMO_RESET_REASON,
    SIM_CLEARED_REASON,
    DependencyIncident,
    Incident,
    Run,
    TokenUsage,
    VerifiedAnswer,
    session_scope,
    utcnow,
)
from genie_ai.masking.masker import LeakBlocked
from genie_ai.triage.knowledge import CATEGORIES, Dependency, Knowledge, Rule
from genie_ai.triage.llm import BudgetExceeded, LlmClient

DEFAULT_TEXT = {
    "EXTERNAL_DEPENDENCY": ("A system the bot uses is not available",
                            "The bot stopped because a system it uses is not working right now. "
                            "This is not a problem with the bot or your PC."),
    "ENVIRONMENT": ("Something on your PC stopped the bot",
                    "Something on your PC stopped the bot, for example a pop-up or a file left open."),
    "ACCESS": ("Your login or access was not accepted",
               "The application did not accept the login, or a permission is missing."),
    "DATA": ("There is a problem with the input", "The bot found a problem in the input file or its values."),
    "BOT_DEFECT": ("The bot needs a fix", "The bot ran into a problem it cannot handle by itself."),
    "UNKNOWN": ("We could not find the cause", "The bot stopped and we could not find the cause automatically."),
}
def outage_message(dep, di=None) -> str:
    """What users are told while a system is down. Most specific wins: what L2 / the outage contact wrote when declaring
    it → the system's own text → the default. The ETA is added when there is one, and changes reach users who already
    failed (processor.update_status_for_outage)."""
    message = (getattr(di, "user_message", "") or getattr(dep, "user_message", "")
               or (f"The bot stopped because {dep.name} is not working at the moment. This is not a problem with "
                   f"the bot or your PC. {dep.owner_team or 'The owning team'} is informed."))
    eta = getattr(di, "eta", None)
    return message + (f" Expected back: {eta}." if eta else "")


# plain steps per category – used when an answer's own wording is too technical for a Business Ops user
DEFAULT_STEPS = {
    "EXTERNAL_DEPENDENCY": ["Wait about 15 minutes", "Rerun the task"],
    "ENVIRONMENT": ["Close any pop-ups and the files this task uses", "Rerun the task and leave the PC alone while it runs"],
    "ACCESS": ["Check you can log in to the application yourself", "Reset your password or ask for access if needed",
               "Rerun the task"],
    "DATA": ["Check the input file for missing or wrong values", "Fix the file and rerun the task"],
    "BOT_DEFECT": ["Nothing to do on your side – the bot needs a fix from Genie support",
                   "Don't run this task again until you get the email saying it is fixed"],
    "UNKNOWN": ["Nothing to do on your side – Genie support needs to find the cause"],
}
# a declared / detected outage: the user waits for the "back" email (they are told when it ends)
OUTAGE_STEPS = ["Nothing to do – Genie support already knows this system is down",
                "Don't run this task again until you get the email saying the system is back"]
TICKET_CATEGORIES = {"BOT_DEFECT", "UNKNOWN"}
log = logging.getLogger(__name__)


LEAK_NOTE = "leak gate blocked the AI call"


def rank_by_task(hits: list[dict], bot: str, task: str, boost: float) -> list[dict]:
    """Past tickets whose summary names this run's task (or, less so, its bot) come first.

    The Jira summaries usually carry the parent bot and the task name ("IM – DMDS Bond Set-up: …"). The score shown
    stays the real similarity; only the order changes, by at most `boost`.
    """
    def hint(h: dict) -> str:
        text = (h.get("summary") or "").lower()
        if task and task.lower() in text:
            return "task"
        if bot and re.search(rf"\b{re.escape(bot.lower())}\b", text):
            return "bot"
        return ""

    for h in hits:
        h["match"] = hint(h)
    weight = {"task": boost, "bot": boost / 3, "": 0.0}
    return sorted(hits, key=lambda h: h["score"] + weight[h["match"]], reverse=True)


class KbUnavailable(RuntimeError):
    """The knowledge-base index is not loaded; the message says why (shown on the incident)."""


@dataclass
class TriageInput:
    run_id: str
    bot: str
    task: str = ""
    bot_version: str = ""
    mode: str = "attended"
    failure_type: str = ""
    parent_run_id: str | None = None
    user_id: str = ""
    write_step_reached: bool = False
    last_step: str = ""  # masked
    signature: str = ""
    exception_type: str = ""
    message: str = ""  # masked, normalised
    error_text: str = ""  # masked error record incl. stack trace
    frames: list[str] = field(default_factory=list)
    breadcrumbs: list[str] = field(default_factory=list)
    other_errors: list[dict] = field(default_factory=list)
    affected_items: list[str] = field(default_factory=list)
    occurrences: int = 0
    simulated: bool = False  # GenieGuard simulator run (DEV/UAT demo): never mixed with real runs
    raw_error_text: str = ""  # UNMASKED – only for dependency evidence, never stored or sent


@dataclass
class Decision:
    category: str
    source: str
    title: str
    message: str
    user_steps: list[str] = field(default_factory=list)
    verified: bool = False
    confidence: float = 1.0
    rule_id: str = ""
    owner: str = ""
    dependency: Dependency | None = None
    dependency_incident_id: int | None = None
    known_issue_id: int | None = None
    rerun_safe: bool = False
    technical_summary: str = ""
    similar: list[dict] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    notes: list[str] = field(default_factory=list)
    rerun: dict = field(default_factory=dict)
    ticket: dict = field(default_factory=dict)
    # why the earlier steps did not answer (shown as "Answered by … because …")
    trace: list[str] = field(default_factory=list)
    access: dict = field(default_factory=dict)  # {"needed": "..."} – the user may request access instead of a ticket
    kb_key: str = ""  # Jira key of the past ticket that answered (source "kb") or was given to the AI as context


class TriageEngine:
    def __init__(self, settings: Settings, knowledge: Knowledge, llm: LlmClient | None = None, searcher=None):
        self.s = settings
        self.k = knowledge
        self.llm = llm or LlmClient(settings)
        self.searcher = searcher  # callable(text, top_k) -> list[dict] | None
        self.side_effects = True  # False for replays: never open outage records

    # ── public ───────────────────────────────────────────────────────────────────────
    def triage(self, inp: TriageInput) -> Decision:
        rule = self.k.match_rule(exception_type=inp.exception_type, message=inp.message,
                                 text=inp.error_text or inp.message, failure_type=inp.failure_type, bot=inp.bot,
                                 task=inp.task)
        trace: list[str] = []
        d = self._dependency(inp, rule)
        if d is None:
            trace.append("no outage of a system this task uses")
            d = self._known_issue(inp)
        if d is None:
            trace.append("no known issue condition matched")
            d = self._verified(inp)
        if d is None:
            trace.append("no L2-approved answer for this exact error")
            d = self._rule(rule, bot=inp.bot, task=inp.task or "")
        if d is None:
            trace.append("no known-error rule matched")
            d = self._history_or_ai(inp, trace)
        d.trace = trace + d.trace
        self._plain(d, rule)
        self._decide_rerun(inp, d)
        self._decide_ticket(inp, d)
        return d

    # ── business-friendly wording (free check, no AI) ─────────────────────────────────────
    def _plain(self, d: Decision, rule: Rule | None) -> None:
        """Users are Business Ops, not IT. AI, KB and known-issue wording that fails the check is replaced by the
        plain text of the error type; L2's own rule / outage texts are only flagged for L2 to fix."""
        from genie_ai import plain_language

        ai = d.source in ("ai", "ai_reuse")
        if ai:  # the AI never decides what the user has to do about things the service already does
            msg, steps, n = plain_language.strip_asks(d.message, d.user_steps)
            if n:
                d.message = msg or DEFAULT_TEXT.get(d.category, DEFAULT_TEXT["UNKNOWN"])[1]
                d.user_steps = steps
                d.notes.append(f"{n} step(s) removed – they asked the user to report the problem or send details")
            if d.category == "BOT_DEFECT" or not d.user_steps:
                d.user_steps = list(DEFAULT_STEPS.get(d.category, DEFAULT_STEPS["UNKNOWN"]))
        try:
            r = plain_language.check(d.message, d.user_steps)
        except Exception as e:  # noqa: BLE001 – never block a diagnosis on the wording check
            log.debug("plain-language check skipped: %s", type(e).__name__)
            return
        if r["ok"]:
            return
        words = ", ".join(sorted({h["word"] for h in r["hints"] if h["word"]})[:5]) or "long sentences"
        if d.source in ("ai", "ai_reuse", "kb", "known_issue", "verified"):
            cat = d.category if d.category in DEFAULT_TEXT else "UNKNOWN"
            same = rule if rule and rule.category == cat else None
            old = f"{d.message} Steps: {'; '.join(d.user_steps)}".strip()
            d.technical_summary = (d.technical_summary + f" Original wording: {old}").strip()[:1500]
            keep_steps = d.source == "known_issue" and plain_language.check("", d.user_steps)["ok"]
            d.message = (same.message if same and same.message else DEFAULT_TEXT[cat][1])
            if d.source == "kb":
                d.message = f"This problem has been solved before. {d.message}"
            if d.source == "known_issue":
                d.message = "This is a known problem. Genie support is already working on it."
            if not keep_steps:
                d.user_steps = list(same.user_steps) if same and same.user_steps else list(DEFAULT_STEPS.get(cat, []))
            d.notes.append(f"Wording for the user replaced – too technical ({words})")
        else:
            d.notes.append(f"Wording for the user has technical words ({words}) – reword it in Runbooks")

    # ── 2. known issue (L2's own conditions, confirmed issues only) ──────────────────────
    def _known_issue(self, inp: TriageInput) -> Decision | None:
        from genie_ai import known_issues

        try:
            ki = known_issues.match_conditions(bot=inp.bot, task=inp.task, exception_type=inp.exception_type,
                                               message=inp.message, text=inp.error_text or inp.message,
                                               failure_type=inp.failure_type, confirmed_only=True)
        except Exception as e:  # noqa: BLE001 – no database (unit tests) or a broken condition: carry on
            log.debug("known-issue conditions not checked: %s", type(e).__name__)
            return None
        if ki is None:
            return None
        cat = ki.category if ki.category in CATEGORIES else "UNKNOWN"
        steps = [ki.workaround] if ki.workaround else []
        return Decision(
            category=cat, source="known_issue", verified=True, confidence=1.0,
            title=ki.title or f"Known issue KI-{ki.id}",
            message="This is a known problem. Genie support is already working on it.",
            user_steps=steps, rerun_safe=False, known_issue_id=ki.id,
            notes=[f"known issue KI-{ki.id} – L2 condition matched"])

    # ── 1. dependency ────────────────────────────────────────────────────────────────
    def _dependency(self, inp: TriageInput, rule: Rule | None) -> Decision | None:
        deps = [d for d in self.k.dependencies.values() if d.used_by(inp.bot, inp.task)]
        evidence = {d.id for d in deps if inp.raw_error_text and d.evidence_in(inp.raw_error_text)}
        if rule and rule.dependency:
            linked = {rule.dependency}
        else:
            linked = set()
        open_dis = self._open_dependency_incidents([d.id for d in deps])

        # a) a declared / detected outage is open for a system this error points at
        for di in open_dis:
            points_at = di.dependency_id in evidence or di.dependency_id in linked or (
                rule is not None and rule.category == "EXTERNAL_DEPENDENCY")
            if points_at:
                return self._dep_decision(self.k.dependencies[di.dependency_id], di.id, rule,
                                         "declared outage" if di.source == "manual" else "open outage", di)

        # b) clear evidence in the log for a dependency that does not need correlation
        for dep_id in evidence:
            dep = self.k.dependencies[dep_id]
            if not dep.also_requires_correlation:
                di_id = self._open_di(dep_id, "log", f"first seen in run {inp.run_id}")
                return self._dep_decision(dep, di_id, rule, "dependency named in the error")

        # c) many users hit the same error at once → outage of the linked dependency
        candidates = (evidence | linked) & {d.id for d in deps}
        if candidates and (rule is None or rule.on_correlation == "EXTERNAL_DEPENDENCY" or evidence):
            n_fail, n_users = self._correlation(inp)
            if n_fail >= self.s.correlation_min_failures and n_users >= self.s.correlation_min_users:
                dep = self.k.dependencies[sorted(candidates)[0]]
                di_id = self._open_di(dep.id, "correlation",
                                      f"{n_fail} failures from {n_users} users in {self.s.correlation_window_min} min")
                d = self._dep_decision(dep, di_id, rule, f"{n_fail} failures / {n_users} users")
                d.source = "dependency"
                return d
        return None

    def _dep_decision(self, dep: Dependency, di_id: int | None, rule: Rule | None, why: str,
                      di: DependencyIncident | None = None) -> Decision:
        message = outage_message(dep, di)
        return Decision(
            category="EXTERNAL_DEPENDENCY", source="dependency", verified=True, confidence=1.0,
            title=f"{dep.name} is not available – not a bot problem",
            message=message,
            user_steps=dep.user_steps or list(OUTAGE_STEPS),
            rule_id=rule.id if rule else "", owner=dep.owner_team, dependency=dep, dependency_incident_id=di_id,
            rerun_safe=True, notes=[f"dependency: {why}"],
        )

    def _open_dependency_incidents(self, dep_ids: list[str]) -> list[DependencyIncident]:
        if not dep_ids:
            return []
        with session_scope() as s:
            rows = list(s.scalars(select(DependencyIncident).where(
                DependencyIncident.state.in_(["OPEN", "SUSPECTED"]), DependencyIncident.dependency_id.in_(dep_ids))))
            for r in rows:
                s.expunge(r)
            return rows

    def _open_di(self, dep_id: str, source: str, note: str) -> int | None:
        if not self.side_effects:
            return None
        with session_scope() as s:
            existing = s.scalar(select(DependencyIncident).where(
                DependencyIncident.dependency_id == dep_id, DependencyIncident.state.in_(["OPEN", "SUSPECTED"])))
            if existing:
                return existing.id
            di = DependencyIncident(dependency_id=dep_id, state="OPEN", source=source, note=note)
            s.add(di)
            s.flush()
            new_id = di.id
        from genie_ai.notify import events

        events.outage_opened(new_id)  # one alert per outage to Prod Support + owner team
        return new_id

    def _correlation(self, inp: TriageInput) -> tuple[int, int]:
        """Failures with the same bot + signature in the window, counting this run. Simulated (demo) runs only count
        with simulated runs and real runs with real runs, and runs closed by clearing simulated data never count – a test
        must never make a real user's run look like an outage."""
        if not inp.signature:
            return 1, 1
        since = utcnow() - timedelta(minutes=self.s.correlation_window_min)
        with session_scope() as s:
            rows = s.execute(select(Run.user_id, Incident.evidence, Incident.closed_reason)
                             .join(Run, Run.run_id == Incident.run_id)
                             .where(Incident.bot == inp.bot, Incident.signature == inp.signature,
                                    Incident.created_at >= since, Run.origin != "replay")).all()
        rows = [r for r in rows if r.closed_reason not in (DEMO_RESET_REASON, SIM_CLEARED_REASON)
                and bool((r.evidence or {}).get("simulated")) == inp.simulated]
        users = {r.user_id for r in rows if r.user_id}
        return len(rows) + 1, len(users) + (0 if not inp.user_id or inp.user_id in users else 1)

    def _verified(self, inp: TriageInput) -> Decision | None:
        if not inp.signature:
            return None
        with session_scope() as s:
            va = s.get(VerifiedAnswer, inp.signature)
            if va is None or not va.enabled:
                return None
            va.hit_count += 1
            a = dict(va.answer)
        cat = a.get("category", "UNKNOWN")
        title, msg = DEFAULT_TEXT.get(cat, DEFAULT_TEXT["UNKNOWN"])
        return Decision(category=cat, source="verified", verified=True, confidence=1.0,
                        title=a.get("title") or title, message=a.get("message") or msg,
                        user_steps=list(a.get("user_steps") or []), rerun_safe=bool(a.get("rerun_safe")),
                        technical_summary=a.get("technical_summary", ""), notes=["verified answer for this signature"])

    # ── 3. rule ──────────────────────────────────────────────────────────────────────
    def _rule(self, rule: Rule | None, bot: str = "", task: str = "") -> Decision | None:
        if rule is None:
            return None
        title, msg = DEFAULT_TEXT[rule.category]
        d = Decision(category=rule.category, source="rule", verified=True, confidence=1.0,
                     title=rule.title or title, message=rule.message or msg, user_steps=list(rule.user_steps),
                     rule_id=rule.id, rerun_safe=rule.rerun_safe, technical_summary=rule.meaning or rule.description,
                     notes=[f"rule {rule.id}"])
        if rule.action == "access":
            needed = rule.access_needed
            if needed in ("this Genie bot", "this Genie task"):  # built-in cards: name the bot / task refused
                needed = f"the {bot} bot" if needed.endswith("bot") or not task else f"{bot} – {task}"
            d.access = {"needed": needed}
            d.rerun_safe = False
            if not rule.title:
                d.title = "You do not have access to this yet"
            if not rule.message:
                d.message = (f"You need access to {needed} before this task can run. "
                             "Use 'Request access' – the Genie team gets the request.")
            if not rule.user_steps:
                d.user_steps = ["Click 'Request access'", "Run the task again when you get the 'access granted' email"]
        return d

    # ── 4/5. history, then AI ────────────────────────────────────────────────────────
    def _history_or_ai(self, inp: TriageInput, trace: list[str]) -> Decision:
        similar: list[dict] = []
        notes: list[str] = []
        if self.searcher is not None:
            query = "\n".join(filter(None, [inp.exception_type and f"{inp.exception_type}: {inp.message}" or inp.message,
                                             *inp.frames[:3], inp.last_step and f"Last step: {inp.last_step}"]))
            try:
                similar = self.searcher(query, self.s.retrieval_top_k) or []
            except KbUnavailable as e:
                notes.append(f"KB not available: {e}")
            except Exception as e:  # noqa: BLE001 – search is best effort; triage continues without it
                notes.append(f"similar-ticket search unavailable: {type(e).__name__}")
        similar = rank_by_task([h for h in similar if h["score"] >= self.s.similarity_threshold], inp.bot, inp.task,
                               self.s.task_match_boost)

        top = similar[0] if similar else None
        high = self.s.high_confidence_threshold
        kb_note = next((n for n in notes if n.startswith("KB not available")), "")
        if kb_note:
            trace.append(kb_note)
        elif top is None:
            trace.append("KB: no similar past ticket")
        elif top["score"] < high:
            trace.append(f"KB: best match {top['jira_key']} scored {top['score']:.2f} (needs {high:.2f})")
        elif top.get("tier") != "A":
            trace.append(f"KB: {top['jira_key']} matches ({top['score']:.2f}) but its fix is not approved (Tier B) "
                         "– given to the AI as context and shown to L2 only")
        if top and top["score"] >= high and top.get("tier") == "A":
            # An approved past fix answers by itself – with or without a known-error rule for its category.
            resolution = _section(top["text"], "Resolution")
            cause = _section(top["text"], "Root cause")
            cat_rule = self.k.match_rule(exception_type=top.get("exception_type", ""), message=top["text"],
                                         text=top["text"], failure_type="", bot=inp.bot)
            category = cat_rule.category if cat_rule else "UNKNOWN"
            # The Jira fix is written for IT: L2 sees it; the user gets L2's "What to tell the user" text,
            # else the plain text of the error type.
            ut = _kb_user_text(top.get("doc_id"))
            base_msg = (cat_rule.message if cat_rule and cat_rule.message else DEFAULT_TEXT.get(category, DEFAULT_TEXT["UNKNOWN"])[1])
            steps = list(ut.get("steps") or []) if ut else []
            if not steps:
                steps = list(cat_rule.user_steps) if cat_rule and cat_rule.user_steps else list(DEFAULT_STEPS.get(category, []))
            return Decision(
                category=category, source="kb", verified=False, confidence=float(top["score"]),
                title="This problem has been solved before",
                message=(ut.get("message") if ut and ut.get("message") else f"This problem has been solved before. {base_msg}"),
                technical_summary=(f"KB match {top['jira_key']} (score {top['score']:.2f}, approved fix). " + (f"Cause: {cause}. " if cause else "")
                                   + (f"Fix: {resolution}" if resolution else "")).strip(),
                user_steps=steps or ["Rerun the task"],
                rule_id=cat_rule.id if cat_rule else "", rerun_safe=False, similar=similar, kb_key=top["jira_key"],
                notes=notes + [f"KB {top['jira_key']} score {top['score']:.3f}"])

        reused = self._reuse(inp, similar, notes)
        if reused is not None:
            return reused
        from genie_ai.safety import injection_hits

        hits = injection_hits(inp.message, inp.error_text, *[str(b) for b in (inp.breadcrumbs or [])])
        if hits:  # text that tries to instruct the AI is never sent – L2 looks at it instead
            d = self._unknown(inp, similar, notes + [f"prompt-injection screen: {', '.join(hits)} – not sent to the AI"])
            d.trace = [f"Safety: possible prompt injection ({', '.join(hits)}) – AI not asked, sent to L2"]
            return d
        context = self._llm_context(inp, similar)
        try:
            self.llm.current_run = inp.run_id
        except AttributeError:
            pass
        try:
            r = self.llm.diagnose(context)
        except BudgetExceeded as e:
            return self._unknown(inp, similar, notes + [str(e)])
        except LeakBlocked as e:  # fail closed: nothing was sent; the user still gets an answer (ticket offer)
            return self._unknown(inp, similar, notes + [f"{LEAK_NOTE} ({', '.join(e.types)})"])
        if r.answer is None or r.answer.confidence < self.s.llm_min_confidence:
            d = self._unknown(inp, similar, notes + [r.error or f"AI confidence {r.answer.confidence:.2f} too low"])
            d.tokens_in, d.tokens_out, d.cost_usd = r.tokens_in, r.tokens_out, r.cost_usd
            if r.answer:
                d.technical_summary = r.answer.technical_summary
            return d
        a = r.answer
        kb_used = [h["jira_key"] for h in similar[:3]]
        return Decision(
            kb_key=kb_used[0] if kb_used else "",
            category=a.category, source="ai", verified=False, confidence=a.confidence,
            title=a.title, message=a.user_message, user_steps=a.user_steps[:3], rerun_safe=False,
            technical_summary=(a.technical_summary + (f" Likely cause: {a.likely_cause}" if a.likely_cause else "")).strip(),
            similar=similar, tokens_in=r.tokens_in, tokens_out=r.tokens_out, cost_usd=r.cost_usd,
            notes=notes + ["AI suggestion – not verified"]
            + ([f"AI was given similar past tickets: {', '.join(kb_used)}"] if kb_used else []) + (["AI recommends a rerun"] if a.rerun_recommended else []))

    def _reuse(self, inp: TriageInput, similar: list[dict], notes: list[str]) -> Decision | None:
        """Same error as an AI answer of the last days that nobody found wrong: give it again, at no AI cost."""
        from genie_ai import learning

        try:
            a = learning.reusable_answer(inp.signature)
        except Exception as e:  # noqa: BLE001 – fall back to asking the AI
            log.warning("AI answer reuse failed: %s", type(e).__name__)
            return None
        if a is None or a["category"] not in CATEGORIES:
            return None
        proven = f", {a['proven']} rerun(s) worked after it" if a["proven"] else ""
        return Decision(
            kb_key=a.get("kb_key", ""), category=a["category"], source="ai_reuse", verified=False,
            confidence=a.get("confidence") or 0.0, title=a["title"], message=a["message"], user_steps=a["user_steps"],
            rerun_safe=False, technical_summary=a["technical_summary"], similar=similar,
            notes=notes + [f"AI answer of incident #{a['incident_id']} reused – no AI cost{proven}",
                           "AI suggestion – not verified"],
            trace=[f"AI: same error as incident #{a['incident_id']} – its AI answer was reused (no AI cost)"])

    def _unknown(self, inp: TriageInput, similar: list[dict], notes: list[str]) -> Decision:
        title, msg = DEFAULT_TEXT["UNKNOWN"]
        last = notes[-1] if notes else ""
        return Decision(category="UNKNOWN", source="none", verified=False, confidence=0.0, title=title, message=msg,
                        user_steps=list(DEFAULT_STEPS["UNKNOWN"]), similar=similar, notes=notes,
                        trace=[f"AI: {last}"] if last and not last.startswith("KB not available") else ["AI: no answer"])

    def _llm_context(self, inp: TriageInput, similar: list[dict]) -> dict:
        return {
            "bot": inp.bot, "bot_version": inp.bot_version, "run_mode": inp.mode,
            "failure_type": inp.failure_type or "ERROR", "last_step": inp.last_step,
            "write_step_reached": inp.write_step_reached,
            "error": {"type": inp.exception_type, "message": inp.message, "occurrences": inp.occurrences,
                      "stack": inp.frames[:6]},
            "other_errors": inp.other_errors[:3],
            "breadcrumbs": inp.breadcrumbs[-10:],
            "similar_tickets": [{"key": h["jira_key"], "score": round(h["score"], 2),
                                 "ticket": _verified_only(h)[:700]} for h in similar[:3]],
            "genie_exceptions": _glossary(inp),
        }

    # ── rerun and ticket decisions (rules decide, AI only advises) ───────────────────
    def _decide_rerun(self, inp: TriageInput, d: Decision) -> None:
        def no(reason: str, mode: str = "none") -> None:
            d.rerun = {"allowed": False, "mode": mode, "delay_s": 0, "reason": reason}

        if inp.write_step_reached:
            return no("The bot had already started creating or changing records – a rerun could create duplicates. "
                      "Prod Support will check first.")
        if d.source == "kb" and d.category == "UNKNOWN":
            return no("Follow the steps from the earlier fix, then rerun the task.", mode="offer")
        if d.category in TICKET_CATEGORIES:
            return no("Needs investigation first.")
        if d.category in ("ACCESS", "DATA"):
            return no("Fix the problem first, then rerun the task.", mode="after_user_fix")
        if d.source in ("ai", "ai_reuse"):
            return no("Suggested by AI – rerun yourself after following the steps.", mode="offer")
        from genie_ai import pilot

        if not (self.s.auto_rerun_enabled and pilot.get("auto_rerun")):
            return no("Automatic rerun is switched off.", mode="offer")
        if inp.parent_run_id:
            return no("This was already a rerun – no further automatic rerun.", mode="offer")
        if not d.rerun_safe:
            return no("Rerun after following the steps.", mode="offer")
        if d.category == "EXTERNAL_DEPENDENCY" and d.dependency_incident_id:
            d.rerun = {"allowed": True, "mode": "on_recovery", "delay_s": 60,
                       "reason": "Rerun automatically when the system is back."}
        elif down := self._down_systems_for(inp):
            # a declared / detected outage of a system this task uses: an automatic rerun now would fail again
            d.rerun = {"allowed": False, "mode": "on_recovery", "delay_s": 60,
                       "reason": f"{', '.join(down)} is down at the moment – rerun when it is back."}
        elif inp.mode == "unattended":
            d.rerun = {"allowed": True, "mode": "auto", "delay_s": 120, "reason": "Safe temporary problem."}
        else:
            d.rerun = {"allowed": True, "mode": "offer", "delay_s": 0,
                       "reason": "Follow the steps, then click Rerun."}

    def _down_systems_for(self, inp: TriageInput) -> list[str]:
        deps = {d.id: d for d in self.k.dependencies.values() if d.used_by(inp.bot, inp.task)}
        return sorted({deps[di.dependency_id].name for di in self._open_dependency_incidents(list(deps))
                       if di.state == "OPEN"})

    def _decide_ticket(self, inp: TriageInput, d: Decision) -> None:
        repeat = bool(inp.parent_run_id) and self._parent_same_signature(inp)
        recommended = (d.category in TICKET_CATEGORIES and d.source != "kb") or (repeat and d.category in ("ENVIRONMENT", "UNKNOWN"))
        if repeat:
            d.notes.append("same error as the previous run")
        d.ticket = {"recommended": recommended, "auto_submit": recommended and inp.mode == "unattended",
                    "key": None, "reason": "repeat after rerun" if repeat and recommended else ""}

    def _parent_same_signature(self, inp: TriageInput) -> bool:
        with session_scope() as s:
            sig = s.scalar(select(Incident.signature).where(Incident.run_id == inp.parent_run_id))
        return bool(sig) and sig == inp.signature


def _verified_only(hit: dict) -> str:
    """Unapproved fixes (Tier B) never reach the AI that writes the user's message – only the symptom does."""
    text = hit.get("text", "")
    if hit.get("tier") == "A":
        return text
    return "\n".join(line for line in text.split("\n") if not line.startswith(("Root cause:", "Resolution:")))


def record_usage(purpose: str, model: str, tokens_in: int, tokens_out: int, cost: float,
                 incident_id: int | None = None) -> None:
    if not (tokens_in or tokens_out):
        return
    with session_scope() as s:
        s.add(TokenUsage(purpose=purpose, model=model, tokens_in=tokens_in, tokens_out=tokens_out,
                         cost_usd=cost, incident_id=incident_id))


def decision_to_dict(d: Decision) -> dict:
    out = asdict(d)
    out["dependency"] = {"id": d.dependency.id, "name": d.dependency.name} if d.dependency else None
    return out


def _section(text: str, name: str) -> str:
    m = re.search(rf"^{name}:\s*(.+)$", text, re.MULTILINE)
    return m.group(1).strip() if m else ""


def _glossary(inp: TriageInput) -> list[dict]:
    from genie_ai import learning

    text = " ".join([inp.message or "", *[str(f) for f in inp.frames[:6]], *[str(o) for o in inp.other_errors[:3]]])
    return learning.glossary_for(inp.exception_type, text)


def _kb_user_text(doc_id) -> dict | None:
    """L2's "What to tell the user" text of an approved KB fix (or group card), if any."""
    if not doc_id:
        return None
    try:
        from genie_ai.db import KbDocument

        with session_scope() as s:
            d = s.get(KbDocument, int(doc_id))
            return dict(d.user_text) if d is not None and d.user_text else None
    except Exception as e:  # noqa: BLE001 – no database (unit tests)
        log.debug("KB user text not read: %s", type(e).__name__)
        return None
