"""What a Genie log says about its run, from the level after the timestamp (Genie team convention, Dec 2026):

  [ERROR] / [FATAL]       → a user-end issue: a user incident (the run failed, or finished partly)
  [WARN] / [WARNING]      → a code issue that did not stop the run: a code finding for L2, never a user incident
  "Bot Run Completed",
  "Partially Completed" … → the bot reached its end; with [ERROR] lines that is a partial success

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


@dataclass
class LogOutcome:
    kind: str  # clean | warnings | error
    completed: bool = False  # the bot reached its end ("Bot Run Completed", "Partially Completed", …)
    errors: list[Record] = field(default_factory=list)
    warnings: list[Record] = field(default_factory=list)

    @property
    def partial(self) -> bool:
        """[ERROR] lines, but the run finished: some items failed."""
        return self.kind == "error" and self.completed

    @property
    def is_error(self) -> bool:
        return self.kind == "error"


def classify(text: str) -> LogOutcome:
    records, _ = split_records(text)
    errors = [r for r in records if r.level in ERROR_LEVELS]
    warnings = [r for r in records if r.level in WARN_LEVELS]
    completed = any(COMPLETED_RE.search(r.message) for r in records if r.level not in ERROR_LEVELS)
    kind = "error" if errors else "warnings" if warnings else "clean"
    return LogOutcome(kind=kind, completed=completed, errors=errors, warnings=warnings)
