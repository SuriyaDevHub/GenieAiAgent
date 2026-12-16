"""Split a Jira description into Problem / Cause / Resolution sections.

The Genie team writes tickets as::

    Problem statement: <what went wrong>
    Resolution description: <what was done>      ← filled in when the ticket is resolved / moved to Done

Real tickets vary, so the headings are matched loosely: any letter case, with or without ':' / '-' / '–',
as a heading on its own line, after list numbering or bullets, or inline ("… Root cause: …"). Jira markup
(h3., *bold*) is already removed by ``clean_jira_markup`` before this runs.

Headings that are NOT one of the three ("Impact", "Steps to reproduce", "Resolution date" …) end the previous
section, so their text is never taken as the fix. Template placeholders ("TBD", "NA", "to be updated") count as
empty. No AI, no cost.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Longest first inside each list is not required – the combined pattern sorts by length.
PROBLEM = [
    "problem statement", "problem description", "error description / problem statement", "issue / error description",
    "error / issue description", "issue observed", "error observed", "error details / description", "problem / issue",
    "issue reported", "reported issue", "error reported", "failure description", "incident description", "problem details", "problem summary", "issue description",
    "issue statement", "issue details", "issue summary", "error description", "error details", "error message",
    "observed behaviour", "observed behavior", "actual behaviour", "actual behavior", "what happened", "symptoms",
    "symptom", "problem", "issue", "description", "details",
]
CAUSE = [
    "l2 rca", "l2 root cause", "rca details", "root cause details", "root cause identified", "root cause / reason",
    "cause analysis", "rca / root cause", "reason for error", "reason for the error", "cause of failure", "root cause analysis", "root cause", "rca", "cause of the issue", "cause of issue", "reason for failure",
    "reason for the failure", "reason for the issue", "failure reason", "cause", "reason", "analysis", "findings",
    "investigation",
]
RESOLUTION = [
    "l2 resolution", "resolution description", "resolution / workaround", "fix / workaround", "workaround / fix",
    "resolution / fix", "fix / resolution", "workaround provided", "workaround applied", "solution provided", "resolution details", "resolution steps", "resolution provided", "resolution summary",
    "resolution notes", "resolution comments", "fix description", "fix details", "fix applied", "fix provided",
    "steps to resolve", "steps taken", "steps followed", "action taken", "actions taken", "action performed",
    "how it was fixed", "how it was resolved", "corrective action", "corrective actions", "remediation",
    "permanent fix", "temporary fix", "workaround", "solution", "resolution", "fix",
]
OTHER = [  # end the previous section; never used
    # Genie AI tickets: the AI's own guess and the L1 resolution must never come back as a fix / root cause
    "ai-rca", "ai rca", "l1 resolution provided", "l1 resolution", "log or logs file path", "log file paths",
    "log file path", "logs file path", "genie reference",
    "steps to reproduce", "steps to replicate", "reproduction steps", "business impact", "impact", "environment",
    "expected result", "expected behaviour", "expected behavior", "actual result", "attachments", "attachment",
    "priority", "severity", "affected users", "users affected", "reported by", "resolution date", "resolved date",
    "resolved by", "assignee", "next steps", "logs", "log file", "screenshot", "screenshots", "bot name", "task name",
    "run id", "error screenshot", "frequency", "links", "log excerpt",
]
# "Resolution / workaround" etc.: "/" inside a heading is matched with optional spaces around it
WORKAROUND = {"workaround", "temporary fix", "workaround provided", "workaround applied", "temporary workaround",
              "interim fix", "interim workaround"}
KIND = {**{h: "problem" for h in PROBLEM}, **{h: "cause" for h in CAUSE},
        **{h: ("workaround" if h in WORKAROUND else "resolution") for h in RESOLUTION},
        **{h: "workaround" for h in WORKAROUND},
        **{h: "other" for h in OTHER}}

# Single generic words are headings only at the start of a line; distinctive labels also inline before ':'.
_GENERIC = {"problem", "issue", "description", "details", "cause", "reason", "analysis", "findings", "investigation",
            "fix", "impact", "environment", "priority", "severity", "logs", "symptom", "symptoms", "attachment",
            "attachments", "screenshot", "screenshots", "frequency", "assignee"}

_LABELS = "|".join(re.escape(h).replace(r"\ /\ ", r"\s*/\s*").replace(r"\ ", r"\s+")
                   for h in sorted(KIND, key=len, reverse=True))
_LEAD = r"(?:\d{1,2}[.)]\s*|[-*•#>]+\s*)?"
# heading at the start of a line: "Problem statement:" / "1. Root cause -" / "Resolution description" (alone)
_LINE = re.compile(rf"(?im)^[ \t]*{_LEAD}(?P<h>{_LABELS})(?:\s*\([^)\n]{{0,40}}\))?[ \t]*(?:[:\-–—=]+[ \t]*|$)")
# inline heading: "... Root cause: ..." (distinctive labels only, colon required)
_INLINE = re.compile(rf"(?i)(?<![\w/])(?P<h>{_LABELS})(?:\s*\([^)\n]{{0,40}}\))?\s*:\s*")

_PLACEHOLDER = re.compile(
    r"^\W*(n/?a|na|none|nil|tbd|tbc|tbu|to be (updated|filled|added|provided|confirmed|decided)( (in )?by \w+)?|will (update|be updated)|"
    r"pending|in progress|under (analysis|investigation)|yet to (be )?(updated|identified|confirmed)|not (yet )?known|"
    r"unknown|not required\b.*|-+|\.+|\?+|same as above|see (below|above|comments?)|refer comments?|<[^>]*>|\[[^\]]*\])\W*$", re.I)


def _norm(h: str) -> str:
    return re.sub(r"\s*/\s*", " / ", re.sub(r"\s+", " ", h.strip().lower()))


# ── layouts that markup cleaning would flatten: run on the RAW Jira text first ──────────────────────
_HEADING_ONLY = re.compile(rf"(?i)^\s*(?:{_LABELS})\s*[:\-–—]*\s*$")
_BOLD_HEAD = re.compile(rf"(?im)^([ \t]*{_LEAD})[*_](?P<h>{_LABELS})\s*[:\-–—]*\s*[*_][ \t]*(?![:\-–—])")
_TBL_ROW = re.compile(r"^\s*\|")


def _cells(line: str) -> list[str]:
    return [c.strip().strip("*_").strip() for c in re.split(r"\|\|?", line.strip().strip("|"))]


def normalize_layout(raw: str) -> str:
    """Turn Jira tables and bold headings into "Heading: text" lines so the sections are found.

    ||Error Description||Root Cause||Resolution||   +   |text|text|text|   →  one "Heading: text" line per column
    |Error Description|text|  or  ||Error Description||text|               →  "Error Description: text"
    *Error Description* text                                               →  "Error Description: text"
    """
    if not raw:
        return ""
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    header: list[str] | None = None
    for line in lines:
        if not _TBL_ROW.match(line):
            header = None
            out.append(line)
            continue
        cells = _cells(line)
        if line.strip().startswith("||") and all(_HEADING_ONLY.match(c) for c in cells if c) and len(cells) > 1:
            header = cells  # a header row of headings: the next rows hold the values
            continue
        if header and len(cells) == len(header):
            out.extend(f"{h}: {v}" for h, v in zip(header, cells, strict=True) if h and v)
            continue
        if len(cells) >= 2 and _HEADING_ONLY.match(cells[0]):
            out.append(f"{cells[0]}: {' '.join(c for c in cells[1:] if c)}")
            continue
        out.append(line)
    text = "\n".join(out)
    return _BOLD_HEAD.sub(lambda m: f"{m.group(1)}{m.group('h')}: ", text)


@dataclass
class Sections:
    problem: str = ""
    cause: str = ""
    resolution: str = ""
    workaround: str = ""  # a separate "Workaround:" section (also used as the fix when there is no fix section)
    found: list[str] = field(default_factory=list)  # headings as written, in order (for the reviewer)

    @property
    def structured(self) -> bool:
        return bool(self.found)

    def as_dict(self) -> dict:
        return {"problem": self.problem, "cause": self.cause, "resolution": self.resolution,
                "workaround": self.workaround, "found": self.found}


def is_placeholder(text: str) -> bool:
    t = (text or "").strip()
    return len(t) < 5 or bool(_PLACEHOLDER.match(t))


def split_sections(description: str) -> Sections:
    """Text before the first heading counts as the problem. Same-kind sections are joined."""
    text = (description or "").strip()
    if not text:
        return Sections()
    hits: list[tuple[int, int, str, str]] = []  # start, end of heading, kind, heading as written
    taken: list[tuple[int, int]] = []
    for m in _LINE.finditer(text):
        h = _norm(m.group("h"))
        hits.append((m.start(), m.end(), KIND[h], m.group("h").strip()))
        taken.append((m.start(), m.end()))
    for m in _INLINE.finditer(text):
        h = _norm(m.group("h"))
        after_sentence = bool(re.search(r"[.;!|]\s*$", text[max(0, m.start() - 3): m.start()]))
        if (h in _GENERIC and not after_sentence) or any(s <= m.start() < e for s, e in taken):
            continue
        hits.append((m.start(), m.end(), KIND[h], m.group("h").strip()))
    if not hits:
        return Sections(problem=text)
    hits.sort()
    parts: dict[str, list[str]] = {"problem": [], "cause": [], "resolution": [], "workaround": [], "other": []}
    lead = text[: hits[0][0]].strip()
    if lead:
        parts["problem"].append(lead)
    for n, (_s, end, kind, _h) in enumerate(hits):
        stop = hits[n + 1][0] if n + 1 < len(hits) else len(text)
        body = text[end:stop].strip(" \t\n-–—:")
        if body and not is_placeholder(body):
            parts[kind].append(body)
    fix = "\n".join(parts["resolution"]).strip()
    work = "\n".join(parts["workaround"]).strip()
    return Sections(problem="\n".join(parts["problem"]).strip(), cause="\n".join(parts["cause"]).strip(),
                    resolution=fix or work, workaround=work, found=[h for *_x, h in hits])


_DONE = {"done", "closed", "resolved", "completed", "complete", "fixed"}


def is_resolved(status: str, resolved_at: str) -> bool:
    """The team fills "Resolution description" when the ticket is resolved / moved to Done."""
    return bool((resolved_at or "").strip()) or (status or "").strip().lower() in _DONE


_CONTRADICT = re.compile(
    r"\b(did ?n[o']?t (work|help|fix)|does ?n[o']?t work|not working|still (failing|fails|occurring|happening|"
    r"failing|seeing|getting|facing)|re-?opened|re-?opening|issue persists|persists|same issue (again|is back)|"
    r"not (resolved|fixed)|happened again|occurred again|is back)\b", re.I)


def contradicted(comment_texts: list[str]) -> bool:
    """A comment among the last two saying the fix did not work."""
    return any(_CONTRADICT.search(t or "") for t in comment_texts[-2:])
