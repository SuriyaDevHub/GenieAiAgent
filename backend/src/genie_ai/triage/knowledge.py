"""Known-error rules and the dependency registry (config/rules.yaml, config/dependencies.yaml)."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from genie_ai.config import Settings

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
    exception_types: list[str] = field(default_factory=list)
    message_re: re.Pattern | None = None
    text_re: re.Pattern | None = None
    failure_type: str = ""
    bots: list[str] = field(default_factory=list)


@dataclass
class Dependency:
    id: str
    name: str
    owner_team: str = ""
    owner_email: str = ""
    used_by_bots: list[str] = field(default_factory=list)
    evidence: list[re.Pattern] = field(default_factory=list)
    also_requires_correlation: bool = False

    def used_by(self, bot: str, task: str = "") -> bool:
        """used_by_bots entries are a bot ("IM") or one task of it ("IM/DMDS Bond Set-up"); empty = every bot."""
        if not self.used_by_bots:
            return True
        names = {b.lower() for b in self.used_by_bots}
        return bot.lower() in names or (bool(task) and f"{bot}/{task}".lower() in names)

    def evidence_in(self, raw_text: str) -> bool:
        return any(p.search(raw_text) for p in self.evidence)


def _type_matches(exception_type: str, wanted: str) -> bool:
    if "." in wanted:
        return exception_type == wanted
    return exception_type == wanted or exception_type.endswith("." + wanted)


def _load_rules(path: Path) -> list[Rule]:
    if not path.exists():
        return []
    rules: list[Rule] = []
    seen: set[str] = set()
    for i, r in enumerate(yaml.safe_load(path.read_text(encoding="utf-8")) or []):
        rid = str(r.get("id") or f"rule_{i}")
        if rid in seen:
            raise ValueError(f"rules.yaml: duplicate id {rid}")
        seen.add(rid)
        cat = str(r.get("category", "")).upper()
        if cat not in CATEGORIES:
            raise ValueError(f"rules.yaml: rule {rid} has unknown category {cat!r}")
        m = r.get("match") or {}
        types = m.get("exception_type") or []
        rules.append(Rule(
            id=rid, category=cat, title=r.get("title", ""), message=r.get("message", ""),
            user_steps=list(r.get("user_steps") or []), rerun_safe=bool(r.get("rerun_safe", False)),
            dependency=r.get("dependency", ""), on_correlation=str(r.get("on_correlation", "")).upper(),
            description=r.get("description", ""),
            exception_types=[types] if isinstance(types, str) else list(types),
            message_re=re.compile(m["message_regex"]) if m.get("message_regex") else None,
            text_re=re.compile(m["text_regex"]) if m.get("text_regex") else None,
            failure_type=m.get("failure_type", ""), bots=list(m.get("bots") or []),
        ))
    return rules


def _load_dependencies(path: Path) -> list[Dependency]:
    if not path.exists():
        return []
    out = []
    for d in yaml.safe_load(path.read_text(encoding="utf-8")) or []:
        out.append(Dependency(
            id=d["id"], name=d.get("name", d["id"]), owner_team=d.get("owner_team", ""),
            owner_email=d.get("owner_email", ""),
            used_by_bots=list(d.get("used_by_bots") or []),
            evidence=[re.compile(e) for e in d.get("evidence") or []],
            also_requires_correlation=bool(d.get("also_requires_correlation", False)),
        ))
    return out


class Knowledge:
    def __init__(self, rules: list[Rule], dependencies: list[Dependency]):
        self.rules = rules
        self.dependencies = {d.id: d for d in dependencies}

    def match_rule(self, *, exception_type: str, message: str, text: str, failure_type: str, bot: str) -> Rule | None:
        for r in self.rules:
            if r.bots and bot not in r.bots:
                continue
            if r.failure_type and failure_type.upper() != r.failure_type.upper():
                continue
            if r.exception_types and not any(_type_matches(exception_type, t) for t in r.exception_types):
                continue
            if r.message_re and not r.message_re.search(message):
                continue
            if r.text_re and not r.text_re.search(text):
                continue
            if r.exception_types or r.message_re or r.text_re or r.failure_type:
                return r
        return None


_lock = threading.Lock()
_knowledge: Knowledge | None = None


def get_knowledge(settings: Settings, reload: bool = False) -> Knowledge:
    global _knowledge
    with _lock:
        if _knowledge is None or reload:
            _knowledge = Knowledge(_load_rules(settings.config_dir / "rules.yaml"),
                                   _load_dependencies(settings.config_dir / "dependencies.yaml"))
        return _knowledge
