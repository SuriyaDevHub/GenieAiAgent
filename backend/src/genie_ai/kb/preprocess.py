"""Turning a historical Jira ticket into one short, clean, masked knowledge-base document.

Steps: clean Jira markup → filter (status / resolution) → extract exception + own frames →
build a compact document (≈300 tokens) → mask PII → leak-gate check → signature + hash.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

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
) -> PreparedDoc:
    key = fields.get("key", "").strip()
    status = fields.get("status", "").strip()
    summary = clean_jira_markup(fields.get("summary", ""))
    description = clean_jira_markup(fields.get("description", ""))
    root_cause = clean_jira_markup(fields.get("root_cause", ""))
    resolution_text = clean_jira_markup(fields.get("resolution_text", ""))
    comments = clean_jira_markup(fields.get("comments", ""))

    # The fix usually lives in a resolution field; if there is none, the last comment is the best proxy.
    if not resolution_text and comments:
        resolution_text = comments.split("\n\n")[-1]

    exc = extract_exception("\n".join([description, comments]), library_namespaces)
    error_line = ""
    where = ""
    if exc:
        error_line = f"{exc.type}: {exc.message}"  # already masked; keep readable for the reviewer and LLM
        own = exc.own_frames[:3] or exc.frames[:2]
        where = "; ".join(f.method for f in own)

    budget = max_chars
    parts = [f"Summary: {_first_sentences(summary, 200)}"]
    if error_line:
        parts.append(f"Error: {_first_sentences(error_line, 250)}")
    if where:
        parts.append(f"Where: {_first_sentences(where, 200)}")
    used = sum(len(p) for p in parts)
    rc_limit = max(150, (budget - used) // 2)
    if root_cause:
        parts.append(f"Root cause: {_first_sentences(root_cause, rc_limit)}")
    used = sum(len(p) for p in parts)
    if resolution_text:
        parts.append(f"Resolution: {_first_sentences(resolution_text, max(150, budget - used))}")
    elif not exc and description:
        parts.append(f"Details: {_first_sentences(description, max(150, budget - used))}")
    raw_doc = "\n".join(parts)[:max_chars]

    masked = masker.mask(raw_doc)
    masked_summary = masker.mask(summary).text

    reasons: list[str] = []
    if include_statuses and status and status.lower() not in {s.lower() for s in include_statuses}:
        reasons.append(f"status '{status}' not included")
    if require_resolution_text and not (resolution_text or root_cause):
        reasons.append("no resolution / root cause text")
    if not key:
        reasons.append("missing issue key")
    leaks = leak_gate.scan(masked.text)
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
        masked_text=masked.text,
        text_hash=hashlib.sha256(masked.text.encode("utf-8")).hexdigest(),
        est_tokens=estimate_tokens(masked.text),
        included=not reasons,
        exclude_reason="; ".join(reasons),
        masking_counts=masked.counts,
    )
