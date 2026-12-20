"""What a Genie log says about its run, from the level after the timestamp (Genie team convention, Dec 2026):

  [ERROR] / [FATAL]       → a user-end issue: a user incident (the run failed, or finished partly)
  [WARN] / [WARNING]      → a code issue that did not stop the run: a code finding for L2, never a user incident
  [WARNING] [DATA] …      → an input-data problem the bot carried on with (e.g. duplicate ISINs): a data warning,
                            shown to L2 in the console only (no incident, no email); untagged legacy lines count as
                            data warnings when they match one of the keywords L2 keeps in the console
  "Bot Run Completed",
  "Partially Completed" … → the bot reached its end; with [ERROR] lines that is a partial success

An [ERROR] line that matches a known-error rule set to "Treat as a warning" (an exception the developers expect) counts
as a code warning instead – it is recorded as a code finding and never makes an incident on its own. If the bot stopped
(no completion line), the run is still a failure: a warning rule never hides a run that did not finish.

Only the level counts – the words "error" or "exception" inside a message do not make a run fail.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from genie_ai.parsing.log_parser import ERROR_LEVELS, Record, split_records

COMPLETED_RE = re.compile(
    r"\b(?:partially\s+completed|(?:bot\s+run|bot|run|process|task|automation|execution|job)\s+(?:has\s+)?(?:been\s+)?"
    r"(?:(?:successfully|partially)\s+)?(?:completed|finished|complete)(?:\s+(?:successfully|partially))?)\b",
    re.IGNORECASE)
WARN_LEVELS = {"WARN"}
DATA_TAG_RE = re.compile(r"^\s*\[\s*DATA\s*\]\s*[:|-]?\s*", re.IGNORECASE)


@dataclass
class LogOutcome:
    kind: str  # clean | warnings | error
    completed: bool = False  # the bot reached its end ("Bot Run Completed", "Partially Completed", …)
    errors: list[Record] = field(default_factory=list)
    warnings: list[Record] = field(default_factory=list)  # code warnings
    data_warnings: list[Record] = field(default_factory=list)  # [WARNING] [DATA] – input problems, bot carried on
    expected: dict[str, int] = field(default_factory=dict)  # rule id → [ERROR] lines treated as warnings
    expected_lines: set[int] = field(default_factory=set)

    @property
    def partial(self) -> bool:
        """[ERROR] lines, but the run finished: some items failed."""
        return self.kind == "error" and self.completed

    @property
    def is_error(self) -> bool:
        return self.kind == "error"


def is_data_warning(message: str, keywords: list[str] | None = None) -> bool:
    if DATA_TAG_RE.match(message or ""):
        return True
    low = (message or "").lower()
    return any(k and k.lower() in low for k in (keywords or []))


def strip_data_tag(text: str) -> str:
    return DATA_TAG_RE.sub("", text or "", count=1)


def _expected_rule(r: Record, bot: str, task: str, knowledge) -> str:
    from genie_ai.parsing.dotnet_trace import extract_exception

    exc = extract_exception(r.full_text, [])
    rule = knowledge.expected(exception_type=exc.type if exc else "", message=exc.message if exc else r.message,
                              text=r.full_text, bot=bot, task=task)
    return rule.id if rule else ""


def classify(text: str, data_keywords: list[str] | None = None, *, bot: str = "", task: str = "",
             knowledge=None) -> LogOutcome:
    if data_keywords is None:
        from genie_ai import data_warnings

        data_keywords = data_warnings.keywords()
    records, _ = split_records(text)
    errors = [r for r in records if r.level in ERROR_LEVELS]
    warns = [r for r in records if r.level in WARN_LEVELS]
    data = [r for r in warns if is_data_warning(r.message, data_keywords)]
    code = [r for r in warns if r not in data]
    completed = any(COMPLETED_RE.search(r.message) for r in records if r.level not in ERROR_LEVELS)
    expected: dict[str, int] = {}
    expected_lines: set[int] = set()
    if errors and completed:  # only a run that finished can have its errors treated as expected warnings
        if knowledge is None:
            try:
                from genie_ai.config import get_settings
                from genie_ai.triage.knowledge import get_knowledge

                knowledge = get_knowledge(get_settings())
            except Exception:  # noqa: BLE001 – no rules available: every [ERROR] counts
                knowledge = None
        if knowledge is not None and any(r.action == "warning" for r in knowledge.rules):
            keep = []
            for r in errors:
                rid = _expected_rule(r, bot, task, knowledge)
                if rid:
                    expected[rid] = expected.get(rid, 0) + 1
                    expected_lines.add(r.line_no)
                    code.append(r)
                else:
                    keep.append(r)
            errors = keep
            code.sort(key=lambda r: r.line_no)
    kind = "error" if errors else "warnings" if (warns or code) else "clean"
    return LogOutcome(kind=kind, completed=completed, errors=errors, warnings=code, data_warnings=data,
                      expected=expected, expected_lines=expected_lines)
