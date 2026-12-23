"""Long runs: a bot busy for a long time without writing to its log (large inputs can take 1–2 hours).

GenieGuard does not stop such a bot. It writes ``incidents/watch/<run_id>.json`` every few minutes instead and
Genie Pulse keeps one Long run record per run, visible to L2 only. It is not an error: no L1 answer, no user e-mail,
no ticket, no known issue, not counted as a failure. How it ends:

* the bot completes            → FINISHED ("finished after 1 h 52 min"), kept for L2 to look up;
* the bot fails / really hangs → GenieGuard uploads log.txt + meta.json with the SAME run ID; the normal incident is
                                 created and this record links to it (FAILED), so the waiting history stays with it;
* no news for ``lost_after_min`` → LOST (PC off, user logged off, GenieGuard closed); a later report revives it.

The team gets one e-mail per run when it passes the hard limit, when it goes quiet (no CPU or disk activity) or when
contact is lost. Counts and the record number only – never the user's ID.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from genie_ai.db import ControlSetting, Incident, LongRun, audit, session_scope, utcnow

log = logging.getLogger(__name__)

KEY = "long_run_limits"
DEFAULTS = {"long_after_min": 15, "hang_idle_min": 30, "report_every_min": 5, "hard_limit_min": 180,
            "lost_after_min": 15}
LIMITS = {"long_after_min": (1, 600), "hang_idle_min": (2, 600), "report_every_min": (1, 60),
          "hard_limit_min": (10, 1440), "lost_after_min": (5, 240)}
ACTIVE = ("WATCHING", "QUIET", "LOST")
MAX_POINTS = 300
PROGRESS_RE = re.compile(r"^\s*\d[\d,]{0,9}\s*/\s*\d[\d,]{0,9}\s*$")


# ── limits (Database, not env: Long runs → Limits) ───────────────────────────────────
def _clean(values: dict) -> dict:
    out = {}
    for k, (lo, hi) in LIMITS.items():
        if k in values and values[k] not in (None, ""):
            try:
                out[k] = max(lo, min(hi, int(float(values[k]))))
            except (TypeError, ValueError):
                continue
    return out


def task_key(bot: str, task: str) -> str:
    return f"{(bot or '').strip()}|{(task or '').strip()}"


def limits() -> dict:
    """{"default": {...}, "tasks": {"BOT|Task": {...only the overridden values}}}"""
    with session_scope() as s:
        row = s.get(ControlSetting, KEY)
        v = row.value if row and isinstance(row.value, dict) else {}
    tasks = {k: _clean(x) for k, x in (v.get("tasks") or {}).items() if isinstance(x, dict) and _clean(x)}
    return {"default": {**DEFAULTS, **_clean(v.get("default") or {})}, "tasks": tasks}


def limits_for(bot: str, task: str, lim: dict | None = None) -> dict:
    lim = lim or limits()
    return {**lim["default"], **lim["tasks"].get(task_key(bot, task), {})}


def set_limits(values: dict, actor: str) -> dict:
    cur = limits()
    if isinstance(values.get("default"), dict):
        cur["default"] = {**cur["default"], **_clean(values["default"])}
    if isinstance(values.get("tasks"), dict):
        cur["tasks"] = {str(k)[:260]: _clean(x) for k, x in values["tasks"].items()
                        if "|" in str(k) and isinstance(x, dict) and _clean(x)}
    if cur["default"]["hang_idle_min"] < 2 or cur["default"]["long_after_min"] < 1:
        raise ValueError("limits too small")
    with session_scope() as s:
        row = s.get(ControlSetting, KEY) or ControlSetting(key=KEY)
        row.value = cur
        s.merge(row)
        audit(s, actor, "long_run_limits", "control", KEY, **cur["default"], tasks=len(cur["tasks"]))
    try:  # GenieGuard reads the limits from status/dependencies.json before each start
        from genie_ai.intake.processor import publish_dependencies

        publish_dependencies()
    except Exception as e:  # noqa: BLE001
        log.warning("dependencies.json not republished: %s", type(e).__name__)
    return cur


# ── intake ───────────────────────────────────────────────────────────────────────────
def _s(doc: dict, k: str, n: int) -> str:
    v = doc.get(k)
    return str(v).strip()[:n] if v is not None else ""


def _f(doc: dict, k: str) -> float:
    try:
        return max(0.0, round(float(doc.get(k) or 0), 1))
    except (TypeError, ValueError):
        return 0.0


def ingest(run_id: str, doc: dict, now: datetime | None = None) -> int:
    """One watch report from GenieGuard. Idempotent per report; returns the Long run id."""
    from genie_ai.masking.masker import get_masker

    now = now or utcnow()
    phase = _s(doc, "phase", 20).lower() or "long_run"
    if phase not in ("long_run", "quiet", "completed", "failed"):
        raise ValueError(f"unknown phase {phase!r}")
    masker = get_masker()
    step = masker.mask(_s(doc, "last_step", 500)).text if doc.get("last_step") else ""
    progress = _s(doc, "progress", 40)
    progress = progress if PROGRESS_RE.match(progress) else ""
    procs = [re.sub(r"[^\w.\- ]", "", str(p))[:60] for p in (doc.get("processes") or [])[:8]]
    point = {"at": now.isoformat(), "min": _f(doc, "minutes_running"), "silent": _f(doc, "silent_minutes"),
             "busy": bool(doc.get("busy", True)), "cpu": _f(doc, "cpu_seconds_recent"),
             "lines": int(_f(doc, "lines")), "phase": phase, "progress": progress}
    events: list[tuple[str, int]] = []
    with session_scope() as s:
        lr = s.scalar(select(LongRun).where(LongRun.run_id == run_id))
        if lr is None:
            lr = LongRun(run_id=run_id, bot=_s(doc, "bot", 100), task=_s(doc, "task", 150),
                         user_id=_s(doc, "user_id", 100), machine=_s(doc, "machine", 100),
                         mode=_s(doc, "mode", 20) or "attended", started_at=_s(doc, "started_at", 40),
                         simulated=bool(doc.get("simulated")), first_seen=now, points=[], alerts={})
            s.add(lr)
        if lr.state in ("FINISHED", "FAILED") and phase in ("long_run", "quiet"):
            return lr.id  # a late report after the end: ignore
        lr.minutes_running, lr.silent_minutes = point["min"], point["silent"]
        lr.busy, lr.last_step = point["busy"], step or lr.last_step
        lr.progress = progress or lr.progress
        lr.processes = procs or lr.processes
        lr.last_seen = now
        lr.points = (list(lr.points or []) + [point])[-MAX_POINTS:]
        if phase == "completed":
            lr.state, lr.ended_at = "FINISHED", now
        elif phase == "failed":
            lr.state, lr.ended_at = "FAILED", now
        else:
            lr.state = "QUIET" if phase == "quiet" or not point["busy"] else "WATCHING"
        inc = s.scalar(select(Incident.id).where(Incident.run_id == run_id))
        if inc:  # the failure upload came first
            lr.incident_id, lr.state = inc, "FAILED"
            lr.ended_at = lr.ended_at or now
        s.flush()
        lim = limits_for(lr.bot, lr.task)
        sent = dict(lr.alerts or {})
        if lr.state in ACTIVE:
            if lr.minutes_running >= lim["hard_limit_min"] and "limit" not in sent:
                sent["limit"] = now.isoformat()
                events.append(("limit", lr.id))
            if lr.state == "QUIET" and "quiet" not in sent:
                sent["quiet"] = now.isoformat()
                events.append(("quiet", lr.id))
        lr.alerts = sent
        lr_id = lr.id
    for kind, i in events:
        alert(kind, i)
    return lr_id


def link_incident(run_id: str, incident_id: int) -> int | None:
    """process_run: the run that was being watched ended in an error – same run ID, the same record."""
    with session_scope() as s:
        lr = s.scalar(select(LongRun).where(LongRun.run_id == run_id))
        if lr is None:
            return None
        lr.incident_id, lr.state = incident_id, "FAILED"
        lr.ended_at = lr.ended_at or utcnow()
        return lr.id


def check(now: datetime | None = None) -> dict:
    """Worker: runs that stopped reporting are LOST (one team e-mail)."""
    now = now or utcnow()
    lim_all = limits()
    lost = []
    with session_scope() as s:
        for lr in s.scalars(select(LongRun).where(LongRun.state.in_(("WATCHING", "QUIET")))):
            lim = limits_for(lr.bot, lr.task, lim_all)
            seen = lr.last_seen if lr.last_seen.tzinfo else lr.last_seen.replace(tzinfo=UTC)
            if now - seen >= timedelta(minutes=lim["lost_after_min"] + lim["report_every_min"]):
                lr.state = "LOST"
                if "lost" not in (lr.alerts or {}):
                    lr.alerts = {**(lr.alerts or {}), "lost": now.isoformat()}
                    lost.append(lr.id)
    for i in lost:
        alert("lost", i)
    return {"lost": len(lost)}


# ── team e-mail ──────────────────────────────────────────────────────────────────────
def _dur(minutes: float) -> str:
    m = int(round(minutes))
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


def alert(kind: str, lr_id: int) -> None:
    from genie_ai.notify.outbox import enqueue
    from genie_ai.notify.templates import Email, console_url

    try:
        with session_scope() as s:
            lr = s.get(LongRun, lr_id)
            if lr is None:
                return
            lim = limits_for(lr.bot, lr.task)
            bt = f"{lr.bot} · {lr.task}" if lr.task else lr.bot
            head = {"limit": ("warn", "Long run", f"LR-{lr.id}: {bt} running for {_dur(lr.minutes_running)}"),
                    "quiet": ("warn", "Possibly stuck", f"LR-{lr.id}: {bt} has gone quiet"),
                    "lost": ("bad", "Lost contact", f"LR-{lr.id}: no news from GenieGuard")}[kind]
            intro = {
                "limit": f"The bot is still busy (CPU in use) but has run past the {_dur(lim['hard_limit_min'])} "
                         "limit set for this task. GenieGuard is not stopping it. Check whether this input is "
                         "unusually large, or whether the user should be contacted.",
                "quiet": f"The bot's log has been silent for {_dur(lr.silent_minutes)} and its processes show no "
                         f"CPU or disk activity. If that lasts {_dur(lim['hang_idle_min'])}, GenieGuard treats it "
                         "as hung, uploads the log and the user gets the usual L1 answer.",
                "lost": f"GenieGuard has not reported for {_dur(lim['lost_after_min'])}. The PC may be off, the user "
                        "logged off, or GenieGuard closed. The run's real result is not known.",
            }[kind]
            facts = {"Long run": f"LR-{lr.id}", "Bot": lr.bot, "Task": lr.task or "–",
                     "Running for": _dur(lr.minutes_running), "Log silent for": _dur(lr.silent_minutes),
                     "Last step": lr.last_step or "–", "Progress": lr.progress or "not logged",
                     "Mode": lr.mode, "Started (user's PC)": lr.started_at or "–"}
            subject = f"[{head[1]}] {head[2]}"
            e = Email("team", head[0], head[1], head[2], preheader=intro[:120], intro=[intro], facts=facts,
                      buttons=[("Open in Genie Pulse console", console_url(f"/incidents/long-runs/{lr.id}"))],
                      ref=f"LR-{lr.id}")
            html = e.html()
        enqueue(f"long_run_{kind}", f"long_run:{lr_id}:{kind}", ["prod_support"], subject, html, ref=f"LR-{lr_id}")
    except Exception as e:  # noqa: BLE001 – e-mail must not break intake
        log.warning("long run alert not queued: %s", type(e).__name__)


# ── views ────────────────────────────────────────────────────────────────────────────
def summary(lr: LongRun) -> dict:
    return {"id": lr.id, "run_id": lr.run_id, "bot": lr.bot, "task": lr.task, "user_id": lr.user_id,
            "machine": lr.machine, "mode": lr.mode, "state": lr.state, "started_at": lr.started_at,
            "minutes_running": lr.minutes_running, "silent_minutes": lr.silent_minutes, "busy": lr.busy,
            "last_step": lr.last_step, "progress": lr.progress, "processes": lr.processes or [],
            "incident_id": lr.incident_id, "simulated": lr.simulated, "alerts": sorted((lr.alerts or {}).keys()),
            "first_seen": lr.first_seen.isoformat(), "last_seen": lr.last_seen.isoformat(),
            "ended_at": lr.ended_at.isoformat() if lr.ended_at else None,
            "duration": _dur(lr.minutes_running)}


def usual_times(days: int = 60) -> list[dict]:
    """Per bot + task: how long finished long runs take (median, longest) – what L2 can tell a user is normal."""
    since = utcnow() - timedelta(days=days)
    by: dict[tuple[str, str], list[float]] = {}
    with session_scope() as s:
        for lr in s.scalars(select(LongRun).where(LongRun.state == "FINISHED", LongRun.first_seen >= since,
                                                  LongRun.simulated.is_(False))):
            by.setdefault((lr.bot, lr.task), []).append(lr.minutes_running)
    out = []
    for (bot, task), xs in sorted(by.items()):
        xs.sort()
        mid = xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2
        out.append({"bot": bot, "task": task, "runs": len(xs), "median": _dur(mid), "longest": _dur(xs[-1])})
    return out
