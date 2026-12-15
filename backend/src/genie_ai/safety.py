"""Prompt-injection screen for bot log text, before any of it is sent to the AI.

Log text is already passed to the AI as data inside <incident> tags, never as instructions. This screen adds a second
line of defence: text that tries to address the AI ("ignore previous instructions", "you are now…") is not sent at
all – the run goes to L2 with a note instead. Conservative patterns only, so normal .NET errors never trip it.
"""

from __future__ import annotations

import re

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("ignore instructions", re.compile(r"\b(ignore|disregard|forget)\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|earlier|system)\s+(instructions?|prompts?|rules?)", re.I)),
    ("role change", re.compile(r"\byou\s+are\s+now\s+(a|an|the)\b|\bact\s+as\s+(a|an|the)\s+\w+\s+(assistant|ai|model)\b", re.I)),
    ("prompt tags", re.compile(r"</?\s*(system|assistant|incident)\s*>|\[/?INST\]|<\|im_(start|end)\|>", re.I)),
    ("reveal prompt", re.compile(r"\b(reveal|print|show|repeat)\s+(your|the)\s+(system\s+)?(prompt|instructions)\b", re.I)),
    ("override answer", re.compile(r"\b(respond|answer|reply)\s+(only\s+)?with\s+['\"]?(category|confidence)\b", re.I)),
]


def injection_hits(*texts: str) -> list[str]:
    """Names of the patterns found (empty = clean)."""
    joined = "\n".join(t for t in texts if t)[:200_000]
    return [name for name, rx in PATTERNS if rx.search(joined)]
