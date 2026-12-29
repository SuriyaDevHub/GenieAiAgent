"""Database models and session handling (SQLAlchemy 2.0).

SQLite is used for local development; UAT/PROD use SQL Server through
GENIE_DATABASE_URL=mssql+pyodbc://… (install the `mssql` extra).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.types import TypeDecorator

from genie_ai.config import get_settings


class UTCDateTime(TypeDecorator):
    """A time stored in UTC that always comes back with its zone. SQLite drops the zone, so a time read back looked
    like local time and the console showed it hours off (e.g. "6 h ago" in India for a run just now)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if isinstance(value, datetime) and value.tzinfo is not None:
            value = value.astimezone(UTC)
            if dialect.name == "sqlite":
                value = value.replace(tzinfo=None)
        return value

    def process_result_value(self, value, dialect):
        if isinstance(value, datetime):
            return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return value


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class KbImport(Base):
    """One uploaded Jira export (CSV)."""

    __tablename__ = "kb_imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    uploaded_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    uploaded_by: Mapped[str] = mapped_column(String(100))
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    columns: Mapped[list] = mapped_column(JSON, default=list)
    mapping: Mapped[dict] = mapped_column(JSON, default=dict)
    filters: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="uploaded")  # uploaded|processing|processed|failed
    source: Mapped[str | None] = mapped_column(String(20), nullable=True, default="csv")  # csv | jira
    stats: Mapped[dict] = mapped_column(JSON, default=dict)
    raw_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class KbDocument(Base):
    """One preprocessed (cleaned + masked) historical ticket."""

    __tablename__ = "kb_documents"
    __table_args__ = (UniqueConstraint("import_id", "jira_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_id: Mapped[int] = mapped_column(ForeignKey("kb_imports.id", ondelete="CASCADE"), index=True)
    jira_key: Mapped[str] = mapped_column(String(50), index=True)
    status: Mapped[str] = mapped_column(String(50), default="")
    created: Mapped[str] = mapped_column(String(50), default="")
    resolved: Mapped[str] = mapped_column(String(50), default="")
    summary: Mapped[str] = mapped_column(Text, default="")  # masked
    exception_type: Mapped[str] = mapped_column(String(255), default="")
    signature: Mapped[str] = mapped_column(String(40), default="", index=True)
    masked_text: Mapped[str] = mapped_column(Text)
    text_hash: Mapped[str] = mapped_column(String(64), index=True)
    est_tokens: Mapped[int] = mapped_column(Integer, default=0)
    included: Mapped[bool] = mapped_column(Boolean, default=True)
    exclude_reason: Mapped[str] = mapped_column(String(200), default="")
    masking_counts: Mapped[dict] = mapped_column(JSON, default=dict)
    # Fix evidence (all text masked). Tier: A = written fix field or reviewer-approved; B = derived from comments
    # or AI (L2 only until approved); C = symptom only, no fix found.
    tier: Mapped[str | None] = mapped_column(String(2), nullable=True)
    fix_source: Mapped[str | None] = mapped_column(String(20), nullable=True)  # field | description | comment | ai | reviewer
    symptom_text: Mapped[str | None] = mapped_column(Text, nullable=True)  # masked text without cause / fix
    root_cause: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [{"n": comment no., "score", "labels"}]
    comments: Mapped[list | None] = mapped_column(JSON, nullable=True)  # masked: [{"n","at","role","score","labels","text"}]
    sections: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # masked description sections (problem/cause/resolution)
    group_key: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    review_status: Mapped[str | None] = mapped_column(String(20), nullable=True)  # pending | approved | rejected
    reviewed_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    ai: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # last AI extraction result (masked)
    user_text: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # L2's "What to tell the user": {message, steps}
    problem_group: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # KbGroup.id (2+ similar tickets)
    group_locked: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # set by L2 split / merge: regroup keeps it
    # Knowledge articles (Dec 2026): what the ticket is about, read without AI (and with AI when asked)
    bot: Mapped[str | None] = mapped_column(String(100), nullable=True)  # from the summary "IM - Task - …" when known
    task: Mapped[str | None] = mapped_column(String(200), nullable=True)
    links: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [{"type": "Duplicate", "dir": "out", "key": "X-1"}]
    reopened: Mapped[int | None] = mapped_column(Integer, nullable=True)  # times moved back out of Done (change history)
    updated: Mapped[str | None] = mapped_column(String(50), nullable=True)  # Jira "updated" – incremental sync
    extraction: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # structured: problem, symptoms, errors, rca …


class KbGroup(Base):
    """Tickets about the same problem (similar problem text). One approved card per group goes into the index."""

    __tablename__ = "kb_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(300), default="")  # masked
    status: Mapped[str] = mapped_column(String(20), default="proposed", index=True)  # proposed | approved | rejected
    root_cause: Mapped[str] = mapped_column(Text, default="")  # masked
    # several fixes / workarounds per problem: [{"kind": "fix"|"workaround", "text", "source", "added_by", "at"}]
    solutions: Mapped[list] = mapped_column(JSON, default=list)
    user_text: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # L2's "What to tell the user": {message, steps}
    card_doc_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    new_members: Mapped[int] = mapped_column(Integer, default=0)  # joined after approval – worth a look
    approved_by: Mapped[str] = mapped_column(String(100), default="")
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class KbArticle(Base):
    """One knowledge article per problem and root cause, backed by its Jira tickets (members).

    draft (no fix yet – a knowledge gap) → review → published → revalidate (a new ticket joined / one reopened) →
    published again; retired / rejected never answer. Only published articles with a root cause that is not merely
    suspected answer users; everything else is L2-only context."""

    __tablename__ = "kb_articles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bot: Mapped[str] = mapped_column(String(100), default="", index=True)
    title: Mapped[str] = mapped_column(String(300), default="")  # all text masked
    status: Mapped[str] = mapped_column(String(20), default="review", index=True)
    problem: Mapped[str] = mapped_column(Text, default="")
    symptoms: Mapped[list] = mapped_column(JSON, default=list)
    error_signatures: Mapped[list] = mapped_column(JSON, default=list)
    root_cause: Mapped[str] = mapped_column(Text, default="")
    rca_status: Mapped[str] = mapped_column(String(20), default="unknown")  # confirmed | unconfirmed | unknown
    other_causes: Mapped[list] = mapped_column(JSON, default=list)  # suspected / disproved causes, kept for L2
    investigation: Mapped[list] = mapped_column(JSON, default=list)
    solutions: Mapped[list] = mapped_column(JSON, default=list)  # [{"kind": "fix"|"workaround", "text", "source"}]
    validation: Mapped[list] = mapped_column(JSON, default=list)
    prevention: Mapped[list] = mapped_column(JSON, default=list)
    user_text: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # L2's "What to tell the user"
    ai_fix: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # last AI fix suggestion (L2 only, on click)
    evidence: Mapped[list] = mapped_column(JSON, default=list)  # [{"jira_key", "where", "type", "statement"}]
    conflicts: Mapped[list] = mapped_column(JSON, default=list)  # differing fixes / causes worth a look
    related: Mapped[list] = mapped_column(JSON, default=list)  # [{"id", "score"}] 0.70–0.85: related, not merged
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    needs_check: Mapped[bool] = mapped_column(Boolean, default=False)  # grouped by similarity, not identical
    check_reason: Mapped[str] = mapped_column(String(300), default="")
    revalidate_reason: Mapped[str] = mapped_column(String(300), default="")
    auto_published: Mapped[bool] = mapped_column(Boolean, default=False)  # fix from Jira's Resolution description
    edited: Mapped[bool] = mapped_column(Boolean, default=False)  # L2 changed the text: regroup keeps it
    version: Mapped[int] = mapped_column(Integer, default=1)
    card_doc_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    family_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # unused (families removed)
    approve_batch: Mapped[str | None] = mapped_column(String(40), nullable=True)
    proven_runs: Mapped[int | None] = mapped_column(Integer, nullable=True)  # real reruns that worked with this answer
    last_proven_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)  # "approve family" – for undo
    published_by: Mapped[str] = mapped_column(String(100), default="")
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class KbMember(Base):
    """Which article a Jira ticket belongs to (by key, so re-imports keep it). locked = L2 put it there."""

    __tablename__ = "kb_article_members"

    jira_key: Mapped[str] = mapped_column(String(50), primary_key=True)
    article_id: Mapped[int] = mapped_column(Integer, index=True)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    how: Mapped[str] = mapped_column(String(200), default="")  # "Jira duplicate link", "similar 0.91 (problem 0.94 …)"
    score: Mapped[float] = mapped_column(Float, default=0.0)
    added_by: Mapped[str] = mapped_column(String(100), default="genie-ai")
    added_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class KbMerge(Base):
    """One L2 merge of related knowledge articles into one, with what is needed to undo it."""

    __tablename__ = "kb_merges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target_id: Mapped[int] = mapped_column(Integer, index=True)
    sources: Mapped[list] = mapped_column(JSON, default=list)  # article ids merged in
    before: Mapped[dict] = mapped_column(JSON, default=dict)  # target / sources / members / labels as they were
    version_after: Mapped[int] = mapped_column(Integer, default=0)  # undo only while the target is unchanged since
    by: Mapped[str] = mapped_column(String(100), default="")
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    undone_by: Mapped[str] = mapped_column(String(100), default="")
    undone_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class KbPairLabel(Base):
    """L2's answer to "same problem?" for two tickets – a grouping rule (same = keep together, different = never
    together) and the yardstick for how good the automatic grouping is."""

    __tablename__ = "kb_pair_labels"
    __table_args__ = (UniqueConstraint("a_key", "b_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    a_key: Mapped[str] = mapped_column(String(50), index=True)
    b_key: Mapped[str] = mapped_column(String(50), index=True)
    label: Mapped[str] = mapped_column(String(10))  # same | different
    source: Mapped[str] = mapped_column(String(20), default="l2")  # l2 | split | merge
    by: Mapped[str] = mapped_column(String(100), default="")
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class EmbeddingCache(Base):
    """Vectors cached by (model, text hash) so a rebuild never pays twice."""

    __tablename__ = "embedding_cache"

    model: Mapped[str] = mapped_column(String(100), primary_key=True)
    text_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    dimensions: Mapped[int] = mapped_column(Integer)
    vector: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class IndexVersion(Base):
    __tablename__ = "index_versions"

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    created_by: Mapped[str] = mapped_column(String(100))
    provider: Mapped[str] = mapped_column(String(50))
    model: Mapped[str] = mapped_column(String(100))
    dimensions: Mapped[int] = mapped_column(Integer)
    doc_count: Mapped[int] = mapped_column(Integer)
    path: Mapped[str] = mapped_column(String(500))
    checksum: Mapped[str] = mapped_column(String(64))
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    import_ids: Mapped[list] = mapped_column(JSON, default=list)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|running|succeeded|failed
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class Run(Base):
    """One bot run reported by GenieGuard (or found in the end-of-run log folder).

    user_id / machine are routing data for notifications; they are never sent to the AI platform.
    """

    __tablename__ = "runs"

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    origin: Mapped[str] = mapped_column(String(20), default="guard")  # guard | log_fallback | replay
    bot: Mapped[str] = mapped_column(String(100), default="", index=True)
    task: Mapped[str | None] = mapped_column(String(150), nullable=True, default="", index=True)
    bot_version: Mapped[str] = mapped_column(String(50), default="")
    user_id: Mapped[str] = mapped_column(String(100), default="")
    machine: Mapped[str] = mapped_column(String(100), default="")
    mode: Mapped[str] = mapped_column(String(20), default="attended")
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    failure_type: Mapped[str] = mapped_column(String(30), default="")
    last_step: Mapped[str] = mapped_column(Text, default="")  # masked
    write_step_reached: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[str] = mapped_column(String(40), default="")
    ended_at: Mapped[str] = mapped_column(String(40), default="")
    source_key: Mapped[str] = mapped_column(String(500), default="")
    received_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    # the user's PC clock: minutes east of UTC, and how it is known (genieguard | estimated | bot default)
    utc_offset_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tz_source: Mapped[str | None] = mapped_column(String(20), nullable=True)


SIM_CLEARED_REASON = "Simulated test data cleared"  # closed by the workbench's Clear; never counted as real history
DEMO_RESET_REASON = "Live demo reset"  # older rows (the Live demo was removed in Dec 2026); also never counted


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.run_id"), unique=True)
    bot: Mapped[str] = mapped_column(String(100), default="", index=True)
    task: Mapped[str | None] = mapped_column(String(150), nullable=True, default="", index=True)
    signature: Mapped[str] = mapped_column(String(40), default="", index=True)
    exception_type: Mapped[str] = mapped_column(String(255), default="")
    error_message: Mapped[str] = mapped_column(Text, default="")  # masked, normalised
    category: Mapped[str] = mapped_column(String(30), index=True)
    source: Mapped[str] = mapped_column(String(20))  # dependency | verified | rule | history | ai | none
    rule_id: Mapped[str] = mapped_column(String(100), default="")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    state: Mapped[str] = mapped_column(String(30), default="DIAGNOSED", index=True)
    decision: Mapped[dict] = mapped_column(JSON, default=dict)  # the status document sent to GenieGuard
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)  # masked: groups, breadcrumbs, similar tickets
    dependency_incident_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    known_issue_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # L2 removed this run from a known issue (different cause): it is never grouped back into that issue
    ki_removed_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # how this run was grouped ("same rule", "same error", "similar 0.94", "same error in shared code …")
    ki_match: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # a possible known issue that was not similar enough to group automatically: {"ki_id", "score", "why"}
    ki_suggest: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    status_written: Mapped[bool] = mapped_column(Boolean, default=False)
    # fix verification: rerun_run_id, result (success | failed), trigger, at
    outcome: Mapped[dict] = mapped_column(JSON, default=dict)
    # human review (Prod Support): was the category right?
    reviewed_by: Mapped[str] = mapped_column(String(100), default="")
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    review_verdict: Mapped[str] = mapped_column(String(20), default="")  # correct | wrong
    corrected_category: Mapped[str] = mapped_column(String(30), default="")
    review_note: Mapped[str] = mapped_column(Text, default="")
    closed_reason: Mapped[str] = mapped_column(String(200), default="")
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    wait_from: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)  # fix released at
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class WorkClaim(Base):
    """"Assign to me" on an item of L2's My Work list, so two people do not take the same one."""

    __tablename__ = "work_claims"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)  # e.g. ki:3, inc:12, ticket:GIAT-7
    user: Mapped[str] = mapped_column(String(100))
    claimed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class LongRun(Base):
    """One bot run as GenieGuard reports it (incidents/watch/<run_id>.json): started, every few minutes while it runs,
    and its end – the Run monitor (FR-26). A run that passes its task's long-run limit is a long run (is_long, LR-n):
    not an error – no L1 answer, no e-mail to the user, no ticket. If the run fails, the incident with the same run ID
    carries this history (incident_id). Rows from before the Run monitor have is_long NULL: they were all long runs."""

    __tablename__ = "long_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    bot: Mapped[str] = mapped_column(String(100), default="", index=True)
    task: Mapped[str] = mapped_column(String(150), default="")
    user_id: Mapped[str] = mapped_column(String(100), default="", index=True)
    machine: Mapped[str] = mapped_column(String(100), default="")
    mode: Mapped[str] = mapped_column(String(20), default="attended")
    started_at: Mapped[str] = mapped_column(String(40), default="")  # the PC's clock, with its offset
    # RUNNING (normal) · WATCHING (long run, busy) · QUIET · LOST · FINISHED · FAILED – every run, not only long ones
    state: Mapped[str] = mapped_column(String(20), default="RUNNING", index=True)
    result: Mapped[str] = mapped_column(String(20), default="")  # completed partial failed hung crash lost
    is_long: Mapped[bool] = mapped_column(Boolean, default=False, index=True)  # passed the long-run limit
    parent_run_id: Mapped[str] = mapped_column(String(64), default="")  # this run was the rerun of that failure
    minutes_running: Mapped[float] = mapped_column(Float, default=0.0)
    silent_minutes: Mapped[float] = mapped_column(Float, default=0.0)
    busy: Mapped[bool] = mapped_column(Boolean, default=True)
    last_step: Mapped[str] = mapped_column(Text, default="")  # masked
    progress: Mapped[str] = mapped_column(String(100), default="")  # "500 / 20000" when the bot logs it
    processes: Mapped[list] = mapped_column(JSON, default=list)  # e.g. ["IM.exe", "EXCEL.EXE"]
    points: Mapped[list] = mapped_column(JSON, default=list)  # one per report: at, min, silent, busy, cpu, lines
    alerts: Mapped[dict] = mapped_column(JSON, default=dict)  # team e-mails sent: limit / quiet / lost
    incident_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    last_seen: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


INCIDENT_STATES = ("DIAGNOSED", "AWAITING_RERUN", "RESOLVED", "FIX_FAILED", "TICKET_REQUESTED", "TICKET_RAISED", "TICKET_RESOLVED",
                   "CLOSED")


class CodeFinding(Base):
    """A [WARN]/[WARNING] line type: a code issue that did not stop the run. L2 only – never a user incident."""

    __tablename__ = "code_findings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bot: Mapped[str] = mapped_column(String(100), default="", index=True)
    signature: Mapped[str] = mapped_column(String(40), unique=True, index=True)  # bot + normalised warning
    message: Mapped[str] = mapped_column(Text, default="")  # masked, normalised
    sample: Mapped[str] = mapped_column(Text, default="")  # masked first line(s) of one occurrence
    status: Mapped[str] = mapped_column(String(20), default="new")  # new | acknowledged | fixed | ignored
    # code = [WARNING] code issue (for developers) | data = [WARNING] [DATA] input problem the bot carried on with
    kind: Mapped[str | None] = mapped_column(String(10), nullable=True, default="code", index=True)
    occurrences: Mapped[int] = mapped_column(Integer, default=0)
    first_seen: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    l2_cause: Mapped[str] = mapped_column(Text, default="")  # masked
    l2_fix: Mapped[str] = mapped_column(Text, default="")  # masked
    fixed_in: Mapped[str] = mapped_column(String(50), default="")
    jira_key: Mapped[str] = mapped_column(String(50), default="")
    kb_doc_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by: Mapped[str] = mapped_column(String(100), default="")
    updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    ai_suggestion: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # on request by L2 – advice, never a fix
    # pasted-code fix suggestion (Phase 1): the AI answer + a fingerprint of the code – never the code itself
    code_fix: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class CodeFindingHit(Base):
    """One run that logged the warning (counts per run, user and task)."""

    __tablename__ = "code_finding_hits"
    __table_args__ = (UniqueConstraint("finding_id", "run_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    finding_id: Mapped[int] = mapped_column(ForeignKey("code_findings.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[str] = mapped_column(String(64), index=True)
    bot: Mapped[str] = mapped_column(String(100), default="")
    task: Mapped[str] = mapped_column(String(150), default="")
    user_id: Mapped[str] = mapped_column(String(100), default="")
    incident_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the user incident of the same run
    count: Mapped[int] = mapped_column(Integer, default=1)
    seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class KnownIssue(Base):
    """One root cause seen in several runs (any user, any task of a bot) – one record and one Jira ticket for all."""

    __tablename__ = "known_issues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bot: Mapped[str] = mapped_column(String(100), default="", index=True)
    match_kind: Mapped[str] = mapped_column(String(20))  # rule | error | similar
    match_key: Mapped[str] = mapped_column(String(100), default="", index=True)  # rule id or error key
    title: Mapped[str] = mapped_column(String(255), default="")
    category: Mapped[str] = mapped_column(String(30), default="")
    exception_type: Mapped[str] = mapped_column(String(255), default="")
    error_message: Mapped[str] = mapped_column(Text, default="")  # masked sample
    vector: Mapped[list | None] = mapped_column(JSON, nullable=True)  # embedding of the masked error (similar match)
    # proposed (waiting for L2) | confirmed (L2 owns it; users are told) | fix_released (Jira Done – waiting for the
    # users' reruns) | resolved (fix verified) | closed_not_fixed (Jira closed as Won't Do / Duplicate …) |
    # regression (same error after the fix – waiting for L2) | dismissed (not one issue)
    status: Mapped[str] = mapped_column(String(20), default="proposed", index=True)
    jira_key: Mapped[str] = mapped_column(String(50), default="", index=True)
    workaround: Mapped[str] = mapped_column(Text, default="")  # masked; shown to every affected user
    l2_note: Mapped[str] = mapped_column(Text, default="")
    regression: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    created_by: Mapped[str] = mapped_column(String(100), default="system")
    confirmed_by: Mapped[str] = mapped_column(String(100), default="")
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_digest_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    jira_attempts: Mapped[int] = mapped_column(Integer, default=0)
    fix_text: Mapped[str | None] = mapped_column(Text, nullable=True)  # masked "Resolution description" from Jira
    jira_resolution: Mapped[str | None] = mapped_column(String(100), nullable=True)  # Fixed, Done, Won't Do …
    previous_keys: Mapped[list | None] = mapped_column(JSON, nullable=True)  # earlier tickets (regressions)
    fix_closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)  # verified
    # In Testing round (L2 put the ticket in "In Testing"): {"round", "started_at", "reminded_at", "ready_at",
    # "overdue_at", "failed": {user_id: iso time}} – the service never moves the ticket to Done itself
    testing: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # extra match conditions added by L2 (same builder as rules): [{"exception_types": [...], "message_contains": [...]}]
    conditions: Mapped[list] = mapped_column(JSON, default=list)
    # L2's check of the L1 answer users got, made once for the whole group:
    # {"verdict": correct|wrong|partial, "corrected_category", "steps", "note", "approved": [signatures], "by", "at"}
    l1_check: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # every affected user's rerun passed: {"from": status before, "at", "users", "runs", "tasks"}
    rerun_check: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # automatic grouping: "high" (same rule / same cleaned error) or "medium" (similar error) – medium is flagged for L2
    confidence: Mapped[str | None] = mapped_column(String(10), nullable=True)
    needs_check: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # the same problem in other bots (cross-bot issue: same error in the same shared code) – the main bot is `bot`
    other_bots: Mapped[list | None] = mapped_column(JSON, nullable=True)
    shared_frame: Mapped[str | None] = mapped_column(String(300), nullable=True)  # e.g. Genie.Common.IconLogin.Login


class TicketRequest(Base):
    """A ticket the user submitted from GenieGuard (or auto-submitted for an unattended run). Jira creation: W5."""

    __tablename__ = "ticket_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id"), unique=True)
    run_id: Mapped[str] = mapped_column(String(64), index=True)
    source: Mapped[str] = mapped_column(String(20), default="user")  # user | auto
    user_id: Mapped[str] = mapped_column(String(100), default="")
    urgency: Mapped[str] = mapped_column(String(20), default="normal")
    comments_raw: Mapped[str] = mapped_column(Text, default="")  # for the Jira ticket only; never sent to the AI
    comments_masked: Mapped[str] = mapped_column(Text, default="")  # shown in the console
    # pending | raised (created by the service) | linked (added to an open duplicate) | handled (key entered by L2)
    # | rejected | failed (Jira kept refusing – retry from the console)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    kind: Mapped[str | None] = mapped_column(String(20), nullable=True, default="support")  # support | access
    jira_key: Mapped[str] = mapped_column(String(50), default="")
    team_told_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)  # Add me → team
    jira_attempts: Mapped[int] = mapped_column(Integer, default=0)
    jira_error: Mapped[str] = mapped_column(Text, default="")
    handled_by: Mapped[str] = mapped_column(String(100), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    submitted_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class JiraTicket(Base):
    """A Genie L2 Jira ticket the service created or was told about; synced for status updates to users."""

    __tablename__ = "jira_tickets"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    bot: Mapped[str] = mapped_column(String(100), default="")
    task: Mapped[str | None] = mapped_column(String(150), nullable=True, default="")
    kind: Mapped[str | None] = mapped_column(String(20), nullable=True, default="support")  # support | access
    signature: Mapped[str] = mapped_column(String(40), default="", index=True)
    summary: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(60), default="")
    status_category: Mapped[str] = mapped_column(String(20), default="new")  # new | indeterminate | done
    resolution: Mapped[str] = mapped_column(String(100), default="")
    assignee: Mapped[str] = mapped_column(String(200), default="")
    occurrences: Mapped[int] = mapped_column(Integer, default=1)
    created_by_service: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    synced_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)  # to spot reopens
    # SLA: first time L2 picked it up (assignee set or status moved off "To do"), and the last status change
    picked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    status_changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    layout: Mapped[str] = mapped_column(String(10), default="")  # "v2" = standard Genie layout (refreshed by us)
    desc_dirty: Mapped[bool] = mapped_column(Boolean, default=False)  # new incidents since the last refresh
    desc_updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class Notification(Base):
    """Email outbox. Recipients are resolved when sent; outside PROD the allow-list applies."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True)
    incident_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    ref: Mapped[str] = mapped_column(String(100), default="")  # Jira key, outage id …
    targets: Mapped[list] = mapped_column(JSON, default=list)  # user:<id> | prod_support | owner:<dep> | address
    recipients: Mapped[list] = mapped_column(JSON, default=list)  # resolved addresses actually used
    redirected: Mapped[int] = mapped_column(Integer, default=0)  # recipients replaced / dropped by the allow-list
    subject: Mapped[str] = mapped_column(String(255))
    body_html: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    # queued | sent | logged (provider=log) | skipped (nobody to send to) | suppressed (allow-list) | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class DirectoryEntry(Base):
    """Cached employee number → email lookups (sign-in token / Exchange / static file)."""

    __tablename__ = "directory_cache"

    user_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    email: Mapped[str] = mapped_column(String(255), default="")
    display_name: Mapped[str] = mapped_column(String(200), default="")
    found: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(20), default="")
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class SystemDef(Base):
    """A system the bots depend on (was config/dependencies.yaml). Edited by L2 in the console."""

    __tablename__ = "systems"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by: Mapped[str] = mapped_column(String(100), default="system")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class RuleDef(Base):
    """A known-error rule (was config/rules.yaml). Checked in `position` order; first match wins."""

    __tablename__ = "rules"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, default=0, index=True)
    data: Mapped[dict] = mapped_column(JSON)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by: Mapped[str] = mapped_column(String(100), default="system")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class KnowledgeVersion(Base):
    """Every saved version of a rule or system – who, when, what (roll back = save an old version again)."""

    __tablename__ = "knowledge_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), index=True)  # rule | system
    item_id: Mapped[str] = mapped_column(String(100), index=True)
    version: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(JSON)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    action: Mapped[str] = mapped_column(String(20), default="saved")  # seeded | created | saved | disabled | restored
    changed_by: Mapped[str] = mapped_column(String(100), default="system")
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class ControlSetting(Base):
    """Runtime switches Prod Support can change without a restart (pilot mode, kill switches)."""

    __tablename__ = "control_settings"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)  # {"v": <value>}
    updated_by: Mapped[str] = mapped_column(String(100), default="")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class Signoff(Base):
    """Manual go-live checks (guardrails, briefings, rollback test) – who confirmed what, and when."""

    __tablename__ = "signoffs"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    signed_by: Mapped[str] = mapped_column(String(100))
    note: Mapped[str] = mapped_column(Text, default="")
    signed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class VerifiedAnswer(Base):
    """Prod Support-approved answer for an error signature (the zero-token cache)."""

    __tablename__ = "verified_answers"

    signature: Mapped[str] = mapped_column(String(40), primary_key=True)
    bot: Mapped[str] = mapped_column(String(100), default="")
    answer: Mapped[dict] = mapped_column(JSON)  # category, title, message, user_steps, rerun_safe
    approved_by: Mapped[str] = mapped_column(String(100))
    approved_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    hit_count: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    proven_count: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)  # reruns that succeeded with it
    failed_count: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)  # reruns that failed again


class AiSuggestion(Base):
    """An AI answer that a successful rerun proved: a KB entry and a rule draft waiting for one L2 click."""

    __tablename__ = "ai_suggestions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    signature: Mapped[str] = mapped_column(String(40), index=True)
    incident_id: Mapped[int] = mapped_column(Integer)  # the incident whose rerun succeeded first
    bot: Mapped[str] = mapped_column(String(100), default="")
    task: Mapped[str | None] = mapped_column(String(150), nullable=True, default="")
    exception_type: Mapped[str] = mapped_column(String(255), default="")
    error_message: Mapped[str] = mapped_column(Text, default="")  # masked
    answer: Mapped[dict] = mapped_column(JSON, default=dict)  # category, title, message, user_steps, technical_summary
    rule_id: Mapped[str] = mapped_column(String(100), default="")
    rule: Mapped[dict] = mapped_column(JSON, default=dict)  # rule draft (rules_store format)
    kb_doc_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    proven_count: Mapped[int] = mapped_column(Integer, default=1)
    incident_ids: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)  # pending | approved | rejected
    decided_by: Mapped[str] = mapped_column(String(100), default="")
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class GlossaryEntry(Base):
    """The Genie team's own exception types with a one-line meaning – given to the AI when the error matches."""

    __tablename__ = "exception_glossary"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    meaning: Mapped[str] = mapped_column(Text, default="")
    usual_fix: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(30), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    used_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_by: Mapped[str] = mapped_column(String(100), default="")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class DependencyIncident(Base):
    __tablename__ = "dependency_incidents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dependency_id: Mapped[str] = mapped_column(String(100), index=True)
    state: Mapped[str] = mapped_column(String(20), default="OPEN", index=True)  # SUSPECTED | OPEN | RECOVERED
    source: Mapped[str] = mapped_column(String(20))  # log | correlation | manual | probe
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    recovered_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    affected_runs: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(Text, default="")
    opened_by: Mapped[str] = mapped_column(String(100), default="system")
    user_message: Mapped[str] = mapped_column(Text, default="")  # what users are told while it is down (declared)
    eta: Mapped[str] = mapped_column(String(100), default="")  # expected back, as typed ("15:00", "end of day")


class TokenUsage(Base):
    __tablename__ = "token_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    purpose: Mapped[str] = mapped_column(String(30))  # diagnosis | embedding_query | embedding_index
    model: Mapped[str] = mapped_column(String(100))
    incident_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)


class IntakeObject(Base):
    """Which mailbox items / log files were already handled (idempotent polling)."""

    __tablename__ = "intake_objects"

    key: Mapped[str] = mapped_column(String(500), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # incoming | log
    etag: Mapped[str] = mapped_column(String(100), default="")
    status: Mapped[str] = mapped_column(String(20), default="done")  # done | failed | skipped
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    run_id: Mapped[str] = mapped_column(String(64), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class UserSession(Base):
    """Console login session (GENIE_AUTH_MODE=login). Only a hash of the cookie value is stored."""

    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[str] = mapped_column(String(100), index=True)
    display_name: Mapped[str] = mapped_column(String(200), default="")
    role: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class AuditLog(Base):
    """Insert-only audit trail. Never stores raw values."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(100))
    entity: Mapped[str] = mapped_column(String(50))
    entity_id: Mapped[str] = mapped_column(String(100), default="")
    details: Mapped[dict] = mapped_column(JSON, default=dict)


_engine = None
_SessionLocal: sessionmaker[Session] | None = None


class BotTask(Base):
    """A bot task found in the log folders (BOT_LOG/<bot>/<task>/…) or in a GenieGuard report.

    Nothing has to be configured: a new folder becomes a new row. Managers can switch a task off or give it its own
    write-step messages on the Bots & tasks page.
    """

    __tablename__ = "bot_tasks"
    __table_args__ = (UniqueConstraint("bot", "task"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bot: Mapped[str] = mapped_column(String(100))
    task: Mapped[str] = mapped_column(String(150))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)  # False = its logs are not triaged
    write_step_markers: Mapped[list | None] = mapped_column(JSON, nullable=True)  # None = the global list
    notes: Mapped[str] = mapped_column(String(500), default="")
    first_seen: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    runs: Mapped[int] = mapped_column(Integer, default=0)


class AiCall(Base):
    """One call to the AI platform: what it was asked (masked, after the leak check) and what it answered.
    Kept 90 days for audit, then deleted automatically. Managers only."""

    __tablename__ = "ai_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    purpose: Mapped[str] = mapped_column(String(30), index=True)  # diagnosis | l2_suggestion | kb_fix
    model: Mapped[str] = mapped_column(String(100), default="")
    run_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    incident_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    ref: Mapped[str] = mapped_column(String(100), default="")  # e.g. the Jira key for KB extraction
    prompt_version: Mapped[str] = mapped_column(String(20), default="")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    prompt: Mapped[str] = mapped_column(Text, default="")  # masked
    answer: Mapped[str] = mapped_column(Text, default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    error: Mapped[str] = mapped_column(String(300), default="")
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)


class HealthSample(Base):
    """One health check of a service component or a connection (kept 48 hours)."""

    __tablename__ = "health_samples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    kind: Mapped[str] = mapped_column(String(20))  # component | dependency
    name: Mapped[str] = mapped_column(String(50), index=True)
    status: Mapped[str] = mapped_column(String(10))  # ok | warn | down | off
    detail: Mapped[str] = mapped_column(String(300), default="")
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)


def _add_missing_columns(engine) -> None:
    """create_all() never changes an existing table: add columns that newer releases introduced (nullable)."""
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        have = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in have or col.primary_key:
                continue
            ddl = f"ALTER TABLE {table.name} ADD {col.name} {col.type.compile(dialect=engine.dialect)} NULL"
            with engine.begin() as conn:
                conn.execute(text(ddl))


def init_db(database_url: str | None = None) -> None:
    global _engine, _SessionLocal
    settings = get_settings()
    url = database_url or settings.database_url
    if url.startswith("sqlite:///"):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        path = url.removeprefix("sqlite:///")
        if path not in (":memory:", ""):
            from pathlib import Path

            Path(path).parent.mkdir(parents=True, exist_ok=True)
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    _engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True)
    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    # POC: create tables directly. Alembic migrations are introduced before the UAT deployment.
    Base.metadata.create_all(_engine)
    _add_missing_columns(_engine)


@contextmanager
def session_scope() -> Iterator[Session]:
    if _SessionLocal is None:
        init_db()
    assert _SessionLocal is not None
    session = _SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def audit(session: Session, actor: str, action: str, entity: str, entity_id: str | int = "", **details) -> None:
    session.add(AuditLog(actor=actor, action=action, entity=entity, entity_id=str(entity_id), details=details))
