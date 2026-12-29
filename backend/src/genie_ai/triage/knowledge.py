"""Known-error rules and the system (dependency) registry.

They live in the database and are edited by L2 in the console (genie_ai.rules_store). config/rules.yaml and
config/dependencies.yaml are the one-time seed; when the database cannot be read (unit tests without a database),
the YAML files are used directly.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field

from genie_ai.config import Settings

log = logging.getLogger(__name__)

CATEGORIES = ("EXTERNAL_DEPENDENCY", "ENVIRONMENT", "ACCESS", "DATA", "BOT_DEFECT", "UNKNOWN")


@dataclass
class Rule:
    id: str
    category: str
    title: str = ""
    message: str = ""
    user_steps: list[str] = field(default_factory=list)
    rerun_safe: bool = False
    dependency: str = ""
    on_correlation: str = ""
    description: str = ""
    match: dict = field(default_factory=dict)  # as stored (see rules_store)
    compiled: dict = field(default_factory=dict)
    action: str = "answer"  # answer | access (request access) | ai (only explains it to the AI) | warning (expected)
    meaning: str = ""  # one line for L2 and the AI (the old exception glossary)
    access_needed: str = ""

    @property
    def exception_types(self) -> list[str]:
        return list(self.match.get("exception_types") or [])

    @property
    def failure_type(self) -> str:
        return self.match.get("failure_type", "")

    @property
    def bots(self) -> list[str]:
        return list(self.match.get("bots") or [])


@dataclass
class Dependency:
    id: str
    name: str
    owner_team: str = ""
    owner_email: str = ""
    used_by_bots: list[str] = field(default_factory=list)
    evidence: list[re.Pattern] = field(default_factory=list)
    also_requires_correlation: bool = False
    outage_contacts: list[str] = field(default_factory=list)
    user_message: str = ""
    user_steps: list[str] = field(default_factory=list)
    data: dict = field(default_factory=dict)

    def used_by(self, bot: str, task: str = "") -> bool:
        """used_by entries are a bot ("IM") or one task of it ("IM/DMDS Bond Set-up"); empty = every bot."""
        if not self.used_by_bots:
            return True
        names = {b.lower() for b in self.used_by_bots}
        return bot.lower() in names or (bool(task) and f"{bot}/{task}".lower() in names)

    def evidence_in(self, raw_text: str) -> bool:
        return any(p.search(raw_text) for p in self.evidence)

    def may_declare(self, user_id: str) -> bool:
        return bool(user_id) and user_id.lower() in {c.lower() for c in self.outage_contacts}


def make_rule(rid: str, data: dict) -> Rule:
    from genie_ai.rules_store import compile_match

    cat = str(data.get("category", "")).upper()
    if cat not in CATEGORIES:
        raise ValueError(f"rule {rid} has unknown category {cat!r}")
    m = data.get("match") or {}
    return Rule(id=rid, category=cat, title=data.get("title", ""), message=data.get("message", ""),
                user_steps=list(data.get("user_steps") or []), rerun_safe=bool(data.get("rerun_safe")),
                dependency=data.get("dependency", ""), on_correlation=str(data.get("on_correlation", "")).upper(),
                description=data.get("description", ""), match=m, compiled=compile_match(m),
                action=data.get("action") if data.get("action") in ("answer", "access", "ai", "warning") else "answer",
                meaning=data.get("meaning", ""), access_needed=data.get("access_needed", ""))


def make_dependency(did: str, data: dict) -> Dependency:
    from genie_ai.rules_store import phrases_re

    ev = [p for p in [phrases_re(data.get("contains") or [])] if p] + [re.compile(x) for x in data.get("regex") or []]
    return Dependency(id=did, name=data.get("name") or did, owner_team=data.get("owner_team", ""),
                      owner_email=data.get("owner_email", ""), used_by_bots=list(data.get("used_by") or []),
                      evidence=ev, also_requires_correlation=bool(data.get("needs_correlation")),
                      outage_contacts=list(data.get("outage_contacts") or []),
                      user_message=data.get("user_message", ""), user_steps=list(data.get("user_steps") or []),
                      data=data)


class Knowledge:
    def __init__(self, rules: list[Rule], dependencies: list[Dependency], source: str = "database"):
        self.rules = rules
        self.dependencies = {d.id: d for d in dependencies}
        self.source = source

    def match_rule(self, *, exception_type: str, message: str, text: str, failure_type: str, bot: str,
                   task: str = "") -> Rule | None:
        from genie_ai.rules_store import matches

        for r in self.rules:
            if r.action in ("answer", "access") and matches(r.compiled, exception_type=exception_type, message=message, text=text,
                                                failure_type=failure_type, bot=bot, task=task):
                return r
        return None

    def expected(self, *, exception_type: str, message: str, text: str, bot: str = "", task: str = "") -> Rule | None:
        """A "treat as a warning" rule this error line matches (an exception the developers expect)."""
        from genie_ai.rules_store import matches

        for r in self.rules:
            if r.action == "warning" and matches(r.compiled, exception_type=exception_type, message=message,
                                                 text=text, failure_type="", bot=bot, task=task):
                return r
        return None

    def meanings(self, *, exception_type: str, text: str, bot: str = "", task: str = "") -> list[dict]:
        """What known-error cards say the error means (any action), for the AI – the old exception glossary."""
        from genie_ai.rules_store import matches

        out = []
        for r in self.rules:
            if r.meaning and matches(r.compiled, exception_type=exception_type, message=text, text=text,
                                     failure_type="", bot=bot, task=task):
                out.append({"type": ", ".join(r.exception_types) or r.id, "meaning": r.meaning,
                            **({"usual_fix": "; ".join(r.user_steps)} if r.user_steps else {}),
                            "usual_category": r.category})
        return out[:5]


def _from_yaml(settings: Settings) -> Knowledge:
    from genie_ai.rules_store import _rule_from_yaml, _system_from_yaml, _yaml

    rules, seen = [], set()
    for i, r in enumerate(_yaml(settings.config_dir / "rules.yaml")):
        rid = str(r.get("id") or f"rule_{i}")
        if rid in seen:
            raise ValueError(f"rules.yaml: duplicate id {rid}")
        seen.add(rid)
        rules.append(make_rule(rid, _rule_from_yaml(r)))
    deps = [make_dependency(d["id"], _system_from_yaml(d)) for d in _yaml(settings.config_dir / "dependencies.yaml")]
    return Knowledge(rules, deps, source="yaml")


def _from_db(settings: Settings) -> Knowledge:
    from genie_ai.rules_store import (
        add_new_builtin_rules,
        load_rows,
        merge_glossary_once,
        refresh_unedited_texts,
        seed_if_needed,
    )

    seed_if_needed(settings)
    refresh_unedited_texts(settings)
    add_new_builtin_rules(settings)
    try:
        merge_glossary_once()
    except Exception as e:  # noqa: BLE001 – the glossary still works as it was
        log.warning("glossary not merged into known-error cards: %s", type(e).__name__)
    rule_rows, system_rows = load_rows()
    rules = []
    for rid, data in rule_rows:
        try:
            rules.append(make_rule(rid, data))
        except (ValueError, re.error) as e:  # never let one broken row stop the intake
            log.error("rule %s skipped: %s", rid, e)
    deps = []
    for did, data in system_rows:
        try:
            deps.append(make_dependency(did, data))
        except re.error as e:
            log.error("system %s skipped: %s", did, e)
    return Knowledge(rules, deps)


_lock = threading.Lock()
_knowledge: Knowledge | None = None


def get_knowledge(settings: Settings, reload: bool = False) -> Knowledge:
    global _knowledge
    with _lock:
        if _knowledge is None or reload:
            try:
                _knowledge = _from_db(settings)
            except Exception as e:  # noqa: BLE001 – no database yet (unit tests, first start before init_db)
                log.warning("rules from the database not available (%s) – using the YAML files", type(e).__name__)
                _knowledge = _from_yaml(settings)
        return _knowledge
