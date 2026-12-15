"""Finding the real fix in a poorly maintained Jira ticket.

Many tickets have no "Resolution details": the fix is somewhere in the comments, between "any update?",
"+1" and automatic notifications. Each comment gets a small, explainable evidence score (no AI, no cost):

  +3 cause words   (root cause, RCA, caused by, due to …)
  +3 fix words     (fixed, resolved by, workaround, solution …)
  +2 action words  (restarted, re-ran, cleared, updated, granted, deployed …)
  +2 confirmation  (working now, completed successfully, no longer occurring …)
  +1 steps, +1 written by the assignee, +1 near the resolution date, +1 one of the last two comments, +1 useful length
  −4 chasers       (any update, gentle reminder, please check, +1 …)
  −5 automation    (transitioned automatically, SLA breached, via automation …)
  −2 question, −2 very short, −3 "thanks" only

The best comment at or above the threshold becomes the fix (Tier B: L2 only until a reviewer approves it).
A filled-in root-cause / resolution field is Tier A. So is the description's "Resolution description" section on a
resolved ticket (see description_sections.py) – unless a later comment says it did not work. No fix found → Tier C.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

_RULES: list[tuple[str, int, re.Pattern[str]]] = [
    ("cause", 3, re.compile(r"\b(root[\s-]?cause|rca|caused by|cause (was|is)|due to|because (of )?the|"
                            r"the (issue|problem) (was|is) (that|with|in|due))\b", re.I)),
    ("fix", 3, re.compile(r"\b(fixed|resolved (by|after|it)|has been resolved|fix(ed)? (was|is|by)|resolution|"
                          r"workaround|solution|we have (corrected|fixed|resolved))\b", re.I)),
    ("action", 2, re.compile(r"\b(restart(ed)?|re-?ran|re-?run|re-?trigger(ed)?|clear(ed)?|reset|updated|changed|"
                             r"deployed|patched|corrected|added|removed|granted|unlocked|re-?install(ed)?|"
                             r"increased|whitelisted|reprocessed|re-?processed|killed|refreshed|re-?mapped|"
                             r"modified|replaced|renewed|extended)\b", re.I)),
    ("confirmed", 2, re.compile(r"\b((is |are )?(working|works|worked) (fine|now|again|as expected)|"
                                r"(completed|ran|processed) successfully|success(ful(ly)?)?|"
                                r"(no longer|not) (occurring|reproduc\w*|happening)|issue (is )?(gone|fixed))\b", re.I)),
    ("steps", 1, re.compile(r"(^|\n)\s*(\d+[.)]|[-*•])\s+\w|\bsteps?\s*:", re.I)),
]
_CHASER = re.compile(r"\b(any update|gentle reminder|reminder|follow(ing)?[\s-]?up|kindly (check|update|look)|"
                     r"please (check|look|update|advise|help)|any news|still (facing|seeing|waiting)|same issue|"
                     r"can you (please )?(check|look|update))\b|^\s*\+1\s*$", re.I)
_AUTOMATION = re.compile(r"\b(automatic(ally)?|automation|auto-?(closed|transitioned)|sla (breach|warning)|"
                         r"this (issue|ticket) (has been|was) (transitioned|moved|closed)|"
                         r"do not reply|notification)\b", re.I)
_THANKS_ONLY = re.compile(r"^\W*(thanks?( you)?|thx|ty|ok(ay)?|noted|sure|done)\W*(\w+\W*){0,3}$", re.I)
_JUNK_FIELD = re.compile(r"^\W*(n/?a|na|none|nil|-+|\.+|done|fixed|resolved|closed|ok|see comments?|tbd)\W*$", re.I)

NO_FIX_REASON = "no fix found (Tier C)"
_SUBSTANCE = {"cause", "fix", "action", "confirmed"}


@dataclass
class Comment:
    n: int  # 1-based position in the ticket
    text: str  # cleaned, NOT yet masked
    at: str = ""  # ISO date-time if known
    role: str = "other"  # assignee | reporter | other
    score: float = 0.0
    labels: list[str] = field(default_factory=list)


@dataclass
class FixEvidence:
    tier: str  # A | B | C
    fix_source: str  # field | description | comment | ""
    root_cause: str
    resolution: str
    evidence: list[dict]  # [{"n", "score", "labels"}]


def useful_field(text: str) -> bool:
    t = (text or "").strip()
    return len(t) >= 5 and not _JUNK_FIELD.match(t)


def _parse_dt(v: str) -> datetime | None:
    v = (v or "").strip()
    if not v:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                "%d/%b/%y %I:%M %p", "%d/%b/%Y %I:%M %p", "%d/%m/%Y %H:%M"):
        try:
            d = datetime.strptime(v, fmt)
            return d.replace(tzinfo=None)
        except ValueError:
            continue
    return None


def score_comment(c: Comment, *, total: int, resolved_at: str = "") -> Comment:
    text = c.text.strip()
    score = 0.0
    labels: list[str] = []
    for label, weight, rx in _RULES:
        if rx.search(text):
            score += weight
            labels.append(label)
    if _CHASER.search(text):
        score -= 4
        labels.append("chaser")
    if _AUTOMATION.search(text):
        score -= 5
        labels.append("automation")
    if text.endswith("?"):
        score -= 2
    if len(text) < 25:
        score -= 2
    if _THANKS_ONLY.match(text):
        score -= 3
    if 60 <= len(text) <= 1500:
        score += 1
    if c.role == "assignee":
        score += 1
    if total and c.n >= total - 1:
        score += 1
    r, a = _parse_dt(resolved_at), _parse_dt(c.at)
    if r and a and 0 <= (r - a).total_seconds() <= 3 * 86400:
        score += 1
    c.score, c.labels = score, labels
    return c


def find_fix(comments: list[Comment], *, root_cause_field: str, resolution_field: str, resolved_at: str,
             min_score: float, sections=None, resolved: bool = False) -> FixEvidence:
    """Order of trust: a dedicated field (A) → the description's "Resolution description" section (A once the ticket
    is resolved and no later comment says it did not work, else B) → the best-scored comment (B) → nothing (C)."""
    from genie_ai.kb.description_sections import contradicted

    total = len(comments)
    for c in comments:
        score_comment(c, total=total, resolved_at=resolved_at)
    desc_cause = getattr(sections, "cause", "") or ""
    desc_fix = getattr(sections, "resolution", "") or ""
    def cause_from_comments() -> str:
        other = next((c for c in sorted(comments, key=lambda c: (c.score, c.n), reverse=True)
                      if "cause" in c.labels and c.score >= min_score), None)
        return other.text if other else ""

    if useful_field(resolution_field) or useful_field(root_cause_field):
        cause = root_cause_field.strip() if useful_field(root_cause_field) else (desc_cause or cause_from_comments())
        return FixEvidence("A", "field", cause,
                           resolution_field.strip() if useful_field(resolution_field) else desc_fix, [])
    if useful_field(desc_fix):
        bad = contradicted([c.text for c in comments])
        tier = "A" if resolved and not bad else "B"
        labels = ["description"] + (["contradicted"] if bad else []) + ([] if resolved else ["not resolved"])
        cause = desc_cause
        if not cause:
            other = next((c for c in sorted(comments, key=lambda c: (c.score, c.n), reverse=True)
                          if "cause" in c.labels and c.score >= min_score), None)
            cause = other.text if other else ""
        return FixEvidence(tier, "description", cause, desc_fix,
                           [{"n": 0, "score": None, "labels": labels, "section": "Resolution description"}])
    # A comment must say something about a cause, a fix, an action or a confirmation – bonuses alone never qualify.
    ranked = sorted((c for c in comments if c.score >= min_score and set(c.labels) & _SUBSTANCE),
                    key=lambda c: (c.score, c.n), reverse=True)
    if not ranked:
        return FixEvidence("C", "", desc_cause, "", [])
    best = ranked[0]
    used = [best]
    cause = desc_cause
    if not cause and "cause" not in best.labels:
        other = next((c for c in ranked[1:] if "cause" in c.labels), None)
        if other:
            cause = other.text
            used.append(other)
    return FixEvidence("B", "comment", cause, best.text,
                       [{"n": c.n, "score": c.score, "labels": c.labels} for c in sorted(used, key=lambda c: c.n)])


_GROUP_NOISE = re.compile(r"<[A-Z_]+_\d+>|\d+|[^a-z ]")
_STOP = {"the", "a", "an", "is", "in", "on", "for", "of", "to", "and", "not", "with", "while", "bot", "issue", "error",
         "failed", "failing", "fails", "prod", "production", "task", "please", "urgent", "im", "genie", "at", "from"}


def group_key(signature: str, summary: str) -> str:
    """Tickets about the same problem share a key: the error signature, else the main words of the summary."""
    if signature:
        return "sig:" + signature[:36]
    words = [w for w in _GROUP_NOISE.sub(" ", summary.lower()).split() if len(w) > 2 and w not in _STOP]
    return ("sum:" + " ".join(sorted(set(words))[:6]))[:40] if words else ""
