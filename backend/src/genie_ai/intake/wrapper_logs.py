"""The Genie wrapper's own logs in the log bucket: Wrapper_logs/<bot>/<year>/<month>/<file>.

The wrapper writes one log per bot launch (on the PC: C:\\GenieWrapper_<ENV>\\<bot>_<date time>.txt) and uploads it
like the bot logs, but without a task folder. Its file names are not reliable, so files are picked by their S3
"last modified" time, and the user is read from the log itself. A file is read once per version (ETag); if it is
uploaded again with more lines, only the new lines are looked at.

A wrapper [ERROR] (bot download refused, Genie server unreachable, copy failed) becomes an incident with failure
type WRAPPER and no task – unless GenieGuard already reported the same wrapper failure (FR-33)."""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select

from genie_ai.config import get_settings
from genie_ai.db import ControlSetting, IntakeObject, Run, session_scope
from genie_ai.intake.log_keys import LogKey, relative_key

log = logging.getLogger(__name__)

KEY = "wrapper_logs"
DEFAULT_PREFIX = "Wrapper_logs/"
ORIGIN = "wrapper_log"
LABEL = "Genie wrapper"  # shown where a task name would be
SAME_FAILURE_WINDOW = timedelta(minutes=20)  # GenieGuard's report and the uploaded log of the same launch
USER_RE = re.compile(r"(?:logged[ -]?in user|user ?id|user name|psid|employee(?: no\.?| number| id)?)\s*[:=]\s*"
                     r"([A-Za-z0-9._\\-]{3,40})", re.IGNORECASE)
BOT_RE = re.compile(r"(?:bot selected|selected bot|bot name|bot)\s*[:=]\s*([^;\r\n]{1,60})", re.IGNORECASE)
VERSION_RE = re.compile(r"version\s*[:=]\s*(?:ver\.?\s*)?([0-9][0-9.]{0,20})", re.IGNORECASE)
READ_NOTE = re.compile(r"read=(\d+)")


# ── where the wrapper logs are (a database setting – no env change) ──────────────────────────────────────────────
def prefix() -> str:
    with session_scope() as s:
        row = s.get(ControlSetting, KEY)
        p = ((row.value or {}).get("prefix") if row else "") or DEFAULT_PREFIX
    return p.strip("/") + "/"


def save_prefix(value: str, actor: str) -> str:
    v = (value or "").strip().strip("/")
    if not re.fullmatch(r"[A-Za-z0-9._ -]{1,60}(/[A-Za-z0-9._ -]{1,60}){0,3}", v) or ".." in v:
        raise ValueError("Folder: letters, digits, '.', '_', '-' and '/' only, e.g. Wrapper_logs")
    with session_scope() as s:
        row = s.get(ControlSetting, KEY)
        if row is None:
            s.add(ControlSetting(key=KEY, value={"prefix": v + "/"}, updated_by=actor))
        else:
            row.value = {**(row.value or {}), "prefix": v + "/"}
            row.updated_by = actor
    return v + "/"


def sim_prefix() -> str:
    """The PC simulator's wrapper logs (DEV/UAT): Wrapper_logs_SIM/ – never mixed with real ones."""
    return prefix().rstrip("/") + "_SIM/"


def base_for(source: str) -> str:
    return sim_prefix() if source == "wrapper_sim" else prefix()


# ── listing ──────────────────────────────────────────────────────────────────────────────────────────────────────
def candidates(store, d_from: date, d_to: date, bot: str | None, source: str, diag: dict | None = None):
    """Wrapper logs last modified in the range: [(obj, LogKey)], newest first. The bot is the first folder."""
    base = base_for(source)
    found, listed, outside = [], 0, 0
    for obj in store.list(base):
        if not obj.key.lower().endswith((".log", ".txt")):
            continue
        if source != "wrapper_sim" and "_SIM/" in obj.key:
            continue
        listed += 1
        rel = relative_key(obj.key, base)
        b = rel.split("/", 1)[0] if "/" in rel else ""
        if not (d_from <= obj.modified.date() <= d_to):
            outside += 1
            continue
        if bot and b.strip().lower() != bot.strip().lower():
            continue
        found.append((obj, LogKey(bot=b, task="", started_at=obj.modified.astimezone(UTC).isoformat())))
    found.sort(key=lambda x: x[0].modified, reverse=True)  # file names are not reliable: last updated first
    if diag is not None:
        diag.update(prefix=base, files_listed=listed, outside_dates=outside, flat_listing=True, wrapper=True)
    return found


# ── reading one file ─────────────────────────────────────────────────────────────────────────────────────────────
def _full_key(key: str, base: str) -> str:
    return key if key.startswith(base) else base + relative_key(key, base)


def facts(text: str) -> dict:
    """User, bot and wrapper version from the log's first lines (the file name is not reliable)."""
    head = text[:4000]
    u, b, v = USER_RE.search(head), BOT_RE.search(head), VERSION_RE.search(head)
    return {"user_id": u.group(1).strip(" ;") if u else "", "bot": b.group(1).strip(" ;") if b else "",
            "version": v.group(1) if v else ""}


def _already_reported(user: str, bot: str, at: datetime) -> str:
    """GenieGuard uploaded the same wrapper failure (FR-33): its run id, else ''."""
    if not user:
        return ""
    with session_scope() as s:
        rows = s.scalars(select(Run).where(Run.origin == "guard", Run.failure_type == "WRAPPER", Run.user_id == user,
                                           Run.bot == bot)).all()
        for r in rows:
            t = r.received_at
            if t is not None and abs(t - at) <= SAME_FAILURE_WINDOW:
                return r.run_id
    return ""


def process(store, obj, lk: LogKey, base: str | None = None, simulated: bool = False) -> str:
    """Triage one wrapper log. done | skipped | failed – marks it, never raises."""
    from genie_ai.intake.log_outcome import classify
    from genie_ai.intake.log_text import decode_log
    from genie_ai.intake.poller import _mark, _read, log_run_id
    from genie_ai.intake.processor import process_run

    settings = get_settings()
    base = base or prefix()
    key = _full_key(obj.key, base)
    with session_scope() as s:
        st = s.get(IntakeObject, obj.key)
        before = int(m.group(1)) if st is not None and (m := READ_NOTE.search(st.error or "")) else 0
        reruns = (st.attempts if st is not None else 0)
    run_id = log_run_id(obj.key + (f"#{reruns}" if before else ""))
    try:
        data = _read(store, obj.key, settings, base)
        text = decode_log(data)
        new = text[before:] if 0 < before <= len(text) else text  # uploaded again: only the new lines
        f = facts(text)
        bot = lk.bot or f["bot"]
        note = f"read={len(text)}"
        if not classify(new, bot=bot, task="").is_error:
            _mark(obj.key, "log", "skipped", obj.etag, run_id, f"no wrapper error; {note}")
            return "skipped"
        at = obj.modified.astimezone(UTC) if getattr(obj, "modified", None) else datetime.now(UTC)
        dup = _already_reported(f["user_id"], bot, at)
        if dup:
            _mark(obj.key, "log", "skipped", obj.etag, dup, f"already reported by GenieGuard ({dup[:8]}); {note}")
            return "skipped"
        meta = {"bot": bot, "task": "", "user_id": f["user_id"], "bot_version": f["version"], "mode": "attended",
                "failure_type": "WRAPPER", "started_at": at.isoformat(), "uploaded_at": at.isoformat(),
                "simulated": simulated}
        body = (new if before else text).encode("utf-8")
        process_run(run_id, meta, body, origin=ORIGIN, source_key=key, store=store)
        _mark(obj.key, "log", "done", obj.etag, run_id, note)
        return "done"
    except Exception as e:  # noqa: BLE001 – one bad log must not stop the others
        log.warning("wrapper log %s failed: %s", run_id, type(e).__name__)
        _mark(obj.key, "log", "failed", obj.etag, run_id, f"{type(e).__name__}: {e}")
        return "failed"


def poll(store) -> dict:
    """Background poll (PILOT/PROD with automatic processing): new wrapper logs of the last hours."""
    from genie_ai.intake.poller import _seen

    s = get_settings()
    since = datetime.now(UTC) - timedelta(hours=s.intake_log_lookback_h)
    out = {"done": 0, "skipped": 0, "failed": 0}
    today = datetime.now(UTC).date()
    for obj, lk in candidates(store, since.date(), today, None, "wrapper"):
        if obj.modified < since or _seen(obj.key, obj.etag, s.intake_max_attempts):
            continue
        out[process(store, obj, lk)] += 1
    return out
