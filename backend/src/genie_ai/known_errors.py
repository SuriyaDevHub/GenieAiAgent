"""Known-error cards helpers: which errors happen but no card explains, which cards nobody needed, and an AI draft
of a card on click (cost shown first). The cards themselves are the rules (rules_store)."""

from __future__ import annotations

import json
from datetime import timedelta

from sqlalchemy import select

from genie_ai.db import Incident, RuleDef, audit, session_scope, utcnow
from genie_ai.masking.masker import get_masker
from genie_ai.rules_store import CATEGORIES, _type_matches

OUT = 450
SYSTEM = """You help L2 production support write a "known error" card for an RPA bot (C#/.NET WinForms) used by
business operations staff. You get one exception type and masked examples of where it happened.
Reply with ONE JSON object only:
{"meaning": "one line for L2: what this error means for this bot, max 200 chars",
 "category": "ENVIRONMENT|ACCESS|DATA|BOT_DEFECT|EXTERNAL_DEPENDENCY|UNKNOWN",
 "action": "answer|access|ai|warning",
 "title": "short title for the user, plain words, max 80 chars",
 "message": "one or two plain sentences for a business user, no technical words, max 250 chars",
 "user_steps": ["max 3 short steps the user can do themselves"],
 "access_needed": "only for action access: what access, e.g. 'IM bot – MF Task' or 'the Ops business drive'",
 "l2_notes": "what L2 should check, max 300 chars"}
action: "answer" = the user can fix it themselves with the steps; "access" = the user lacks access to a bot, task,
drive or application; "ai" = it depends on the case, let the AI answer with the meaning; "warning" = expected and
harmless. A defect in the bot (BOT_DEFECT) is "answer" with steps that say Genie support is told – the user never
reports anything. Never invent system names that are not in the examples."""


def _short(t: str) -> str:
    return (t or "").rsplit(".", 1)[-1]


def _rules(s) -> list[RuleDef]:
    return list(s.scalars(select(RuleDef).where(RuleDef.active.is_(True))))


def _explained(rules: list[RuleDef], etype: str) -> bool:
    return any(_type_matches(etype, want) for r in rules for want in (r.data.get("match") or {}).get("exception_types") or [])


def unexplained(days: int = 90, limit: int = 30) -> list[dict]:
    """Error types seen in real failures that no active card names – most frequent first."""
    since = utcnow() - timedelta(days=days)
    seen: dict[str, dict] = {}
    with session_scope() as s:
        rules = _rules(s)
        for inc in s.scalars(select(Incident).where(Incident.created_at >= since, Incident.exception_type != "")):
            if (inc.evidence or {}).get("simulated"):
                continue
            short = _short(inc.exception_type)
            g = seen.setdefault(short, {"type": short, "full_type": inc.exception_type, "count": 0, "bots": set(),
                                        "last_seen": inc.created_at, "example_incident": inc.id, "answered_by": {}})
            g["count"] += 1
            g["bots"].add(inc.bot or "?")
            g["answered_by"][inc.source] = g["answered_by"].get(inc.source, 0) + 1
            if inc.created_at and g["last_seen"] and inc.created_at > g["last_seen"]:
                g["last_seen"], g["example_incident"] = inc.created_at, inc.id
        out = [g for g in seen.values() if not _explained(rules, g["full_type"])]
    out.sort(key=lambda g: -g["count"])
    return [{**g, "bots": sorted(g["bots"])} for g in out[:limit]]


def unused(days: int = 90) -> list[dict]:
    """Active cards that answered nothing in the last N days (warnings and AI-meaning cards are not counted here)."""
    since = utcnow() - timedelta(days=days)
    with session_scope() as s:
        used = set(s.scalars(select(Incident.rule_id).where(Incident.created_at >= since, Incident.rule_id != "")))
        return [{"id": r.id, "title": r.data.get("title") or r.data.get("description") or r.id,
                 "action": r.data.get("action", "answer"), "updated_at": r.updated_at}
                for r in _rules(s) if r.data.get("action", "answer") in ("answer", "access") and r.id not in used]


def _examples(s, etype: str) -> list[dict]:
    rows = s.scalars(select(Incident).where(Incident.exception_type.like(f"%{_short(etype)}"))
                     .order_by(Incident.id.desc()).limit(3))
    return [{"bot": i.bot, "task": i.task or "", "message": (i.error_message or "")[:400],
             "last_step": ""} for i in rows]


def _json_part(raw: str) -> str:
    a, b = raw.find("{"), raw.rfind("}")
    return raw[a:b + 1] if a >= 0 and b > a else raw


def _prompt(etype: str) -> str:
    with session_scope() as s:
        ex = _examples(s, etype)
    m = get_masker()
    for e in ex:  # stored masked already; masked again in case of older rows
        e["message"], e["last_step"] = m.mask(e["message"]).text, m.mask(e["last_step"]).text
    return json.dumps({"exception_type": _short(etype)[:120], "examples": ex}, ensure_ascii=False)


def estimate(etype: str) -> dict:
    from genie_ai.config import get_settings
    from genie_ai.kb.ai_fix import _ai_on
    from genie_ai.l2_suggest import SuggestError

    p = _prompt(etype)
    t_in = (len(SYSTEM) + len(p)) // 4
    st = get_settings()
    try:
        _ai_on()
        on = True
    except SuggestError:
        on = False
    return {"tokens": t_in + OUT, "cost_usd": round(t_in / 1e6 * st.llm_price_in_per_1m + OUT / 1e6 * st.llm_price_out_per_1m, 6),
            "ai_enabled": on}


def ai_draft(etype: str, actor: str) -> dict:
    """An AI draft of a card for one error type – returned for L2 to edit and save; nothing is saved here."""
    from genie_ai import l2_suggest, plain_language
    from genie_ai.kb.ai_fix import _ai_on
    from genie_ai.masking.masker import LeakGate

    _ai_on()
    p = _prompt(etype)
    raw, t_in, t_out, cost = l2_suggest._call(SYSTEM, p, ref=f"card:{_short(etype)}"[:60], screen=p, max_out=OUT)
    try:
        o = json.loads(_json_part(raw))
        if not isinstance(o, dict):
            raise ValueError("not an object")
    except Exception as e:  # noqa: BLE001
        raise l2_suggest.SuggestError("The AI answer could not be read – try again") from e
    m = get_masker()
    txt = lambda k, n: m.mask(str(o.get(k) or "").strip()).text[:n]  # noqa: E731
    steps = [m.mask(str(x)).text[:150] for x in (o.get("user_steps") or []) if str(x).strip()][:3]
    action = o.get("action") if o.get("action") in ("answer", "access", "ai", "warning") else "ai"
    cat = str(o.get("category") or "UNKNOWN").upper()
    data = {"action": action, "category": "ACCESS" if action == "access" else (cat if cat in CATEGORIES else "UNKNOWN"),
            "meaning": txt("meaning", 300), "title": txt("title", 120), "message": txt("message", 400),
            "user_steps": steps, "access_needed": txt("access_needed", 200), "l2_notes": txt("l2_notes", 400),
            "description": f"Drafted by the AI for {_short(etype)}", "rerun_safe": False,
            "match": {"exception_types": [_short(etype)], "message_contains": [], "message_regex": "",
                      "text_contains": [], "text_regex": "", "failure_type": "", "bots": [], "tasks": []}}
    if LeakGate(m).scan(" ".join([data["meaning"], data["title"], data["message"], *steps, data["l2_notes"]])):
        raise l2_suggest.SuggestError("The AI answer contained personal data – it was dropped")
    with session_scope() as s:
        audit(s, actor, "rule.ai_draft", "rule", _short(etype), tokens=t_in + t_out, cost_usd=cost)
    import re

    rid = re.sub(r"[^A-Za-z0-9_]+", "_", _short(etype)).strip("_").upper()[:60] or "CARD"
    return {"id": rid, "data": data, "user_check": plain_language.check(data["message"], steps),
            "tokens": t_in + t_out, "cost_usd": cost}
