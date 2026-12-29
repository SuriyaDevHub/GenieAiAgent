"""Systems (dependencies) and known-error rules, stored in the database and edited by L2 in the console.

config/dependencies.yaml and config/rules.yaml are only the seed: they are imported once, the first time the service
starts with empty tables. From then on the database is the source; every save is a new version (KnowledgeVersion) and
takes effect immediately (the triage engine's Knowledge is rebuilt) – no restart.

A rule / known-issue condition ("match") is a dict; every key that is given must match:
    exception_types   list  – exact .NET type or its last part ("AutomationException")
    message_contains  list  – any of these phrases in the error message (case-insensitive)
    message_regex     str   – advanced
    text_contains     list  – any of these phrases in the error record incl. stack trace
    text_regex        str   – advanced
    failure_type      str   – ERROR_EXIT | ERROR_LOOP | HANG | CRASH | KILLED
    bots / tasks      list  – limit to these bots / tasks (empty = all)

A system: name, owner_team, owner_email, used_by (bot or "bot/task"), contains / regex (how it shows in a raw log),
needs_correlation, outage_contacts (console users who may mark it down / up besides L2), user_message, user_steps.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import yaml
from sqlalchemy import func, select

from genie_ai.config import Settings, get_settings
from genie_ai.db import (
    ControlSetting,
    Incident,
    KnowledgeVersion,
    RuleDef,
    SystemDef,
    audit,
    session_scope,
    utcnow,
)

CATEGORIES = ("EXTERNAL_DEPENDENCY", "ENVIRONMENT", "ACCESS", "DATA", "BOT_DEFECT", "UNKNOWN")
FAILURE_TYPES = ("", "ERROR_EXIT", "ERROR_LOOP", "HANG", "CRASH", "KILLED", "WRAPPER")  # WRAPPER: the wrapper's own log
MATCH_KEYS = ("exception_types", "message_contains", "message_regex", "text_contains", "text_regex", "failure_type",
              "bots", "tasks")
MAX_PATTERN = 300
MAX_ITEMS = 20
SLOW_MS = 50.0  # a pattern that needs longer than this on the recent incidents is refused (catastrophic regex)
SEED_KEY = "knowledge_seeded"
_ID = re.compile(r"^[A-Za-z0-9_.\-]{2,100}$")


class RuleError(ValueError):
    """Shown to the person who saved the rule."""


# ── seeding from the YAML files (once) ────────────────────────────────────────────────
def _yaml(path: Path) -> list[dict]:
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or []) if path.exists() else []


def _rule_from_yaml(r: dict) -> dict:
    m = r.get("match") or {}
    types = m.get("exception_type") or []
    return {"description": r.get("description", ""), "category": str(r.get("category", "")).upper(),
            "title": r.get("title", ""), "message": r.get("message", ""), "user_steps": list(r.get("user_steps") or []),
            "rerun_safe": bool(r.get("rerun_safe", False)), "dependency": r.get("dependency", ""),
            "on_correlation": str(r.get("on_correlation", "")).upper(),
            "action": r.get("action") if r.get("action") in ("warning", "access", "ai") else "answer",
            "meaning": r.get("meaning", ""), "access_needed": r.get("access_needed", ""), "l2_notes": r.get("l2_notes", ""),
            "match": {"exception_types": [types] if isinstance(types, str) else list(types),
                      "message_contains": [], "message_regex": m.get("message_regex", ""),
                      "text_contains": [], "text_regex": m.get("text_regex", ""),
                      "failure_type": m.get("failure_type", ""), "bots": list(m.get("bots") or []), "tasks": []}}


def _system_from_yaml(d: dict) -> dict:
    return {"name": d.get("name", d["id"]), "owner_team": d.get("owner_team", ""), "owner_email": d.get("owner_email", ""),
            "used_by": list(d.get("used_by_bots") or []), "contains": [], "regex": list(d.get("evidence") or []),
            "needs_correlation": bool(d.get("also_requires_correlation", False)), "outage_contacts": [],
            "user_message": "", "user_steps": []}


def seed_if_needed(settings: Settings) -> bool:
    """Import the YAML files once. Returns True when it imported."""
    with session_scope() as s:
        if s.get(ControlSetting, SEED_KEY) is not None:
            return False
        if s.scalar(select(func.count()).select_from(RuleDef)) or s.scalar(select(func.count()).select_from(SystemDef)):
            s.add(ControlSetting(key=SEED_KEY, value={"v": True}, updated_by="system"))
            return False
        for n, r in enumerate(_yaml(settings.config_dir / "rules.yaml")):
            rid = str(r.get("id") or f"rule_{n}")
            data = _rule_from_yaml(r)
            s.add(RuleDef(id=rid, position=(n + 1) * 10, data=data))
            s.add(KnowledgeVersion(kind="rule", item_id=rid, version=1, data=data, action="seeded"))
        for d in _yaml(settings.config_dir / "dependencies.yaml"):
            data = _system_from_yaml(d)
            s.add(SystemDef(id=d["id"], data=data))
            s.add(KnowledgeVersion(kind="system", item_id=d["id"], version=1, data=data, action="seeded"))
        s.add(ControlSetting(key=SEED_KEY, value={"v": True}, updated_by="system"))
        audit(s, "system", "knowledge.seeded", "knowledge", "yaml")
    return True


GLOSSARY_MERGED_KEY = "glossary_merged"


def merge_glossary_once() -> int:
    """Turn each exception-glossary entry into a known-error card ("let the AI answer, with this meaning") once.
    The glossary entry is switched off afterwards, so the AI never gets the same meaning twice."""
    from genie_ai.db import GlossaryEntry

    made = 0
    with session_scope() as s:
        if s.get(ControlSetting, GLOSSARY_MERGED_KEY) is not None:
            return 0
        pos = int(s.scalar(select(func.max(RuleDef.position))) or 0)
        for g in s.scalars(select(GlossaryEntry).where(GlossaryEntry.active.is_(True)).order_by(GlossaryEntry.name)):
            rid = "EXPLAIN_" + re.sub(r"[^A-Za-z0-9_.\-]", "_", g.name.rsplit(".", 1)[-1])[:80]
            if s.get(RuleDef, rid) is not None:
                continue
            try:
                data = clean_rule({"action": "ai", "category": (g.category or "UNKNOWN").upper(), "meaning": g.meaning,
                                   "description": f"From the exception glossary: {g.name}",
                                   "l2_notes": f"Usual fix: {g.usual_fix}" if g.usual_fix else "",
                                   "match": {"exception_types": [g.name]}})
            except RuleError:
                continue
            pos += 10
            s.add(RuleDef(id=rid, position=pos, data=data, updated_by="system"))
            s.add(KnowledgeVersion(kind="rule", item_id=rid, version=1, data=data, action="from glossary"))
            g.active = False
            made += 1
        s.add(ControlSetting(key=GLOSSARY_MERGED_KEY, value={"v": True, "cards": made}, updated_by="system"))
        audit(s, "system", "knowledge.glossary_merged", "knowledge", "glossary", cards=made)
    return made


def load_rows() -> tuple[list[tuple[str, dict]], list[tuple[str, dict]]]:
    """(rules in order, systems) of the active items, as (id, data)."""
    with session_scope() as s:
        rules = [(r.id, dict(r.data)) for r in s.scalars(select(RuleDef).where(RuleDef.active.is_(True))
                                                        .order_by(RuleDef.position, RuleDef.id))]
        systems = [(x.id, dict(x.data)) for x in s.scalars(select(SystemDef).where(SystemDef.active.is_(True)))]
    return rules, systems


# ── compiling ─────────────────────────────────────────────────────────────────────────
def phrases_re(phrases: list[str]) -> re.Pattern | None:
    items = [p.strip() for p in phrases or [] if p and p.strip()]
    return re.compile("(?i)(?:" + "|".join(re.escape(p) for p in items) + ")") if items else None


def compile_match(m: dict) -> dict:
    """Patterns ready for matching: {"message": [re…], "text": [re…], ...}."""
    out = {"exception_types": [t for t in m.get("exception_types") or [] if t], "failure_type": m.get("failure_type", ""),
           "bots": [b for b in m.get("bots") or [] if b], "tasks": [t for t in m.get("tasks") or [] if t],
           "message": [], "text": []}
    for part in ("message", "text"):
        c = phrases_re(m.get(f"{part}_contains") or [])
        if c:
            out[part].append(c)
        if m.get(f"{part}_regex"):
            out[part].append(re.compile(m[f"{part}_regex"]))
    return out


def has_condition(m: dict) -> bool:
    return bool(m.get("exception_types") or m.get("message_contains") or m.get("message_regex")
                or m.get("text_contains") or m.get("text_regex") or m.get("failure_type"))


def _type_matches(exception_type: str, wanted: str) -> bool:
    if "." in wanted:
        return exception_type == wanted
    return exception_type == wanted or exception_type.endswith("." + wanted)


def matches(c: dict, *, exception_type: str, message: str, text: str, failure_type: str, bot: str,
            task: str = "") -> bool:
    """c = compile_match(...). All given conditions must hold; a match needs at least one real condition."""
    if c["bots"] and bot not in c["bots"]:
        return False
    if c["tasks"] and task not in c["tasks"]:
        return False
    if c["failure_type"] and (failure_type or "").upper() != c["failure_type"].upper():
        return False
    if c["exception_types"] and not any(_type_matches(exception_type or "", t) for t in c["exception_types"]):
        return False
    if any(not p.search(message or "") for p in c["message"]):
        return False
    if any(not p.search(text or message or "") for p in c["text"]):
        return False
    return bool(c["exception_types"] or c["message"] or c["text"] or c["failure_type"])


# ── validation (on every save) ────────────────────────────────────────────────────────
def _clean_list(v, name: str) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = [x for x in v.split("\n")]
    items = [str(x).strip() for x in v if str(x).strip()]
    if len(items) > MAX_ITEMS:
        raise RuleError(f"{name}: at most {MAX_ITEMS} entries")
    for x in items:
        if len(x) > MAX_PATTERN:
            raise RuleError(f"{name}: an entry is longer than {MAX_PATTERN} characters")
    return items


def _check_regex(value: str, name: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if len(value) > MAX_PATTERN:
        raise RuleError(f"{name}: longer than {MAX_PATTERN} characters")
    try:
        re.compile(value)
    except re.error as e:
        raise RuleError(f"{name}: not a valid regular expression ({e})") from e
    if re.search(r"\((?:[^()]|\\.)*[+*]\)[+*{]", value):  # (a+)+ style – can freeze on long text
        raise RuleError(f"{name}: nested repetition like (a+)+ can make intake hang – simplify the pattern")
    return value


def _no_personal_data(texts: list[str]) -> None:
    from genie_ai.masking.masker import LeakGate, get_masker

    found = LeakGate(get_masker()).scan("\n".join(t for t in texts if t))
    if found:
        raise RuleError("contains personal data (" + ", ".join(sorted({f.type for f in found}))
                        + ") – rules and messages are shown to users and written to Jira; use a general phrase")


def clean_match(m: dict) -> dict:
    m = m or {}
    out = {
        "exception_types": _clean_list(m.get("exception_types"), "Error type"),
        "message_contains": _clean_list(m.get("message_contains"), "Message contains"),
        "message_regex": _check_regex(m.get("message_regex", ""), "Message regex"),
        "text_contains": _clean_list(m.get("text_contains"), "Log contains"),
        "text_regex": _check_regex(m.get("text_regex", ""), "Log regex"),
        "failure_type": str(m.get("failure_type") or "").upper(),
        "bots": _clean_list(m.get("bots"), "Bots"),
        "tasks": _clean_list(m.get("tasks"), "Tasks"),
    }
    if out["failure_type"] not in FAILURE_TYPES:
        raise RuleError(f"Failure type must be one of {', '.join(x for x in FAILURE_TYPES if x)}")
    if not has_condition(out):
        raise RuleError("Give at least one condition (error type, message / log phrase, regex or failure type)")
    _no_personal_data(out["message_contains"] + out["text_contains"] + [out["message_regex"], out["text_regex"]])
    _not_slow(compile_match(out))
    return out


def _not_slow(c: dict) -> None:
    """Run the patterns over recent error texts; refuse a pattern that is slow (protects the intake)."""
    with session_scope() as s:
        texts = [m or "" for m in s.scalars(select(Incident.error_message).order_by(Incident.id.desc()).limit(200))]
    texts.append("x" * 5000 + "!")  # a long line without a match is where bad patterns blow up
    started = time.perf_counter()
    for t in texts:
        for p in c["message"] + c["text"]:
            p.search(t)
    if (time.perf_counter() - started) * 1000 > SLOW_MS * max(1, len(c["message"] + c["text"])):
        raise RuleError("the pattern is too slow on recent logs – make it more specific")


ACTIONS = ("answer", "access", "ai", "warning")  # tell the user how to fix it | request access | let the AI answer
# with this meaning | treat as a warning (the developers expect it). An outage is a system (Systems & outages); a bot
# defect is an "answer" card in category BOT_DEFECT (Genie support is told).


def clean_rule(data: dict) -> dict:
    action = data.get("action") if data.get("action") in ACTIONS else "answer"
    default_cat = {"warning": "BOT_DEFECT", "access": "ACCESS", "ai": "UNKNOWN"}.get(action, "")
    cat = str(data.get("category", "") or default_cat).upper()
    if action == "access":
        cat = "ACCESS"
    if cat not in CATEGORIES:
        raise RuleError(f"Category must be one of {', '.join(CATEGORIES)}")
    out = {"description": str(data.get("description", ""))[:300], "category": cat,
           "title": str(data.get("title", ""))[:200], "message": str(data.get("message", ""))[:1500],
           "user_steps": _clean_list(data.get("user_steps"), "Steps")[:5], "rerun_safe": bool(data.get("rerun_safe")),
           "dependency": str(data.get("dependency", ""))[:100], "on_correlation": str(data.get("on_correlation", "")).upper(),
           "action": action, "match": clean_match(data.get("match") or {}),
           "meaning": str(data.get("meaning", "")).strip()[:500], "l2_notes": str(data.get("l2_notes", "")).strip()[:1000],
           "access_needed": str(data.get("access_needed", "")).strip()[:200]}
    if action == "access" and not out["access_needed"]:
        raise RuleError("Say what access is needed (e.g. 'IM bot – MF Task' or 'Business drive \\\\share\\Ops')")
    if action == "ai" and not out["meaning"]:
        raise RuleError("Say what the error means – the AI uses it to answer")
    if action == "warning" and out["match"]["failure_type"] in ("HANG", "CRASH", "KILLED"):
        raise RuleError("A hang, crash or killed run always stopped the bot – it cannot be treated as a warning")
    _no_personal_data([out["title"], out["message"], *out["user_steps"], out["meaning"], out["access_needed"]])
    return out


def clean_system(data: dict) -> dict:
    out = {"name": str(data.get("name", "")).strip()[:100], "owner_team": str(data.get("owner_team", ""))[:100],
           "owner_email": str(data.get("owner_email", "")).strip()[:200],
           "used_by": _clean_list(data.get("used_by"), "Used by"),
           "contains": _clean_list(data.get("contains"), "Log contains"),
           "regex": [_check_regex(x, "Regex") for x in _clean_list(data.get("regex"), "Regex")],
           "needs_correlation": bool(data.get("needs_correlation")),
           "outage_contacts": [x.lower() for x in _clean_list(data.get("outage_contacts"), "Outage contacts")],
           "user_message": str(data.get("user_message", ""))[:1000],
           "user_steps": _clean_list(data.get("user_steps"), "Steps")[:5]}
    if not out["name"]:
        raise RuleError("Give the system a name")
    if out["owner_email"] and "@" not in out["owner_email"]:
        raise RuleError("Owner email is not an email address")
    _no_personal_data(out["contains"] + out["regex"] + [out["user_message"], *out["user_steps"]])
    if out["contains"] or out["regex"]:
        _not_slow({"message": [], "text": [p for p in [phrases_re(out["contains"])] if p]
                   + [re.compile(x) for x in out["regex"]]})
    return out


# ── saving (versions + audit + reload) ────────────────────────────────────────────────
def _reload() -> None:
    from genie_ai.triage.knowledge import get_knowledge

    get_knowledge(get_settings(), reload=True)


def save(kind: str, item_id: str, data: dict, actor: str, active: bool = True, position: int | None = None,
         action: str = "") -> dict:
    if not _ID.match(item_id or ""):
        raise RuleError("ID: 2–100 letters, digits, - _ . (no spaces)")
    model = RuleDef if kind == "rule" else SystemDef
    clean = clean_rule(data) if kind == "rule" else clean_system(data)
    with session_scope() as s:
        row = s.get(model, item_id)
        new = row is None
        if new:
            row = model(id=item_id, data=clean, active=active, version=1, updated_by=actor)
            if kind == "rule":
                row.position = position if position is not None else (
                    (s.scalar(select(func.max(RuleDef.position))) or 0) + 10)
            s.add(row)
        else:
            row.data, row.active, row.version = clean, active, row.version + 1
            row.updated_by, row.updated_at = actor, utcnow()
            if kind == "rule" and position is not None:
                row.position = position
        s.add(KnowledgeVersion(kind=kind, item_id=item_id, version=row.version, data=clean, active=active,
                               action=action or ("created" if new else "saved"), changed_by=actor))
        audit(s, actor, f"{kind}.{'created' if new else 'saved'}", kind, item_id, version=row.version, active=active)
        version = row.version
    _reload()
    return {"id": item_id, "version": version, "active": active}


def set_active(kind: str, item_id: str, active: bool, actor: str) -> dict:
    model = RuleDef if kind == "rule" else SystemDef
    with session_scope() as s:
        row = s.get(model, item_id)
        if row is None:
            raise RuleError("not found")
        row.active, row.version, row.updated_by, row.updated_at = active, row.version + 1, actor, utcnow()
        s.add(KnowledgeVersion(kind=kind, item_id=item_id, version=row.version, data=row.data, active=active,
                               action="enabled" if active else "disabled", changed_by=actor))
        audit(s, actor, f"{kind}.{'enabled' if active else 'disabled'}", kind, item_id)
    _reload()
    return {"id": item_id, "active": active}


def restore(kind: str, item_id: str, version: int, actor: str) -> dict:
    with session_scope() as s:
        v = s.scalar(select(KnowledgeVersion).where(KnowledgeVersion.kind == kind, KnowledgeVersion.item_id == item_id,
                                                    KnowledgeVersion.version == version))
        if v is None:
            raise RuleError("version not found")
        data, active = dict(v.data), v.active
    return save(kind, item_id, data, actor, active=active, action="restored")


def reorder(ids: list[str], actor: str) -> None:
    with session_scope() as s:
        for n, rid in enumerate(ids):
            row = s.get(RuleDef, rid)
            if row is not None:
                row.position = (n + 1) * 10
        audit(s, actor, "rule.reordered", "rule", "", order=ids[:200])
    _reload()


def history(kind: str, item_id: str) -> list[dict]:
    with session_scope() as s:
        return [{"version": v.version, "action": v.action, "active": v.active, "changed_by": v.changed_by, "at": v.at,
                 "data": v.data}
                for v in s.scalars(select(KnowledgeVersion).where(KnowledgeVersion.kind == kind,
                                                                  KnowledgeVersion.item_id == item_id)
                                   .order_by(KnowledgeVersion.version.desc()).limit(50))]


# ── test a condition against recent incidents ─────────────────────────────────────────
def test_match(match: dict, days: int = 30, limit: int = 2000) -> dict:
    """Which recent incidents a condition would match, and who answered them today."""
    from datetime import timedelta

    from genie_ai.db import Run

    m = clean_match(match)
    c = compile_match(m)
    since = utcnow() - timedelta(days=days)
    with session_scope() as s:
        rows = s.execute(select(Incident, Run.failure_type).join(Run, Run.run_id == Incident.run_id)
                         .where(Incident.created_at >= since, Run.origin != "replay")
                         .order_by(Incident.id.desc()).limit(limit)).all()
        hits = []
        for i, ft in rows:
            text = "\n".join([i.error_message or "", *((i.evidence or {}).get("frames") or [])])
            if matches(c, exception_type=i.exception_type or "", message=i.error_message or "", text=text,
                       failure_type=ft or "", bot=i.bot, task=i.task or ""):
                hits.append({"id": i.id, "created_at": i.created_at, "bot": i.bot, "task": i.task or "",
                             "source": i.source, "title": (i.decision or {}).get("title", ""),
                             "answered_by": (i.decision or {}).get("answered_by", "")})
    by_source: dict[str, int] = {}
    for h in hits:
        by_source[h["source"]] = by_source.get(h["source"], 0) + 1
    warning = ""
    if not hits:
        warning = "matches none of the incidents of the last 30 days – check the conditions"
    elif len(hits) > 200 or (rows and len(hits) > 0.5 * len(rows) and len(rows) >= 20):
        warning = f"matches {len(hits)} of {len(rows)} recent incidents – very broad; make it more specific"
    return {"checked": len(rows), "matched": len(hits), "by_source": by_source, "warning": warning,
            "incidents": hits[:50], "match": m}


# ── export / import (UAT → PROD) ──────────────────────────────────────────────────────
def export_all() -> dict:
    with session_scope() as s:
        return {"format": "genie-knowledge-v1", "exported_at": utcnow().isoformat(),
                "rules": [{"id": r.id, "position": r.position, "active": r.active, "data": r.data}
                          for r in s.scalars(select(RuleDef).order_by(RuleDef.position))],
                "systems": [{"id": x.id, "active": x.active, "data": x.data} for x in s.scalars(select(SystemDef))]}


def import_all(doc: dict, actor: str, apply: bool = False) -> dict:
    """Preview (apply=False) or apply an export. Every item is validated like a save from the console."""
    if (doc or {}).get("format") != "genie-knowledge-v1":
        raise RuleError("not a Genie knowledge export")
    with session_scope() as s:
        cur = {("rule", r.id): r.data for r in s.scalars(select(RuleDef))}
        cur |= {("system", x.id): x.data for x in s.scalars(select(SystemDef))}
    changes = []
    for kind, items in (("system", doc.get("systems") or []), ("rule", doc.get("rules") or [])):
        for it in items:
            clean = clean_rule(it["data"]) if kind == "rule" else clean_system(it["data"])
            old = cur.get((kind, it["id"]))
            if old is not None and kind == "rule":
                try:
                    old = clean_rule(old)  # cards saved before new fields existed compare equal to their export
                except RuleError:
                    pass
            if old != clean:
                changes.append({"kind": kind, "id": it["id"], "change": "new" if old is None else "changed"})
                if apply:
                    save(kind, it["id"], clean, actor, active=bool(it.get("active", True)),
                         position=it.get("position"), action="imported")
    return {"applied": apply, "changes": changes}


def draft_rule(inc, answer: dict | None = None) -> dict:
    """A rule draft from an incident: its error type and the stable part of its (masked) message. L2 edits it."""
    d = answer or inc.decision or {}
    msg = re.sub(r"<[A-Z_]+_\d+>|\d+", " ", inc.error_message or "")
    phrase = max(re.split(r"\s{2,}|[:;'\"()\[\]]", msg), key=len, default="").strip()[:120]
    etype = (inc.exception_type or "").rsplit(".", 1)[-1]
    draft = {"category": inc.category if inc.category in CATEGORIES else "UNKNOWN",
             "title": d.get("title", ""), "message": d.get("message", ""),
             "user_steps": list(d.get("user_steps") or [])[:5], "rerun_safe": bool(d.get("rerun_safe")),
             "description": f"Created from incident #{inc.id}",
             "match": {"exception_types": [etype] if etype else [],
                       "message_contains": [phrase] if len(phrase) >= 8 else [], "message_regex": "",
                       "text_contains": [], "text_regex": "", "failure_type": "", "bots": [inc.bot],
                       "tasks": [inc.task] if inc.task else []}}
    rid = re.sub(r"[^A-Za-z0-9_]+", "_", f"{etype or 'rule'}_{inc.id}").strip("_").upper()[:60]
    return {"id": rid, "data": draft}


# ── new built-in rules (once per rule-set version) ───────────────────────────────────────
BUILTIN_KEY = "builtin_rules_v4"  # bump when config/rules.yaml gains rules


def add_new_builtin_rules(settings: Settings) -> list[str]:
    """Add the built-in rules whose id is not in the database yet – each right after the built-in rule it follows in
    config/rules.yaml, keeping L2's own order. Existing rules (edited or not) are never changed; a rule L2 deleted
    or switched off stays that way because its id exists. Returns the ids added."""
    with session_scope() as s:
        if s.get(ControlSetting, BUILTIN_KEY) is not None:
            return []
        rows = list(s.scalars(select(RuleDef).order_by(RuleDef.position, RuleDef.id)))
        have = {r.id for r in rows}
        order = [r.id for r in rows]
        added = []
        prev = None
        for n, r in enumerate(_yaml(settings.config_dir / "rules.yaml")):
            rid = str(r.get("id") or f"rule_{n}")
            if rid not in have:
                data = _rule_from_yaml(r)
                at = order.index(prev) + 1 if prev in order else (0 if prev is None else len(order))
                order.insert(at, rid)
                s.add(RuleDef(id=rid, position=0, data=data))
                s.add(KnowledgeVersion(kind="rule", item_id=rid, version=1, data=data, action="built-in added"))
                have.add(rid)
                added.append(rid)
            prev = rid
        if added:
            s.flush()
            for n, rid in enumerate(order):
                row = s.get(RuleDef, rid)
                if row is not None:
                    row.position = (n + 1) * 10
            audit(s, "system", "knowledge.builtin_added", "knowledge", "rules", ids=added)
        s.add(ControlSetting(key=BUILTIN_KEY, value={"added": added}, updated_by="system"))
    return added


# ── plain-language wording of the built-in texts (once per text version) ───────────────
TEXTS_KEY = "knowledge_texts_v4"  # bump when the YAML user texts are reworded


def refresh_unedited_texts(settings: Settings) -> int:
    """Rules and systems L2 never edited (still the seeded version) take the reworded YAML texts once.
    Anything L2 changed in the console is left alone. Returns how many items were reworded."""
    changed = 0
    with session_scope() as s:
        if s.get(ControlSetting, TEXTS_KEY) is not None:
            return 0
        yaml_rules = {str(r.get("id")): _rule_from_yaml(r) for r in _yaml(settings.config_dir / "rules.yaml") if r.get("id")}
        # never edited by L2 = still written by "system" (seeded, or reworded by an earlier text version)
        for row in s.scalars(select(RuleDef).where(RuleDef.updated_by == "system")):
            new = yaml_rules.get(row.id)
            if not new:
                continue
            data = dict(row.data)
            texts = {k: new[k] for k in ("title", "message", "user_steps")}
            if all(data.get(k) == v for k, v in texts.items()):
                continue
            data.update(texts)
            row.data, row.version = data, row.version + 1
            s.add(KnowledgeVersion(kind="rule", item_id=row.id, version=row.version, data=data, action="reworded"))
            changed += 1
        s.add(ControlSetting(key=TEXTS_KEY, value={"changed": changed}, updated_by="system"))
        if changed:
            audit(s, "system", "knowledge.reworded", "knowledge", "plain-language", items=changed)
    return changed
