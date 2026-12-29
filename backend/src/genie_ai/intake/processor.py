"""Turn one reported run (meta.json + log) into a masked incident, a triage decision and a status file."""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import asdict
from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import select

from genie_ai import bot_tasks, known_issues, pilot, plain_language
from genie_ai.config import Settings, get_settings
from genie_ai.connectors.storage import get_store
from genie_ai.contracts import ObjectStore
from genie_ai.db import DependencyIncident, Incident, Run, TicketRequest, audit, session_scope
from genie_ai.intake.log_text import decode_log
from genie_ai.masking.masker import get_masker
from genie_ai.parsing.log_parser import parse_log
from genie_ai.triage.engine import (
    Decision,
    KbUnavailable,
    TriageEngine,
    TriageInput,
    outage_message,
    record_usage,
)
from genie_ai.triage.knowledge import get_knowledge

log = logging.getLogger(__name__)

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$")
META_FIELDS = {"parent_run_id", "bot", "task", "bot_version", "user_id", "machine", "mode", "exit_code", "failure_type",
               "last_step", "write_step_reached", "started_at", "ended_at", "simulated",
               "tz", "utc_offset", "uploaded_at"}  # tz / utc_offset: the PC's zone (GenieGuard FR-24)
LOG_EXCERPT_LINES = 150
EVIDENCE_LINES_BEFORE = 30


class IntakeError(ValueError):
    pass


def validate_run_id(run_id: str) -> str:
    if not RUN_ID_RE.match(run_id or ""):
        raise IntakeError("invalid run_id")
    return run_id


def _fix_line(text: str) -> str:
    """The similar ticket's fix for the L2 console (masked; Tier B is marked as unverified there)."""
    for line in text.split("\n"):
        if line.startswith("Resolution:"):
            return line.removeprefix("Resolution:").strip()[:400]
    return ""


def _searcher():
    from genie_ai.kb import service

    def search(text: str, top_k: int) -> list[dict]:
        if not service.ensure_index_loaded():
            raise KbUnavailable(service.index_status["reason"])
        return service.search(text, top_k)["results"]

    return search


def build_engine(settings: Settings, replay: bool = False) -> TriageEngine:
    engine = TriageEngine(settings, get_knowledge(settings), searcher=_searcher())
    engine.side_effects = not replay
    return engine


def _str(meta: dict, key: str, limit: int = 200) -> str:
    v = meta.get(key)
    return "" if v is None else str(v)[:limit]



def _data_warning_note(outcome) -> dict | None:
    """[WARNING] [DATA] lines logged before the first error: the input is a likely cause (text is already masked)."""
    if not outcome.data_warnings or not outcome.errors:
        return None
    from genie_ai.intake.log_outcome import strip_data_tag

    first_err = min((r.line_no for r in outcome.errors), default=None)
    before = [r for r in outcome.data_warnings if first_err is None or r.line_no < first_err]
    if not before:
        return None
    kinds: dict[str, int] = {}
    for r in before:
        msg = strip_data_tag(r.message).strip()[:200]
        kinds[msg] = kinds.get(msg, 0) + 1
    top = sorted(kinds.items(), key=lambda kv: -kv[1])[:5]
    return {"count": len(before), "items": [{"message": m, "count": n} for m, n in top],
            "user_hint": f"Your input also had problems before the failure ({top[0][0]}) – please check the input "
                         "file or values, then run the task again."}

_LOG_TS = [(re.compile(r"(\d{1,2}/\d{1,2}/\d{4} \d{1,2}:\d{2}:\d{2} [AP]M)"), "%m/%d/%Y %I:%M:%S %p"),
           (re.compile(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})"), "%Y-%m-%d %H:%M:%S")]


def _last_log_time(text: str) -> datetime | None:
    for line in reversed(text.splitlines()[-400:]):
        for rx, fmt in _LOG_TS:
            m = rx.search(line[:40])
            if m:
                try:
                    return datetime.strptime(m.group(1).replace("T", " "), fmt)
                except ValueError:
                    continue
    return None


def _pc_zone(meta: dict, text: str, bot: str) -> dict:
    """The user's PC time zone: sent by GenieGuard (FR-24), else estimated from the last log line and the upload
    time, else the bot's default zone (Admin → Platform). Used to show 'on the user's PC' times."""
    from genie_ai import timezones

    off = timezones.offset_minutes(_str(meta, "tz", 60) or _str(meta, "utc_offset", 20))
    if off is not None:
        return {"utc_offset_min": off, "tz_source": "genieguard"}
    up = _str(meta, "uploaded_at", 40)
    try:
        uploaded = datetime.fromisoformat(up.replace("Z", "+00:00")) if up else datetime.now(UTC)
    except ValueError:
        uploaded = datetime.now(UTC)
    off = timezones.estimate_offset(_last_log_time(text), uploaded)
    if off is not None:
        return {"utc_offset_min": off, "tz_source": "estimated"}
    off = timezones.bot_offset(bot, uploaded)
    return {"utc_offset_min": off, "tz_source": "bot default"} if off is not None else {}


def process_run(run_id: str, meta: dict, log_bytes: bytes, *, origin: str = "guard", source_key: str = "",
                store: ObjectStore | None = None, engine: TriageEngine | None = None) -> Incident:
    """Idempotent: a run that was already processed returns its existing incident."""
    settings = get_settings()
    validate_run_id(run_id)
    with session_scope() as s:
        existing = s.scalar(select(Incident).where(Incident.run_id == run_id))
        if existing:
            s.expunge(existing)
            return existing

    started = time.perf_counter()
    meta = {k: v for k, v in (meta or {}).items() if k in META_FIELDS}
    raw = decode_log(log_bytes)
    masker = get_masker()
    t_mask = time.perf_counter()
    masked = masker.mask(raw)
    ms_mask = round((time.perf_counter() - t_mask) * 1000)
    meta_bot, meta_task = _str(meta, "bot", 100), _str(meta, "task", 150)
    markers = bot_tasks.markers_for(settings, meta_bot, meta_task)
    t_parse = time.perf_counter()
    parsed = parse_log(masked.text, settings.library_namespaces, markers)
    ms_parse = round((time.perf_counter() - t_parse) * 1000)

    from genie_ai.intake.log_outcome import classify

    outcome = classify(masked.text, bot=meta_bot, task=meta_task)  # [ERROR] = user end, [WARN] = code finding
    runs = parsed.runs
    run = next((r for r in reversed(runs) if r.errors), runs[-1] if runs else None)
    groups = sorted(run.groups, key=lambda g: g.first_line) if run else []
    if outcome.expected_lines:  # errors the developers expect are not the cause – answer the real one
        groups = [g for g in groups if g.first_line not in outcome.expected_lines] or groups
    primary = groups[0] if groups else None
    error_record = next((e for e in run.errors if primary and e.record.line_no == primary.first_line), None) if run else None

    raw_error = ""
    if error_record is not None:  # the same lines before masking – only for dependency evidence, never stored
        raw_lines = raw.splitlines()
        start = error_record.record.line_no - 1
        # include the lines just before the error: the called system is usually named there ("Calling …")
        raw_error = "\n".join(raw_lines[max(0, start - EVIDENCE_LINES_BEFORE):start + 1 + len(error_record.record.continuation)])

    failure_type = _str(meta, "failure_type", 30).upper() or ("ERROR" if primary else "")
    inp = TriageInput(
        run_id=run_id,
        bot=meta_bot or (run.bot if run else ""),
        task=meta_task,
        bot_version=_str(meta, "bot_version", 50) or (run.version if run else ""),
        mode=_str(meta, "mode", 20) or "attended",
        failure_type=failure_type,
        parent_run_id=_str(meta, "parent_run_id", 64) or None,
        user_id=_str(meta, "user_id", 100),
        simulated=bool(meta.get("simulated")),
        write_step_reached=bool(meta.get("write_step_reached")) or bool(run and run.write_step_reached),
        last_step=masker.mask(_str(meta, "last_step", 500)).text if meta.get("last_step") else (run.last_step if run else ""),
        signature=primary.signature if primary else "",
        exception_type=primary.exception_type if primary else "",
        message=primary.normalised_message if primary else "",
        error_text=error_record.record.full_text if error_record else "",
        frames=primary.frames if primary else [],
        breadcrumbs=run.breadcrumbs if run else [],
        other_errors=[{"type": g.exception_type, "message": g.normalised_message, "occurrences": g.occurrences}
                      for g in groups[1:4]],
        affected_items=primary.affected_items if primary else [],
        occurrences=primary.occurrences if primary else 0,
        raw_error_text=raw_error,
    )
    if inp.parent_run_id:
        validate_run_id(inp.parent_run_id)

    if origin != "replay":
        bot_tasks.touch(inp.bot, inp.task)
    engine = engine or build_engine(settings, replay=origin == "replay")
    t_triage = time.perf_counter()
    decision = engine.triage(inp)
    ms_triage = round((time.perf_counter() - t_triage) * 1000)
    del raw, raw_error  # nothing unmasked survives past triage
    inp.raw_error_text = ""

    ki_match = None
    if origin != "replay":  # a confirmed known issue changes what the user is told (known, L2 on it, no new ticket)
        try:
            ki_match = known_issues.find_for(SimpleNamespace(
                bot=inp.bot, rule_id=decision.rule_id, exception_type=inp.exception_type, error_message=inp.message[:4000],
                source=decision.source, dependency_incident_id=decision.dependency_incident_id,
                known_issue_id=decision.known_issue_id, task=inp.task, error_text=inp.error_text,
                failure_type=inp.failure_type, frames=[str(f) for f in inp.frames[:6]],
                decision={"title": decision.title}))
        except Exception as e:  # noqa: BLE001 – never break triage
            log.warning("known-issue match failed: %s", type(e).__name__)
    ki_info = known_issues.status_info(ki_match)
    if ki_match is None and origin != "replay":  # same error as a single-incident ticket that was closed
        try:
            done = known_issues.recent_done_ticket(inp.bot, inp.signature)
            ki_info = known_issues.regression_info(done.key) if done else None
        except Exception as e:  # noqa: BLE001 – never break triage
            log.warning("closed-ticket check failed: %s", type(e).__name__)
    status_doc = known_issues.apply_to_status(build_status(run_id, decision), ki_info)
    if not ki_info and origin != "replay":  # a ticket for the same error is already open: say so (FR-21)
        try:
            from genie_ai.integrations.jira import _open_duplicate

            open_key = _open_duplicate(inp.bot, inp.signature, inp.task or "")
        except Exception:  # noqa: BLE001 – never break triage
            open_key = None
        if open_key:
            t = dict(status_doc.get("ticket") or {})
            t.update(key=open_key, state="already_raised", recommended=False, auto_submit=False, action="add_me",
                     message=f"Ticket already raised – {open_key}. Genie support is working on it. You can ask to be "
                             "added to it.")
            status_doc["ticket"] = t
    if outcome.partial:  # the bot finished: only some items failed
        n = sum(g.occurrences for g in groups) or len(outcome.errors)
        status_doc["partial"] = {"completed": True, "failed_items": n, "error_kinds": len(groups)}
        status_doc["title"] = f"Partly completed – {status_doc.get('title', '')}".strip(" –")[:200]
        status_doc["message"] = (f"The bot run finished, but {n} item(s) reported an error and were not processed. "
                                 + status_doc.get("message", "")).strip()
    data_note = _data_warning_note(outcome)
    if data_note:  # input problems logged before the failure: point the user at the input first
        status_doc["data_warnings"] = data_note
        status_doc["message"] = (status_doc.get("message", "") + " " + data_note["user_hint"]).strip()
    # the four-part message a Business Ops user sees: what happened · whose problem · what to do · what next
    status_doc["user_view"] = plain_language.user_view(status_doc, write_step=bool(inp.write_step_reached))
    evidence = {
        "simulated": bool(meta.get("simulated")),  # from the GenieGuard simulator (DEV/UAT demo) – never a real run
        "data_warnings": data_note,
        "masking_counts": masked.counts,
        "groups": [asdict(g) for g in groups],
        "outcome": {"kind": outcome.kind, "completed": outcome.completed, "partial": outcome.partial,
                    "errors": len(outcome.errors), "warnings": len(outcome.warnings),
                    "data_warnings": len(outcome.data_warnings)},
        "breadcrumbs": inp.breadcrumbs,
        "error_text": inp.error_text[:4000],
        "frames": [str(f)[:300] for f in inp.frames[:6]],  # known issues: same error in the same shared code (cross-bot)
        "log_excerpt": _excerpt(run),
        "records": parsed.records,
        "runs_in_log": len(runs),
        "similar": [{**{k: h[k] for k in ("jira_key", "score", "band", "summary")}, "tier": h.get("tier", ""),
                     "fix": _fix_line(h.get("text", ""))} for h in decision.similar],
        "notes": decision.notes,
        "technical_summary": decision.technical_summary,
        "pipeline": _pipeline(origin, len(log_bytes), parsed, runs, groups, masked.counts, decision,
                              ms_mask, ms_parse, ms_triage),
    }
    with session_scope() as s:
        s.add(Run(run_id=run_id, parent_run_id=inp.parent_run_id, origin=origin, bot=inp.bot,
                  task=inp.task, bot_version=inp.bot_version, user_id=inp.user_id, machine=_str(meta, "machine", 100),
                  mode=inp.mode, exit_code=_int(meta.get("exit_code")), failure_type=failure_type,
                  last_step=inp.last_step, write_step_reached=inp.write_step_reached,
                  started_at=_str(meta, "started_at", 40), ended_at=_str(meta, "ended_at", 40), source_key=source_key,
                  **_pc_zone(meta, masked.text, inp.bot)))
        s.flush()
        inc = Incident(run_id=run_id, bot=inp.bot, task=inp.task, signature=inp.signature, exception_type=inp.exception_type,
                       error_message=inp.message[:4000], category=decision.category, source=decision.source,
                       rule_id=decision.rule_id, verified=decision.verified, confidence=decision.confidence,
                       state=_initial_state(decision.source, status_doc), decision=status_doc, evidence=evidence,
                       dependency_incident_id=decision.dependency_incident_id, tokens_in=decision.tokens_in,
                       tokens_out=decision.tokens_out, cost_usd=decision.cost_usd,
                       duration_ms=round((time.perf_counter() - started) * 1000))
        s.add(inc)
        if decision.dependency_incident_id:
            di = s.get(DependencyIncident, decision.dependency_incident_id)
            if di:
                di.affected_runs += 1
        s.flush()
        audit(s, "system", "incident.diagnosed", "incident", inc.id, run_id=run_id, category=decision.category,
              source=decision.source, origin=origin)
        inc_id = inc.id
    record_usage("diagnosis", settings.llm_model, decision.tokens_in, decision.tokens_out, decision.cost_usd, inc_id)
    if (outcome.warnings or outcome.data_warnings) and origin != "replay":  # [WARNING] lines of the same run
        from genie_ai import code_findings

        try:
            code_findings.record(inp.bot, inp.task, inp.user_id, run_id, outcome.warnings, inc_id, masked=True)
            code_findings.record(inp.bot, inp.task, inp.user_id, run_id, outcome.data_warnings, inc_id, masked=True,
                                 kind="data")
        except Exception as e:  # noqa: BLE001 – findings are a side track
            log.warning("code findings failed: %s", type(e).__name__)
    from genie_ai import ai_log, long_runs

    ai_log.link_run(run_id, inc_id)
    if long_runs.link_incident(run_id, inc_id):  # the long run that was being watched ended in this failure
        with session_scope() as s:
            audit(s, "system", "long_run.failed", "incident", inc_id, run_id=run_id)
    if origin != "replay":
        from genie_ai.intake.followup import create_ticket_request, mark_parent_failed

        ki_now = None
        try:
            ki_now = known_issues.after_incident(inc_id, matched_id=ki_match.id if ki_match else None)
        except Exception as e:  # noqa: BLE001 – grouping is best effort; triage result stands
            log.warning("known-issue grouping failed: %s", type(e).__name__)
        if ki_now and not status_doc.get("known_issue"):  # this run just started (or joined) a known problem
            try:
                status_doc = _with_known_issue(inc_id, ki_now, status_doc)
                update_status_for_group(ki_now, skip=inc_id)
            except Exception as e:  # noqa: BLE001
                log.warning("known-issue status update failed: %s", type(e).__name__)
        if inp.parent_run_id:
            mark_parent_failed(inp.parent_run_id)
        if origin == "guard" and inp.user_id:  # bot-folder logs do this after the rerun check (poller)
            try:  # the task ran again: older pending incidents of this user + task are settled, not left waiting
                from genie_ai.intake import lifecycle as _lc

                _lc.supersede_older(inp.bot, inp.task, inp.user_id, run_id, _str(meta, "started_at", 40), source_key,
                                    keep=(inp.parent_run_id,) if inp.parent_run_id else (), why="the task ran again")
            except Exception as e:  # noqa: BLE001
                log.warning("supersede failed: %s", type(e).__name__)
        t_now = status_doc.get("ticket") or {}
        if t_now.get("key") and t_now.get("action") == "add_me" and origin != "replay" and inp.user_id:
            try:  # the same error again for a user who is already on the open ticket: nothing to report (FR-21)
                if known_issues.user_on_ticket(inp.user_id, t_now["key"], exclude_run=run_id):
                    status_doc["ticket"] = {**t_now, "state": "already_on", "action": "none", "recommended": False,
                                            "auto_submit": False, "message": already_on_message(t_now["key"])}
            except Exception as e:  # noqa: BLE001 – never break triage
                log.warning("ticket membership check failed: %s", type(e).__name__)
        if status_doc["ticket"].get("auto_submit"):  # unattended: nobody can review it – raise it for L2 directly
            create_ticket_request(run_id, source="auto", user_id=inp.user_id, actor="system")
        if inp.mode == "unattended":  # nobody watched the run – tell the user and Prod Support (D-15)
            from genie_ai.notify import events

            events.unattended_result(inc_id)

    plain_language.ticket_aware(status_doc)  # steps / next must match the real ticket state
    with session_scope() as s:
        s.get(Incident, inc_id).decision = json.loads(json.dumps(status_doc))
    if origin == "guard":
        store = store or get_store(settings)
        store.put(f"incidents/status/{run_id}.json", json.dumps(status_doc, indent=1).encode())
        if decision.dependency_incident_id:
            publish_dependencies(store)
        with session_scope() as s:
            inc = s.get(Incident, inc_id)
            inc.status_written = True
    with session_scope() as s:
        inc = s.get(Incident, inc_id)
        s.expunge(inc)
        return inc


ORIGIN_LABEL = {"guard": "GenieGuard upload", "log_fallback": "S3 bot log folder", "wrapper_log": "S3 wrapper log folder", "replay": "Replay (console)",
                "manual": "Uploaded in the console", "rerun_test": "Rerun log uploaded for testing"}


def _pipeline(origin, size, parsed, runs, groups, mask_counts, d: Decision, ms_mask, ms_parse, ms_triage) -> list[dict]:
    """The journey of one run through the service, step by step (shown on the incident page)."""
    notes = " ".join(d.notes or [])
    masked_total = sum((mask_counts or {}).values())
    injection = "prompt-injection screen" in notes
    leak = "leak gate blocked" in notes
    ai_asked = d.source == "ai" or bool(d.tokens_in)
    steps = [
        {"step": "intake", "label": "Intake", "status": "ok",
         "detail": f"{ORIGIN_LABEL.get(origin, origin)} · {size / 1024:.1f} KB"},
        {"step": "mask", "label": "PII masked", "status": "ok", "ms": ms_mask,
         "detail": f"{masked_total} item(s) masked" + (": " + ", ".join(f"{k} {v}" for k, v in sorted(mask_counts.items()))
                                                     if mask_counts else "")},
        {"step": "parse", "label": "Parsed", "status": "ok" if groups else "warn", "ms": ms_parse,
         "detail": f"{parsed.records} log lines · {len(runs)} run(s) · {len(groups)} error group(s)"},
        {"step": "safety", "label": "Safety gate", "status": "blocked" if (injection or leak) else "ok",
         "detail": ("possible prompt injection – AI not asked" if injection else
                    "personal data found in the AI prompt – nothing sent" if leak else
                    "no prompt injection; AI prompt passed the leak check" if ai_asked else "no prompt injection")},
    ]
    for t in d.trace or []:
        stage = t.split(":", 1)[0].strip().lower() if ":" in t[:20] else ""
        steps.append({"step": "triage", "label": {"kb": "Knowledge base", "ai": "AI", "safety": "Safety"}.get(stage, "Check"),
                      "status": "skip" if t.lower().startswith("no ") else "info", "detail": t})
    steps.append({"step": "decision", "label": "Decision", "status": "ok" if d.source != "none" else "warn",
                  "ms": ms_triage, "detail": f"{answered_by(d.source, d.kb_key)} · {d.category}"
                                             + (f" · confidence {d.confidence:.2f}" if d.confidence else "")})
    return steps


def build_status(run_id: str, d: Decision) -> dict:
    """status/<run_id>.json – what GenieGuard shows the user (TECHNICAL_WORKFLOW §7.3)."""
    settings = get_settings()
    dep = None
    if d.dependency:
        dep = {"id": d.dependency_incident_id, "dependency": d.dependency.name, "status": "OPEN"}
    return {
        "schema": 1, "run_id": run_id, "state": "DIAGNOSED", "generated_at": datetime.now(UTC).isoformat(),
        "category": d.category, "owner": d.owner or _owner(d.category), "source": d.source,
        "verified": d.verified, "ai_generated": d.source in ("ai", "ai_reuse"),
        "answered_by": answered_by(d.source, d.kb_key), "trace": d.trace[:8], "kb_key": d.kb_key,
        "title": d.title, "message": d.message, "user_steps": d.user_steps[:5],
        "dependency_incident": dep,
        "rerun": d.rerun, "ticket": d.ticket,
        **({"access": {"needed": d.access.get("needed", ""), "can_request": True}} if d.access else {}),
        "kill_switch": {"auto_rerun": settings.auto_rerun_enabled and bool(pilot.get("auto_rerun"))},
        "shadow": pilot.is_shadow(),
        "support": {"fallback": "If this does not help, use 'Email support' in GenieGuard."},
    }


FIX_READY_TEXT = {
    "testing": ("A fix is ready – please run the task again",
                "Genie support has fixed the problem you had and needs you to check it. Please run the task again."),
    "done": ("Fixed – please run the task again",
             "Genie support has fixed the problem you had. Please run the task again."),
}


def update_status_for_known_issue(ki_id: int, phase: str) -> int:
    """Rewrite status/<run_id>.json of every open GenieGuard run in a known issue, so GenieGuard tells the user
    what changed: phase "testing" / "done" = a fix is ready, run again; "waiting" = back to "don't run again yet"."""
    from genie_ai.connectors.storage import get_store

    with session_scope() as s:
        runs = [r for r, in s.execute(select(Incident.run_id).join(Run, Run.run_id == Incident.run_id).where(
            Incident.known_issue_id == ki_id, Run.origin == "guard", Incident.status_written.is_(True),
            Incident.state.notin_(["RESOLVED", "CLOSED"])))]
    if not runs:
        return 0
    store = get_store(get_settings())
    n = 0
    for run_id in runs:
        key = f"incidents/status/{run_id}.json"
        try:
            doc = json.loads(store.get(key))
        except Exception:  # noqa: BLE001 – no status file (yet): nothing to update
            continue
        prev = doc.get("previous") or {k: doc.get(k) for k in ("state", "title", "message", "user_steps", "rerun")}
        if phase in FIX_READY_TEXT:
            title, message = FIX_READY_TEXT[phase]
            doc.update(state="FIX_READY", title=title, message=message, previous=prev,
                       user_steps=["Run the task again.", "If it works, there is nothing else to do.",
                                   "If it fails again, Genie support is told automatically."],
                       rerun={"allowed": True, "mode": "offer", "delay_s": 0, "safe": True,
                              "reason": "fix ready" if phase == "done" else "fix ready for testing"},
                       ticket={**(doc.get("ticket") or {}), "recommended": False, "auto_submit": False})
            doc.setdefault("user_view", {})
            doc["user_view"] = {"what": message, "who": "Genie support has done the fix.",
                                "steps": doc["user_steps"], "next": "If it fails again, Genie support is told automatically."}
        elif doc.get("state") == "FIX_READY":  # the fix was taken back: show the earlier answer again
            doc.update({k: v for k, v in prev.items() if v is not None})
            doc.pop("previous", None)
            doc.pop("user_view", None)
        else:
            continue
        doc["updated_at"] = datetime.now(UTC).isoformat()
        store.put(key, json.dumps(doc, indent=1).encode())
        n += 1
    return n


def _with_known_issue(inc_id: int, ki_id: int, doc: dict) -> dict:
    from genie_ai.db import KnownIssue

    with session_scope() as s:
        ki = s.get(KnownIssue, ki_id)
        if ki is None:
            return doc
        s.expunge(ki)
    info = known_issues.status_info(ki)
    if not info:
        return doc
    doc = known_issues.apply_to_status(doc, info)
    with session_scope() as s:
        inc = s.get(Incident, inc_id)
        if inc is not None:
            inc.decision = doc
    return doc


def update_status_for_group(ki_id: int, skip: int | None = None) -> int:
    """A known problem was found (or got a ticket): open GenieGuard windows of the earlier runs say so too."""
    from genie_ai.connectors.storage import get_store

    with session_scope() as s:
        rows = s.execute(select(Incident.id, Incident.run_id).join(Run, Run.run_id == Incident.run_id).where(
            Incident.known_issue_id == ki_id, Run.origin == "guard", Incident.status_written.is_(True),
            Incident.state.notin_(["RESOLVED", "CLOSED"]))).all()
    store = get_store(get_settings())
    n = 0
    for inc_id, run_id in rows:
        if inc_id == skip:
            continue
        skey = f"incidents/status/{run_id}.json"
        try:
            doc = json.loads(store.get(skey))
        except Exception:  # noqa: BLE001
            continue
        if doc.get("state") == "FIX_READY" or doc.get("known_issue"):
            continue
        doc = _with_known_issue(inc_id, ki_id, doc)
        if not doc.get("known_issue"):
            continue
        doc["updated_at"] = datetime.now(UTC).isoformat()
        plain_language.ticket_aware(doc)
        store.put(skey, json.dumps(doc, indent=1).encode())
        n += 1
    return n


def update_status_for_request(incident_id: int) -> int:
    """A ticket was asked for on a known issue that has no ticket yet: every open GenieGuard of that issue says
    "a ticket is being raised – you will be added" at once, so nobody asks for a second one (FR-21)."""
    from genie_ai.connectors.storage import get_store

    with session_scope() as s:
        inc = s.get(Incident, incident_id)
        if inc is None or not inc.known_issue_id:
            return 0
        rows = s.execute(select(Incident.id, Incident.run_id).join(Run, Run.run_id == Incident.run_id).where(
            Incident.known_issue_id == inc.known_issue_id, Run.origin == "guard", Incident.status_written.is_(True),
            Incident.state.notin_(["RESOLVED", "CLOSED"]))).all()
    store = get_store(get_settings())
    n = 0
    for inc_id, run_id in rows:
        skey = f"incidents/status/{run_id}.json"
        try:
            doc = json.loads(store.get(skey))
        except Exception:  # noqa: BLE001 – no status file: nothing to update
            continue
        t = dict(doc.get("ticket") or {})
        if doc.get("state") == "FIX_READY" or t.get("key"):
            continue
        mine = inc_id == incident_id
        t.update(state="requested", action="none", recommended=False, auto_submit=False, known_issue=True,
                 message="Ticket requested – you will see the ticket number here shortly." if mine else
                 "A ticket is being raised for this problem – you will be added to it.")
        doc["ticket"] = t
        doc["updated_at"] = datetime.now(UTC).isoformat()
        plain_language.ticket_aware(doc)
        store.put(skey, json.dumps(doc, indent=1).encode())
        n += 1
    return n


def update_status_for_ticket(incident_id: int, key: str, linked: bool) -> int:
    """A ticket request was handled (FR-21): tell the requester's GenieGuard which ticket it is, and tell every other
    open run with the same problem that a ticket is already raised (they can ask to be added to it)."""
    from genie_ai.connectors.storage import get_store

    if not key:
        return 0
    with session_scope() as s:
        inc = s.get(Incident, incident_id)
        if inc is None:
            return 0
        same = Incident.known_issue_id == inc.known_issue_id if inc.known_issue_id else (
            (Incident.bot == inc.bot) & (Incident.signature == inc.signature))
        rows = s.execute(select(Incident.id, Incident.run_id).join(Run, Run.run_id == Incident.run_id).where(
            same, Run.origin == "guard", Incident.status_written.is_(True),
            Incident.state.notin_(["RESOLVED", "CLOSED"]))).all()
        requested = {i for i, in s.execute(select(TicketRequest.incident_id).where(
            TicketRequest.jira_key == key, TicketRequest.status.in_(["raised", "linked", "handled"])))}
    store = get_store(get_settings())
    n = 0
    for inc_id, run_id in rows:
        skey = f"incidents/status/{run_id}.json"
        try:
            doc = json.loads(store.get(skey))
        except Exception:  # noqa: BLE001 – no status file: nothing to update
            continue
        if doc.get("state") == "FIX_READY":
            continue
        t = dict(doc.get("ticket") or {})
        mine = inc_id == incident_id or inc_id in requested
        if mine:
            t.update(key=key, state="linked" if linked and inc_id == incident_id else
                     ("raised" if inc_id == incident_id else "linked"), recommended=False, auto_submit=False,
                     action="none", message=(f"Ticket already raised – {key}. You have been added to it. You will "
                                             "get an email when it is fixed.") if (linked or inc_id != incident_id)
                     else f"Ticket raised – {key}. You will get an email when it is fixed.")
        elif t.get("key") == key and t.get("state"):
            continue
        else:
            t.update(key=key, state="already_raised", recommended=False, auto_submit=False, action="add_me",
                     message=f"Ticket already raised – {key}. Genie support is working on it. You can ask to be "
                             "added to it.")
        doc["ticket"] = t
        doc["updated_at"] = datetime.now(UTC).isoformat()
        plain_language.ticket_aware(doc)
        store.put(skey, json.dumps(doc, indent=1).encode())
        n += 1
    return n


def update_status_for_access(incident_id: int, key: str, *, already: bool) -> bool:
    """Request access was clicked: the user's GenieGuard window shows the request (or that one is already open)."""
    from genie_ai.connectors.storage import get_store

    with session_scope() as s:
        inc = s.get(Incident, incident_id)
        if inc is None:
            return False
        run_id = inc.run_id
    store = get_store(get_settings())
    skey = f"incidents/status/{run_id}.json"
    try:
        doc = json.loads(store.get(skey))
    except Exception:  # noqa: BLE001 – no status file yet
        return False
    a = dict(doc.get("access") or {})
    shown = key if key and not key.startswith("request #") else ""
    a.update(can_request=False, requested=shown or "pending", already=already,
             message=(f"Access already requested – {shown or 'the Genie team has your request'}. You will get an email "
                      "when it is done." if already else
                      f"Access requested{' – ' + shown if shown else ''}. The Genie team gets the request; you will get "
                      "an email when it is done."))
    doc["access"] = a
    t = dict(doc.get("ticket") or {})
    t.update(recommended=False, auto_submit=False, action="none")
    doc["ticket"] = t
    doc["updated_at"] = datetime.now(UTC).isoformat()
    store.put(skey, json.dumps(doc, indent=1).encode())
    return True


OUTAGE_TICKET_MSG = ("No ticket needed – Genie support already knows {name} is down. You will get an email when it is "
                     "back, then run the task again.")


def update_status_for_outage(di_id: int, *, asked: int | None = None) -> int:
    """An outage's message or ETA changed, or a user asked for a ticket during it: every open run of that outage sees
    the current message (with the ETA) in its GenieGuard window. A Raise ticket click never creates a ticket for an
    outage – the team already has one alert for everyone and users are emailed when the system is back."""
    from genie_ai.connectors.storage import get_store

    with session_scope() as s:
        di = s.get(DependencyIncident, di_id)
        if di is None:
            return 0
        s.expunge(di)
        rows = s.execute(select(Incident.id, Incident.run_id).join(Run, Run.run_id == Incident.run_id).where(
            Incident.dependency_incident_id == di_id, Run.origin == "guard", Incident.status_written.is_(True),
            Incident.state.notin_(["RESOLVED", "CLOSED"]))).all()
    dep = get_knowledge(get_settings()).dependencies.get(di.dependency_id)
    name = dep.name if dep else di.dependency_id
    message = outage_message(dep or SimpleNamespace(name=name, owner_team="", user_message=""), di)
    store = get_store(get_settings())
    n = 0
    for inc_id, run_id in rows:
        skey = f"incidents/status/{run_id}.json"
        try:
            doc = json.loads(store.get(skey))
        except Exception:  # noqa: BLE001 – no status file: nothing to update
            continue
        doc["message"] = message
        if isinstance(doc.get("user_view"), dict):
            doc["user_view"]["what"] = message
        doc["outage"] = {"id": di_id, "system": name, "eta": di.eta or None, "state": di.state}
        t = dict(doc.get("ticket") or {})
        if t.get("state") in ("requested", "outage") or inc_id == asked:
            t.update(state="outage", recommended=False, auto_submit=False, action="none",
                     message=OUTAGE_TICKET_MSG.format(name=name))
        else:
            t.update(recommended=False, auto_submit=False)
        doc["ticket"] = t
        doc["updated_at"] = datetime.now(UTC).isoformat()
        store.put(skey, json.dumps(doc, indent=1).encode())
        n += 1
    return n


def already_on_message(key: str) -> str:
    return (f"This is a known problem. Ticket {key} is already raised and you are already on it – there is nothing "
            "to report. Genie support will email you when it is fixed. You can keep running your tasks.")


def _owner(category: str) -> str:
    return {"ENVIRONMENT": "You (your PC)", "ACCESS": "You / access team", "DATA": "You (input data)",
            "BOT_DEFECT": "Genie support team", "UNKNOWN": "Genie support team",
            "EXTERNAL_DEPENDENCY": "Owning team of the system"}.get(category, "")


def _initial_state(source: str, status_doc: dict) -> str:
    """A trusted answer (rule, L2-approved, outage, verified past fix) needs no L2 check: it waits for the rerun.
    AI suggestions, unidentified errors and runs that need a ticket wait for L2 (DIAGNOSED)."""
    trusted = source in ("rule", "verified", "dependency", "history", "kb", "known_issue")
    return "AWAITING_RERUN" if trusted and not (status_doc.get("ticket") or {}).get("recommended") else "DIAGNOSED"


def _bot_profiles() -> dict:
    """FR-29: how GenieGuard reads each bot (only the fields L2 changed; GenieGuard has the same defaults)."""
    from genie_ai import bot_profiles

    try:
        return bot_profiles.profiles()
    except Exception:  # noqa: BLE001
        return {}


def _long_run_limits() -> dict:
    """FR-25: GenieGuard's long-run / hang limits per bot task (Long runs → Limits), so no release is needed."""
    from genie_ai import long_runs

    try:
        return long_runs.limits()
    except Exception:  # noqa: BLE001 – fall back to GenieGuard's built-in defaults
        return {"default": dict(long_runs.DEFAULTS), "tasks": {}}


def publish_dependencies(store: ObjectStore | None = None) -> dict:
    """status/dependencies.json – read by every GenieGuard before it starts a bot (pre-flight)."""
    settings = get_settings()
    k = get_knowledge(settings)
    with session_scope() as s:
        open_dis = {d.dependency_id: d for d in s.scalars(
            select(DependencyIncident).where(DependencyIncident.state.in_(["OPEN", "SUSPECTED"])))}
        deps = []
        for dep in k.dependencies.values():
            di = open_dis.get(dep.id)
            deps.append({
                "id": dep.id, "name": dep.name, "status": di.state if di else "OK",
                "since": di.opened_at.isoformat() if di else None, "incident": di.id if di else None,
                "message": ((di.user_message or dep.user_message or f"Not available – {dep.owner_team or 'owner'} informed")
                            if di else ""),
                "eta": (di.eta or None) if di else None,
                "used_by_bots": dep.used_by_bots,
            })
    doc = {"generated_at": datetime.now(UTC).isoformat(), "pilot_mode": pilot.get("pilot_mode"),
           "kill_switch": {"auto_rerun": settings.auto_rerun_enabled and bool(pilot.get("auto_rerun"))},
           "dependencies": deps, "long_run": _long_run_limits(), "bots": _bot_profiles()}
    (store or get_store(settings)).put("status/dependencies.json", json.dumps(doc, indent=1).encode())
    return doc


def _excerpt(run) -> list[dict]:
    if run is None:
        return []
    return [{"line": r.line_no, "ts": r.ts, "level": r.level, "text": r.full_text[:2000]}
            for r in run.records[-LOG_EXCERPT_LINES:]]


def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


ANSWERED_BY = {"dependency": "System outage", "known_issue": "Known issue (L2)", "verified": "Approved answer",
               "rule": "Known-error rule", "kb": "KB", "history": "KB", "ai": "AI", "ai_reuse": "AI (reused, no cost)", "none": "No answer"}


def answered_by(source: str, kb_key: str = "") -> str:
    """One readable label for who answered an incident (stored in the status document, shown everywhere)."""
    if source in ("kb", "history"):
        if kb_key.startswith("KB-"):  # a knowledge article: say how many Jira tickets back it
            try:
                from sqlalchemy import func as _f
                from sqlalchemy import select as _sel

                from genie_ai.db import KbMember

                with session_scope() as s:
                    n = s.scalar(_sel(_f.count(KbMember.jira_key)).where(KbMember.article_id == int(kb_key[3:]))) or 0
                return f"Knowledge base – {kb_key} (from {n} Jira ticket{'s' if n != 1 else ''})"
            except Exception:  # noqa: BLE001 – a label only
                return f"Knowledge base – {kb_key}"
        return f"KB – {kb_key}" if kb_key else "KB"
    if source == "ai" and kb_key:
        return "AI + KB"
    return ANSWERED_BY.get(source, source)
