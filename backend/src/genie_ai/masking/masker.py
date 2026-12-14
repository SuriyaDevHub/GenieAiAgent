"""PII / sensitive-data masking (layers L1–L3 of the design, see docs/POC_PLAN.md §5).

Typed, consistent placeholders: the same value always becomes the same token inside one call
(<ISIN_1>, <ISIN_2>, <EMP_ID_1> …), so the AI still sees structure but never the values.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from genie_ai.masking.validators import cusip_valid, ipv4_valid, isin_valid, sedol_valid

PLACEHOLDER_RE = re.compile(r"<[A-Z_]+(?:_\d+)?>")


@dataclass(frozen=True)
class Recognizer:
    type: str
    pattern: re.Pattern[str]
    group: int = 0
    validator: Callable[[str], bool] | None = None
    # If set: a match is masked when the validator passes OR this context appears just before it.
    # Without a validator the context is REQUIRED.
    context: re.Pattern[str] | None = None
    numbered: bool = True
    high_risk: bool = False  # re-checked by the leak gate on every outgoing payload


def _ctx(words: str) -> re.Pattern[str]:
    return re.compile(rf"(?i)(?:{words})[^\n]{{0,25}}$")


def _not_public_profile(v: str) -> bool:
    return v.lower() not in {"public", "default", "all users", "<emp_id>"}


def build_recognizers(internal_domains: list[str] | None = None) -> list[Recognizer]:
    domains = "|".join(re.escape(d) for d in (internal_domains or ["corp", "internal", "intra", "local", "lan"]))
    return [
        # L1 – secrets first
        Recognizer("SECRET", re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"),
                   numbered=False, high_risk=True),
        Recognizer("SECRET", re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/=-]{8,})"), group=1,
                   numbered=False, high_risk=True),
        Recognizer("SECRET", re.compile(
            r"(?i)\b(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|client[_-]?secret)"
            r"\b\s*[:=]\s*(\"[^\"]*\"|'[^']*'|[^\s;,&]+)"), group=1, numbered=False, high_risk=True),
        # Contact data / infrastructure
        Recognizer("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), high_risk=True),
        Recognizer("URL", re.compile(r"\bhttps?://[^\s\"'<>;]+")),
        Recognizer("HOST", re.compile(r"\\\\[\w.-]+\\[^\s;]*")),
        # L2 – context rules (identity)
        Recognizer("EMP_ID", re.compile(r"(?i)(?<=\\users\\)[^\\\s/;]+"), validator=_not_public_profile,
                   context=None, high_risk=True),
        Recognizer("EMP_ID", re.compile(
            r"(?i)\b(?:user\s*id|userid|employee\s*(?:id|no|number)|emp\s*(?:id|no)|psid|staff\s*id|user)"
            r"\s*[:=]\s*([A-Za-z0-9._-]{3,40})"), group=1, high_risk=True),
        # "for user 90000001", "employee 90000001" – a number right after the word, no ":" (common in Jira text).
        Recognizer("EMP_ID", re.compile(r"(?i)\b(?:user|users|employee|emp|psid|associate)\s+(\d{6,12})\b"),
                   group=1, high_risk=True),
        Recognizer("EMP_ID", re.compile(r"\b[A-Z][A-Z0-9-]{1,15}\\([A-Za-z0-9._-]{3,30})\b"), group=1),
        Recognizer("PERSON", re.compile(
            r"(?im)\b(?:user\s*name|username|full\s*name|display\s*name|"
            # bare "name" – but not "Task name:", "Bot name:", "Window name:" … (technical names, not people)
            r"(?<!task\s)(?<!bot\s)(?<!process\s)(?<!window\s)(?<!file\s)(?<!app\s)(?<!application\s)"
            r"(?<!machine\s)(?<!server\s)(?<!host\s)(?<!sheet\s)(?<!tab\s)(?<!step\s)(?<!module\s)(?<!role\s)"
            r"(?<!report\s)(?<!field\s)(?<!column\s)(?<!queue\s)(?<!job\s)name)\s*[:=]\s*"
            r"([A-Za-z][A-Za-z .'-]{1,60}?)(?=\s*(?:[;,|)\]]|$))"), group=1),
        Recognizer("LOGIN_ID", re.compile(
            r"(?i)\b(?:login\s*id|logon\s*id|with\s+id|login\s+as|logged\s+in\s+as)\s*[:=]?\s*([A-Za-z0-9._-]{2,40})"),
            group=1, high_risk=True),
        # L3 – patterns with check digits / context
        Recognizer("ISIN", re.compile(r"\b[A-Z]{2}[A-Z0-9]{9}[0-9]\b"), validator=isin_valid,
                   context=_ctx(r"isin|i=|duplicate for|security|instrument"), high_risk=True),
        Recognizer("SEDOL", re.compile(r"\b[0-9B-DF-HJ-NP-TV-Z]{6}[0-9]\b"), validator=sedol_valid,
                   context=_ctx(r"sedol|s=|duplicate for")),
        Recognizer("CUSIP", re.compile(r"\b[0-9A-Z]{8}[0-9]\b"),
                   validator=lambda v: cusip_valid(v) and any(c.isalpha() for c in v),
                   context=_ctx(r"cusip")),
        Recognizer("TRADE_ID", re.compile(r"\bTRADE[-_]?\d{6,12}\b"), high_risk=True),
        Recognizer("ACCOUNT", re.compile(r"\bACCT?[-_]?\d{6,12}\b"), high_risk=True),
        # not preceded by a version marker ("Ver. 1.0.5.14" is a version, not an IP)
        Recognizer("IP", re.compile(
            r"(?<![\w.])(?<!Ver\. )(?<!Ver\.)(?<!ver )(?<!Version )(?<!version )(?<!Version:)(?<!v)"
            r"(?:\d{1,3}\.){3}\d{1,3}(?![\w.])"), validator=ipv4_valid),
        Recognizer("HOST", re.compile(rf"(?i)\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:{domains})\b")),
        Recognizer("PHONE", re.compile(r"(?i)\b(?:phone|tel|mobile|mob)\b\s*[:=.]?\s*(\+?\d[\d\s().-]{6,18}\d)"),
                   group=1),
        Recognizer("NUM_ID", re.compile(
            r"(?i)\b(?:id|no|number|ref|reference|account|acct|a/c)\s*[:#=.]?\s*(\d{6,12})\b"), group=1),
        Recognizer("NUM_ID", re.compile(r"\b\d{8,12}\b"),
                   context=_ctx(r"\bid\b|\bno\b|number|ref|account|acct|employee|emp")),
        Recognizer("FILE", re.compile(r"\b([\w-]+)\.(?:xlsx|xlsm|xls|csv|docx|pdf)\b", re.IGNORECASE), group=1),
    ]


@dataclass
class MaskResult:
    text: str
    counts: dict[str, int] = field(default_factory=dict)
    mapping: dict[str, str] | None = None  # placeholder → raw value (only when explicitly requested)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


class Masker:
    def __init__(self, recognizers: list[Recognizer] | None = None, internal_domains: list[str] | None = None,
                 keep_terms: list[str] | None = None):
        self.recognizers = recognizers or build_recognizers(internal_domains)
        # Exact values never masked (task / app / window names). Never applies to high-risk types
        # (email, secrets, employee/login ids, ISIN, trade, account), so it cannot let personal data through.
        self.keep = {t.strip().lower() for t in (keep_terms or []) if t.strip()}

    def mask(self, text: str, keep_mapping: bool = False) -> MaskResult:
        if not text:
            return MaskResult(text="", counts={})
        vault: dict[tuple[str, str], str] = {}
        per_type: Counter[str] = Counter()
        counts: Counter[str] = Counter()

        def token_for(rtype: str, value: str, numbered: bool) -> str:
            if not numbered:
                return f"<{rtype}>"
            key = (rtype, value)
            if key not in vault:
                per_type[rtype] += 1
                vault[key] = f"<{rtype}_{per_type[rtype]}>"
            return vault[key]

        for rec in self.recognizers:
            protected = [m.span() for m in PLACEHOLDER_RE.finditer(text)]
            out: list[str] = []
            last = 0
            for m in rec.pattern.finditer(text):
                start, end = m.span(rec.group)
                if start < 0 or any(start < pe and end > ps for ps, pe in protected):
                    continue
                value = m.group(rec.group)
                if not rec.high_risk and value.strip().lower() in self.keep:
                    continue
                if not self._accept(rec, value, text, start):
                    continue
                out.append(text[last:start])
                out.append(token_for(rec.type, value, rec.numbered))
                counts[rec.type] += 1
                last = end
            if out:
                out.append(text[last:])
                text = "".join(out)

        mapping = {tok: raw for (_, raw), tok in vault.items()} if keep_mapping else None
        return MaskResult(text=text, counts=dict(counts), mapping=mapping)

    @staticmethod
    def _accept(rec: Recognizer, value: str, text: str, start: int) -> bool:
        has_ctx = bool(rec.context and rec.context.search(text[max(0, start - 40):start]))
        if rec.validator and rec.context:
            return rec.validator(value) or has_ctx
        if rec.validator:
            return rec.validator(value)
        if rec.context:
            return has_ctx
        return True


@dataclass
class LeakFinding:
    type: str
    position: int


class LeakGate:
    """Fail-closed check on every outgoing payload (LLM, embeddings, Jira, email, logs).

    It re-runs the high-risk recognizers on text that is about to leave the service. Any hit
    means the payload must NOT be sent. Findings never include the value itself.
    """

    def __init__(self, masker: Masker | None = None):
        self._recs = [r for r in (masker or Masker()).recognizers if r.high_risk]

    def scan(self, text: str) -> list[LeakFinding]:
        findings: list[LeakFinding] = []
        protected = [m.span() for m in PLACEHOLDER_RE.finditer(text)]
        for rec in self._recs:
            for m in rec.pattern.finditer(text):
                start, end = m.span(rec.group)
                if start < 0 or any(start < pe and end > ps for ps, pe in protected):
                    continue
                if Masker._accept(rec, m.group(rec.group), text, start):
                    findings.append(LeakFinding(rec.type, start))
        return findings

    def check(self, text: str) -> None:
        findings = self.scan(text)
        if findings:
            types = sorted({f.type for f in findings})
            raise LeakBlocked(types)


class LeakBlocked(Exception):
    def __init__(self, types: list[str]):
        super().__init__(f"Payload blocked by leak gate – unmasked data of type(s): {', '.join(types)}")
        self.types = types


_default_masker: Masker | None = None


def get_masker() -> Masker:
    global _default_masker
    if _default_masker is None:
        from genie_ai.config import get_settings

        s = get_settings()
        _default_masker = Masker(internal_domains=s.masking_internal_domains, keep_terms=s.masking_keep_terms)
    return _default_masker
