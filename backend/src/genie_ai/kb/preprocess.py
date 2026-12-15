"""Turning a historical Jira ticket into one short, clean, masked knowledge-base document.

Steps: clean Jira markup → find the fix (resolution field, else the best-evidenced comment – kb/fix_evidence.py)
→ extract exception + own frames → build a compact document (≈300 tokens) → mask PII → leak-gate check →
signature, group key + hash.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from genie_ai.kb.description_sections import is_resolved, normalize_layout, split_sections
from genie_ai.kb.fix_evidence import NO_FIX_REASON, Comment, find_fix, group_key
from genie_ai.masking.masker import LeakGate, Masker
from genie_ai.parsing.dotnet_trace import extract_exception
from genie_ai.parsing.signature import compute_signature

_CODE_TAG = re.compile(r"\{(?:code|noformat|quote|panel)(?::[^}]*)?\}", re.IGNORECASE)
_COLOR_TAG = re.compile(r"\{color(?::[^}]*)?\}", re.IGNORECASE)
_LINK = re.compile(r"\[([^|\]]+)\|[^\]]+\]")
_BARE_LINK = re.compile(r"\[(https?://[^\]]+)\]")
_MENTION = re.compile(r"\[~(?:accountid:)?[^\]]+\]")
_IMAGE = re.compile(r"![^!\s][^!]*!")
_HEADING = re.compile(r"^h[1-6]\.\s*", re.MULTILINE)
_EMPHASIS = re.compile(r"(?<!\w)[*_+](\S[^*_+\n]*?\S|\S)[*_+](?!\w)")
_TABLE_PIPES = re.compile(r"\|\|?")
_COMMENT_META = re.compile(r"^\d{1,2}/\w{3}/\d{2,4}\s+\d{1,2}:\d{2}\s*(?:[AP]M)?;[^;]*;", re.MULTILINE)
_MULTISPACE = re.compile(r"[ \t]+")
_MULTINEWLINE = re.compile(r"\n{3,}")


def clean_jira_markup(text: str) -> str:
    if not text:
        return ""
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    s = _CODE_TAG.sub("\n", s)  # keep the content of code blocks – that is where stack traces live
    s = _COLOR_TAG.sub("", s)
    s = _MENTION.sub("<PERSON>", s)
    s = _IMAGE.sub("", s)
    s = _LINK.sub(r"\1", s)
    s = _BARE_LINK.sub(r"\1", s)
    s = _HEADING.sub("", s)
    s = _COMMENT_META.sub("", s)  # "12/Jan/26 10:15 AM;user;" prefix of exported comments
    s = _EMPHASIS.sub(r"\1", s)
    s = _TABLE_PIPES.sub(" ", s)
    s = "\n".join(_MULTISPACE.sub(" ", line).strip() for line in s.split("\n"))
    return _MULTINEWLINE.sub("\n\n", s).strip()


def _first_sentences(text: str, limit: int) -> str:
    text = re.sub(r"\s*\n\s*", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


@dataclass
class PreparedDoc:
    jira_key: str
    status: str
    created: str
    resolved: str
    summary: str
    exception_type: str
    signature: str
    masked_text: str
    text_hash: str
    est_tokens: int
    included: bool
    exclude_reason: str
    masking_counts: dict[str, int] = field(default_factory=dict)
    tier: str = "C"
    fix_source: str = ""
    symptom_text: str = ""
    root_cause: str = ""
    resolution: str = ""
    evidence: list[dict] = field(default_factory=list)
    comments: list[dict] = field(default_factory=list)
    group_key: str = ""
    sections: dict | None = None  # masked Problem / Cause / Resolution parsed from the description
    review_status: str | None = None


def render_text(symptom: str, root_cause: str, resolution: str, max_chars: int) -> str:
    """The indexed document: symptom first, then the cause and the fix (all already masked)."""
    parts = [symptom.strip()]
    room = max(150, (max_chars - len(parts[0])) // (2 if root_cause and resolution else 1))
    if root_cause:
        parts.append(f"Root cause: {_first_sentences(root_cause, room)}")
    if resolution:
        parts.append(f"Resolution: {_first_sentences(resolution, max(150, max_chars - sum(len(p) for p in parts)))}")
    return "\n".join(p for p in parts if p)[:max_chars]


def _comment_list(fields: dict) -> list[Comment]:
    raw = fields.get("comment_list")
    out: list[Comment] = []
    if isinstance(raw, list):
        for item in raw:
            body = clean_jira_markup(str(item.get("body", "")))
            if body:
                out.append(Comment(n=len(out) + 1, text=body, at=str(item.get("created", "")),
                                   role=str(item.get("role", "other"))))
        return out
    for chunk in re.split(r"\n\s*\n|\n(?=\d{1,2}/\w{3}/\d{2,4}\s)", fields.get("comments", "") or ""):
        meta = re.match(r"^\s*(\d{1,2}/\w{3}/\d{2,4}\s+\d{1,2}:\d{2}\s*(?:[AP]M)?);[^;]*;", chunk)
        body = clean_jira_markup(chunk)
        if body:
            out.append(Comment(n=len(out) + 1, text=body, at=meta.group(1) if meta else ""))
    return out


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def prepare_document(
    fields: dict[str, str],
    *,
    masker: Masker,
    leak_gate: LeakGate,
    library_namespaces: list[str],
    include_statuses: list[str],
    require_resolution_text: bool,
    max_chars: int,
    min_fix_score: float = 3.0,
) -> PreparedDoc:
    key = fields.get("key", "").strip()
    status = fields.get("status", "").strip()
    summary = clean_jira_markup(fields.get("summary", ""))
    description = clean_jira_markup(normalize_layout(fields.get("description", "")))
    root_cause_field = clean_jira_markup(fields.get("root_cause", ""))
    resolution_field = clean_jira_markup(fields.get("resolution_text", ""))
    comments = _comment_list(fields)
    resolved_at = fields.get("resolved", "").strip()

    # The description is "Problem statement: … Resolution description: …" on most tickets.
    sections = split_sections(description)
    # Where is the fix? Field (A) → description section (A when resolved) → best comment (B) → none (C).
    fix = find_fix(comments, root_cause_field=root_cause_field, resolution_field=resolution_field,
                   resolved_at=resolved_at, min_score=min_fix_score, sections=sections,
                   resolved=is_resolved(status, resolved_at))

    exc = extract_exception("\n".join([description] + [c.text for c in comments]), library_namespaces)
    error_line = ""
    where = ""
    if exc:
        error_line = f"{exc.type}: {exc.message}"  # already masked; keep readable for the reviewer and LLM
        own = exc.own_frames[:3] or exc.frames[:2]
        where = "; ".join(f.method for f in own)

    parts = [f"Summary: {_first_sentences(summary, 200)}"]
    if error_line:
        parts.append(f"Error: {_first_sentences(error_line, 250)}")
    if where:
        parts.append(f"Where: {_first_sentences(where, 200)}")
    problem = sections.problem if sections.structured else description  # never search on the fix text
    if not exc and problem:
        parts.append(f"Details: {_first_sentences(problem, 300)}")
    symptom = masker.mask("\n".join(parts)).text
    m_cause = masker.mask(fix.root_cause) if fix.root_cause else None
    m_fix = masker.mask(fix.resolution) if fix.resolution else None
    root_cause = _first_sentences(m_cause.text, 800) if m_cause else ""
    resolution = _first_sentences(m_fix.text, 1200) if m_fix else ""
    text = render_text(symptom, root_cause, resolution, max_chars)
    counts: dict[str, int] = {}
    for m in (masker.mask("\n".join(parts)), m_cause, m_fix):
        for k, v in (m.counts if m else {}).items():
            counts[k] = counts.get(k, 0) + v

    masked_comments = [{"n": c.n, "at": c.at[:25], "role": c.role, "score": c.score, "labels": c.labels,
                        "text": _first_sentences(masker.mask(c.text).text, 1000)} for c in comments]
    masked_summary = masker.mask(summary).text
    masked_sections = {"found": [masker.mask(h).text[:60] for h in sections.found[:12]], **{k: _first_sentences(masker.mask(v).text, 1200) if v else ""
                                                        for k, v in (("problem", sections.problem),
                                                                     ("cause", sections.cause),
                                                                     ("resolution", sections.resolution))}}

    reasons: list[str] = []
    if include_statuses and status and status.lower() not in {s.lower() for s in include_statuses}:
        reasons.append(f"status '{status}' not included")
    if require_resolution_text and fix.tier == "C":
        reasons.append(NO_FIX_REASON)
    if not key:
        reasons.append("missing issue key")
    leaks = leak_gate.scan(text + "\n" + "\n".join(v for k, v in masked_sections.items() if k != "found"))
    if leaks:
        reasons.append("blocked by leak gate: " + ", ".join(sorted({f.type for f in leaks})))

    signature = compute_signature(exc) if exc else ""
    return PreparedDoc(
        jira_key=key,
        status=status,
        created=fields.get("created", "").strip(),
        resolved=fields.get("resolved", "").strip(),
        summary=masked_summary[:500],
        exception_type=exc.type if exc else "",
        signature=signature,
        masked_text=text,
        text_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        est_tokens=estimate_tokens(text),
        included=not reasons,
        exclude_reason="; ".join(reasons)[:200],
        masking_counts=counts,
        tier=fix.tier,
        fix_source=fix.fix_source,
        symptom_text=symptom,
        root_cause=root_cause,
        resolution=resolution,
        evidence=fix.evidence,
        comments=masked_comments,
        group_key=group_key(signature, masked_summary),
        sections=masked_sections if sections.structured else None,
        review_status="pending" if fix.tier == "B" else None,
    )
