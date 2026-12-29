"""The service learns from the AI – with L2 approval in the loop.

1. Reuse: the same error signature within REUSE_DAYS gets the earlier AI answer again (no AI cost, still unverified),
   unless that answer was judged wrong, a rerun after it failed, or L2 rejected it.
2. Suggest: when a rerun succeeds after an AI answer, a masked KB entry (Tier B, L2 only) and a rule draft are made.
3. Approve: one L2 click turns the KB entry into Tier A and the rule draft into a live known-error rule.
4. Glossary: the Genie team's own exception types with a one-line meaning, given to the AI when an error matches.

The AI never changes the knowledge base or the rules by itself: everything it proposes waits for L2.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta

from sqlalchemy import func, select

from genie_ai.db import (
    AiSuggestion,
    GlossaryEntry,
    Incident,
    KbDocument,
    KbImport,
    audit,
    session_scope,
    utcnow,
)
from genie_ai.masking.masker import LeakGate, get_masker

log = logging.getLogger(__name__)

REUSE_DAYS = 14
AI_SOURCES = ("ai", "ai_reuse")
LEARNED_IMPORT = "Learned from successful reruns"
MAX_GLOSSARY = 500
GLOSSARY_IN_PROMPT = 5


class LearningError(ValueError):
    pass


def _leak(*texts: str) -> list[str]:
    return sorted({f.type for f in LeakGate(get_masker()).scan("\n".join(t for t in texts if t))})


# ── 1. reuse of an earlier AI answer ─────────────────────────────────────────────────
def reusable_answer(signature: str) -> dict | None:
    """The newest AI answer for this error signature, if nothing says it was wrong. None = ask the AI."""
    if not signature:
        return None
    since = utcnow() - timedelta(days=REUSE_DAYS)
    with session_scope() as s:
        if s.scalar(select(AiSuggestion.id).where(AiSuggestion.signature == signature,
                                                  AiSuggestion.status == "rejected")):
            return None
        rows = list(s.scalars(select(Incident).where(Incident.signature == signature, Incident.source.in_(AI_SOURCES),
                                                     Incident.created_at >= since).order_by(Incident.id.desc()).limit(50)))
        for i in rows:
            if i.review_verdict == "wrong" or (i.outcome or {}).get("result") == "failed" or i.state == "FIX_FAILED":
                return None  # one bad experience is enough: ask the AI again
        origin = next((i for i in rows if i.source == "ai"), None)
        if origin is None:
            return None
        d = origin.decision or {}
        if not d.get("message"):
            return None
        return {"incident_id": origin.id, "category": origin.category, "title": d.get("title", ""),
                "message": d.get("message", ""), "user_steps": list(d.get("answer_steps") or d.get("user_steps") or [])[:3],
                "technical_summary": d.get("technical_summary", ""), "confidence": origin.confidence,
                "kb_key": d.get("kb_key", ""),
                "proven": sum(1 for i in rows if (i.outcome or {}).get("result") == "success")}


# ── 2. suggestions after a successful rerun ─────────────────────────────────────────
def _learned_import(s) -> int:
    imp = s.scalar(select(KbImport).where(KbImport.source == "ai", KbImport.filename == LEARNED_IMPORT))
    if imp is None:
        imp = KbImport(filename=LEARNED_IMPORT, uploaded_by="genie-ai", status="processed", source="ai",
                       stats={"note": "KB entries from AI answers that a successful rerun proved"})
        s.add(imp)
        s.flush()
    return imp.id


def _kb_entry(s, inc: Incident, answer: dict) -> int | None:
    from genie_ai.config import get_settings
    from genie_ai.kb.service import apply_fix

    symptom = " – ".join(x for x in (inc.bot, inc.task or "") if x) + f": {inc.exception_type}: {inc.error_message}"
    cause = answer.get("technical_summary", "")
    fix = answer.get("message", "") + "".join(f"\n- {x}" for x in answer.get("user_steps") or [])
    masker = get_masker()
    symptom, cause, fix = (masker.mask(t).text for t in (symptom, cause, fix))
    if _leak(symptom, cause, fix):
        return None
    doc = KbDocument(import_id=_learned_import(s), jira_key=f"RUN-{inc.signature[:12]}", status="Learned",
                     summary=(answer.get("title") or inc.exception_type)[:300], exception_type=inc.exception_type,
                     signature=inc.signature, masked_text="", text_hash="", symptom_text=symptom,
                     root_cause=cause, resolution=fix, fix_source="ai", tier="B", review_status="pending",
                     evidence=[{"n": 0, "score": 1.0, "labels": [f"rerun succeeded after incident #{inc.id}"]}])
    apply_fix(doc, get_settings())
    s.add(doc)
    s.flush()
    return doc.id


def suggest_from_success(s, inc: Incident) -> None:
    """Called in the outcome transaction: a rerun succeeded. Only AI answers become suggestions."""
    from genie_ai import rules_store

    if inc.source not in AI_SOURCES or not inc.signature:
        return
    sug = s.scalar(select(AiSuggestion).where(AiSuggestion.signature == inc.signature))
    if sug is not None:
        if inc.id not in (sug.incident_ids or []):
            sug.incident_ids = [*(sug.incident_ids or []), inc.id][-50:]
            sug.proven_count = (sug.proven_count or 0) + 1
        return
    d = inc.decision or {}
    answer = {"category": inc.category, "title": d.get("title", ""), "message": d.get("message", ""),
              "user_steps": list(d.get("answer_steps") or d.get("user_steps") or [])[:3], "technical_summary": d.get("technical_summary", "")}
    if not answer["message"] or _leak(answer["title"], answer["message"], *answer["user_steps"]):
        return
    draft = rules_store.draft_rule(inc, answer)
    draft["data"]["description"] = f"Learned from incident #{inc.id}: the AI answer worked after a rerun"
    sug = AiSuggestion(signature=inc.signature, incident_id=inc.id, bot=inc.bot, task=inc.task or "",
                       exception_type=inc.exception_type, error_message=inc.error_message, answer=answer,
                       rule_id=draft["id"], rule=draft["data"], incident_ids=[inc.id], proven_count=1)
    try:
        sug.kb_doc_id = _kb_entry(s, inc, answer)
    except Exception as e:  # noqa: BLE001 – the suggestion is still useful without its KB entry
        log.warning("KB entry for suggestion failed: %s", type(e).__name__)
    s.add(sug)
    audit(s, "genie-ai", "ai_suggestion.created", "incident", inc.id, signature=inc.signature)


def _row(x: AiSuggestion, doc: KbDocument | None = None) -> dict:
    return {"id": x.id, "signature": x.signature, "incident_id": x.incident_id, "bot": x.bot, "task": x.task or "",
            "exception_type": x.exception_type, "error_message": x.error_message, "answer": x.answer,
            "rule_id": x.rule_id, "rule": x.rule, "kb_doc_id": x.kb_doc_id,
            "kb": ({"jira_key": doc.jira_key, "tier": doc.tier, "root_cause": doc.root_cause or "",
                    "resolution": doc.resolution or "", "review_status": doc.review_status or ""} if doc else None),
            "proven_count": x.proven_count, "incident_ids": x.incident_ids or [], "status": x.status,
            "decided_by": x.decided_by, "decided_at": x.decided_at, "note": x.note,
            "created_at": x.created_at, "updated_at": x.updated_at}


def listing(status: str = "pending") -> dict:
    with session_scope() as s:
        q = select(AiSuggestion)
        if status != "all":
            q = q.where(AiSuggestion.status == status)
        rows = list(s.scalars(q.order_by(AiSuggestion.proven_count.desc(), AiSuggestion.id.desc()).limit(200)))
        docs = {d.id: d for d in s.scalars(select(KbDocument).where(
            KbDocument.id.in_([r.kb_doc_id for r in rows if r.kb_doc_id])))} if rows else {}
        counts = dict(s.execute(select(AiSuggestion.status, func.count()).group_by(AiSuggestion.status)).all())
        reused = s.scalar(select(func.count()).select_from(Incident).where(Incident.source == "ai_reuse")) or 0
        return {"items": [_row(r, docs.get(r.kb_doc_id)) for r in rows],
                "counts": {k: counts.get(k, 0) for k in ("pending", "approved", "rejected")}, "reused_answers": reused}


def pending_count() -> int:
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(AiSuggestion).where(AiSuggestion.status == "pending")) or 0


def approve(sug_id: int, actor: str, *, make_rule: bool = True, rule_id: str = "", rule: dict | None = None,
            add_kb: bool = True, root_cause: str | None = None, resolution: str | None = None, note: str = "") -> dict:
    """One L2 click: the KB entry becomes Tier A and the rule draft a live rule (both optional, both editable)."""
    from genie_ai import rules_store
    from genie_ai.kb import service as kb

    with session_scope() as s:
        x = s.get(AiSuggestion, sug_id)
        if x is None:
            raise LearningError("Suggestion not found")
        if x.status != "pending":
            raise LearningError(f"Already {x.status}")
        rid, data, doc_id = (rule_id or x.rule_id), (rule or x.rule), x.kb_doc_id
    if not (make_rule or add_kb):
        raise LearningError("Choose the rule, the KB entry or both")
    done = []
    if make_rule:
        try:
            rules_store.save("rule", rid, data, actor, action="created from AI suggestion")
        except rules_store.RuleError as e:
            raise LearningError(str(e)) from e
        done.append("rule")
    if add_kb and doc_id:
        try:
            kb.review_document(doc_id, "approve", actor, root_cause, resolution)
        except kb.KbError as e:
            raise LearningError(str(e)) from e
        done.append("kb")
    with session_scope() as s:
        x = s.get(AiSuggestion, sug_id)
        x.status, x.decided_by, x.decided_at, x.note = "approved", actor, utcnow(), note[:1000]
        if make_rule:
            x.rule_id, x.rule = rid, data
        audit(s, actor, "ai_suggestion.approved", "ai_suggestion", sug_id, rule=rid if make_rule else "", kb=add_kb)
        return {**_row(x), "applied": done}


def reject(sug_id: int, actor: str, note: str = "") -> dict:
    from genie_ai.kb import service as kb

    with session_scope() as s:
        x = s.get(AiSuggestion, sug_id)
        if x is None:
            raise LearningError("Suggestion not found")
        if x.status != "pending":
            raise LearningError(f"Already {x.status}")
        doc_id = x.kb_doc_id
    if doc_id:
        try:
            kb.review_document(doc_id, "reject", actor)
        except kb.KbError:
            pass
    with session_scope() as s:
        x = s.get(AiSuggestion, sug_id)
        x.status, x.decided_by, x.decided_at, x.note = "rejected", actor, utcnow(), note[:1000]
        audit(s, actor, "ai_suggestion.rejected", "ai_suggestion", sug_id)
        return _row(x)


# ── 4. exception glossary ───────────────────────────────────────────────────────────
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.`<>]{1,250}$")
_cache: list[dict] | None = None


def _load() -> list[dict]:
    global _cache
    if _cache is None:
        with session_scope() as s:
            _cache = [{"id": g.id, "name": g.name, "meaning": g.meaning, "usual_fix": g.usual_fix,
                       "category": g.category} for g in s.scalars(select(GlossaryEntry).where(GlossaryEntry.active.is_(True)))]
    return _cache


def reset_cache() -> None:
    global _cache
    _cache = None


def _short(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower()


def glossary_for(exception_type: str, text: str = "") -> list[dict]:
    """Entries whose exception type is the error's type, or is named in its message / stack (at most 5)."""
    try:
        entries = _load()
    except Exception:  # noqa: BLE001 – the AI still answers without the glossary
        return []
    et = (exception_type or "").lower()
    low = (text or "").lower()
    out = []
    try:  # known-error cards carry the meaning now (the glossary was merged into them)
        from genie_ai.config import get_settings
        from genie_ai.triage.knowledge import get_knowledge

        out = get_knowledge(get_settings()).meanings(exception_type=exception_type or "", text=text or "")
    except Exception:  # noqa: BLE001
        out = []
    if len(out) >= GLOSSARY_IN_PROMPT:
        return out[:GLOSSARY_IN_PROMPT]
    for g in entries:
        n, short = g["name"].lower(), _short(g["name"])
        hit = et == n or et.endswith("." + short) or _short(et) == short
        if not hit and len(short) >= 6:
            hit = re.search(rf"(?<![a-z0-9_]){re.escape(short)}(?![a-z0-9_])", low) is not None
        if hit:
            out.append({"type": g["name"], "meaning": g["meaning"], **({"usual_fix": g["usual_fix"]} if g["usual_fix"] else {}),
                        **({"usual_category": g["category"]} if g["category"] else {})})
        if len(out) >= GLOSSARY_IN_PROMPT:
            break
    if out:
        try:
            with session_scope() as s:
                for g in s.scalars(select(GlossaryEntry).where(GlossaryEntry.name.in_([o["type"] for o in out]))):
                    g.used_count = (g.used_count or 0) + 1
        except Exception:  # noqa: BLE001
            pass
    return out


def glossary_list() -> list[dict]:
    with session_scope() as s:
        return [{"id": g.id, "name": g.name, "meaning": g.meaning, "usual_fix": g.usual_fix, "category": g.category,
                 "active": g.active, "used_count": g.used_count, "updated_by": g.updated_by, "updated_at": g.updated_at}
                for g in s.scalars(select(GlossaryEntry).order_by(GlossaryEntry.name))]


def glossary_save(entry_id: int | None, data: dict, actor: str) -> dict:
    from genie_ai.triage.knowledge import CATEGORIES

    name = str(data.get("name", "")).strip()
    meaning = str(data.get("meaning", "")).strip()
    fix = str(data.get("usual_fix", "")).strip()
    cat = str(data.get("category", "") or "").strip()
    if not NAME_RE.match(name):
        raise LearningError("Write the exception type as in the log, e.g. Genie.Bot.CounterpartyException")
    if not 5 <= len(meaning) <= 400:
        raise LearningError("Write what the exception means in 5–400 characters")
    if len(fix) > 400:
        raise LearningError("Keep the usual fix under 400 characters")
    if cat and cat not in CATEGORIES:
        raise LearningError("Unknown category")
    if found := _leak(name, meaning, fix):
        raise LearningError(f"Remove personal data first ({', '.join(found)})")
    with session_scope() as s:
        dup = s.scalar(select(GlossaryEntry).where(func.lower(GlossaryEntry.name) == name.lower()))
        if entry_id is None:
            if dup is not None:
                raise LearningError("That exception type is already in the glossary")
            if (s.scalar(select(func.count()).select_from(GlossaryEntry)) or 0) >= MAX_GLOSSARY:
                raise LearningError(f"The glossary is full ({MAX_GLOSSARY} entries)")
            g = GlossaryEntry(name=name)
            s.add(g)
        else:
            g = s.get(GlossaryEntry, entry_id)
            if g is None:
                raise LearningError("Entry not found")
            if dup is not None and dup.id != g.id:
                raise LearningError("That exception type is already in the glossary")
            g.name = name
        g.meaning, g.usual_fix, g.category, g.updated_by = meaning, fix, cat, actor
        if "active" in data:
            g.active = bool(data["active"])
        s.flush()
        audit(s, actor, "glossary.saved", "glossary", g.id, name=name, active=g.active)
        out = {"id": g.id, "name": g.name, "active": g.active}
    reset_cache()
    return out


def glossary_delete(entry_id: int, actor: str) -> None:
    with session_scope() as s:
        g = s.get(GlossaryEntry, entry_id)
        if g is None:
            raise LearningError("Entry not found")
        audit(s, actor, "glossary.deleted", "glossary", entry_id, name=g.name)
        s.delete(g)
    reset_cache()
