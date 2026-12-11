"""Genie bot log parser.

Handles the Genie format seen in the sample logs:

    5/20/2026 2:17:59 AM<TAB>[ERROR] : TestStack.White.AutomationException: ...
       at Namespace.Class.Method(args) in C:\\...\\File.cs:line 382;

plus ISO timestamps (2026-05-20 02:17:59[,fff]) for bots with the updated log format.
Lines without a timestamp belong to the record above (stack traces, wrapped text).
Order is taken from the line position, never from the timestamp (timestamps can be out of order).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from genie_ai.parsing.dotnet_trace import ExceptionInfo, extract_exception
from genie_ai.parsing.signature import compute_signature, normalise_message

LINE_PATTERNS = [
    # 5/20/2026 2:17:26 AM <tab> [INFO] : message;
    re.compile(
        r"^(?P<ts>\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}:\d{2}(?:\s*[AP]M)?)\s+"
        r"(?:\[(?P<level>[A-Za-z]+)\]\s*[:|-]?\s*)?(?P<msg>.*?)\s*;?\s*$"
    ),
    # 2026-05-20 02:17:26[.,fff] [INFO] message   |   2026-05-20T02:17:26 INFO message
    re.compile(
        r"^(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)\s*(?:[|-]\s*)?"
        r"(?:\[?(?P<level>TRACE|DEBUG|INFO|WARN|WARNING|ERROR|FATAL)\]?\s*[:|-]?\s*)?(?P<msg>.*?)\s*;?\s*$",
        re.IGNORECASE,
    ),
]

RUN_START_RE = re.compile(r"^(?P<bot>.+?)\s+Bot triggered", re.IGNORECASE)
VERSION_RE = re.compile(r"Version\s*:?\s*(?:Ver\.?\s*)?(?P<v>\d+(?:\.\d+)+)", re.IGNORECASE)
ROLE_RE = re.compile(r"Role selected\s*=\s*(?P<role>.+)", re.IGNORECASE)
STEP_RE = re.compile(r"^(Running|Opening|Checking|Processing|Creating|Saving|Submitting|Updating|Logged|Tried)\b"
                     r"|clicked|opened|completed", re.IGNORECASE)
ITEM_RE = re.compile(r"\bfor\s+(?:[A-Z]=)?(?P<item>\S+)\s*$")
ERROR_LEVELS = {"ERROR", "FATAL"}
# "[ERROR]" (or another level) later in the line, e.g. "<ts> [Thread 7] ImportModule [ERROR] : the actual error".
# The text after the marker is the message. Also starts a new record when a line has no timestamp.
INLINE_LEVEL_RE = re.compile(r"\[(?P<level>TRACE|DEBUG|INFO|WARN|WARNING|ERROR|FATAL)\]\s*[:|-]?\s*(?P<msg>.*?)\s*;?\s*$",
                             re.IGNORECASE)


@dataclass
class Record:
    line_no: int
    ts: str
    level: str
    message: str
    continuation: list[str] = field(default_factory=list)

    @property
    def full_text(self) -> str:
        return "\n".join([self.message, *self.continuation])


@dataclass
class ErrorEvent:
    record: Record
    exception: ExceptionInfo | None
    signature: str
    normalised_message: str
    current_step: str
    failed_item: str


@dataclass
class IncidentGroup:
    """All errors of one run with the same signature (e.g. the same failure repeated per security)."""

    signature: str
    exception_type: str
    normalised_message: str
    occurrences: int
    first_line: int
    last_line: int
    current_step: str
    affected_items: list[str]
    frames: list[str]


@dataclass
class Run:
    index: int
    start_line: int
    bot: str = ""
    version: str = ""
    role: str = ""
    records: list[Record] = field(default_factory=list)
    errors: list[ErrorEvent] = field(default_factory=list)
    breadcrumbs: list[str] = field(default_factory=list)
    write_step_reached: bool = False
    last_step: str = ""

    @property
    def groups(self) -> list[IncidentGroup]:
        by_sig: dict[str, IncidentGroup] = {}
        for e in self.errors:
            g = by_sig.get(e.signature)
            if g is None:
                frames = [f.display for f in (e.exception.frames if e.exception else [])][:8]
                g = IncidentGroup(
                    signature=e.signature,
                    exception_type=e.exception.type if e.exception else "",
                    normalised_message=e.normalised_message,
                    occurrences=0,
                    first_line=e.record.line_no,
                    last_line=e.record.line_no,
                    current_step=e.current_step,
                    affected_items=[],
                    frames=frames,
                )
                by_sig[e.signature] = g
            g.occurrences += 1
            g.last_line = e.record.line_no
            if e.failed_item and e.failed_item not in g.affected_items:
                g.affected_items.append(e.failed_item)
        return list(by_sig.values())


@dataclass
class ParseResult:
    records: int
    runs: list[Run]
    unparsed_lines: int


def _match_line(line: str) -> re.Match[str] | None:
    for p in LINE_PATTERNS:
        m = p.match(line)
        if m:
            return m
    return None


def _level(level: str) -> str:
    level = level.upper()
    return "WARN" if level == "WARNING" else level


def split_records(text: str) -> tuple[list[Record], int]:
    records: list[Record] = []
    orphan = 0
    for i, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip("\r")
        if not line.strip():
            continue
        m = _match_line(line)
        inline = INLINE_LEVEL_RE.search(m.group("msg") if m else line)
        if m:
            level, msg = (m.group("level") or "RAW").upper(), m.group("msg").strip()
            if level == "RAW" and inline:  # level marker later in the line: the text after it is the message
                level, msg = inline.group("level").upper(), inline.group("msg").strip()
            records.append(Record(line_no=i, ts=m.group("ts"), level=_level(level), message=msg))
        elif inline and inline.group("level").upper() in ERROR_LEVELS:  # "[ERROR] ..." without a timestamp
            records.append(Record(line_no=i, ts="", level=_level(inline.group("level")), message=inline.group("msg").strip()))
        elif records:
            records[-1].continuation.append(line.rstrip().rstrip(";"))
        else:
            orphan += 1
    return records, orphan


def parse_log(
    text: str,
    library_namespaces: list[str],
    write_step_markers: list[str] | None = None,
    breadcrumb_count: int = 10,
) -> ParseResult:
    records, orphan = split_records(text)
    markers = [m.lower() for m in (write_step_markers or [])]
    runs: list[Run] = []
    current: Run | None = None

    for rec in records:
        start = RUN_START_RE.match(rec.message)
        if start or current is None:
            current = Run(index=len(runs) + 1, start_line=rec.line_no)
            runs.append(current)
            if start:
                current.bot = start.group("bot").strip()
        current.records.append(rec)

        if not current.version:
            vm = VERSION_RE.search(rec.message)
            if vm:
                current.version = vm.group("v")
        if not current.role:
            rm = ROLE_RE.search(rec.message)
            if rm:
                current.role = rm.group("role").strip()

        if rec.level in ERROR_LEVELS:
            exc = extract_exception(rec.full_text, library_namespaces)
            norm = normalise_message(exc.message if exc else rec.message)
            if exc:
                sig = compute_signature(exc)
            else:
                import hashlib

                sig = hashlib.sha1(f"NOEXC|{norm}".encode()).hexdigest()
            item = ""
            for prev in reversed(current.records[:-1]):
                if prev.level not in ERROR_LEVELS:
                    im = ITEM_RE.search(prev.message)
                    if im and prev.message.lower().startswith("checking"):
                        item = im.group("item")
                    break
            current.errors.append(
                ErrorEvent(record=rec, exception=exc, signature=sig, normalised_message=norm,
                           current_step=current.last_step, failed_item=item)
            )
        else:
            if STEP_RE.search(rec.message):
                current.last_step = rec.message
            if markers and any(mk in rec.message.lower() for mk in markers):
                current.write_step_reached = True

    for run in runs:
        first_err = run.errors[0].record.line_no if run.errors else None
        crumbs: list[str] = []
        for rec in run.records:
            if first_err is not None and rec.line_no >= first_err:
                break
            if rec.level in ERROR_LEVELS:
                continue
            if not crumbs or crumbs[-1] != rec.message:
                crumbs.append(rec.message)
        run.breadcrumbs = crumbs[-breadcrumb_count:]

    return ParseResult(records=len(records), runs=runs, unparsed_lines=orphan)
