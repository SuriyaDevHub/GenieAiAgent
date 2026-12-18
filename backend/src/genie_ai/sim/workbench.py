"""GenieGuard workbench: play any test user's PC – pick the user, one of their tasks and what should happen.

The Windows app (tools/genieguard_sim/workbench.py) is a thin window over this module. Everything goes the real way:
the run's log and meta.json go to the S3 mailbox, Genie Pulse answers in incidents/status/, the user's choice goes
back as submitted/ or outcome/ files. DEV and UAT only; every run is marked simulated.

Rules: test users are employee numbers 452xxxx only; tasks come from Bots & tasks (what Genie Pulse has seen);
no pasted logs – the log is always written by the simulator from the chosen outcome.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from genie_ai.config import get_settings
from genie_ai.db import BotTask, Incident, Run, session_scope
from genie_ai.sim import scenarios as sc
from genie_ai.sim.guard import SimError

log = logging.getLogger(__name__)

USER_RE = re.compile(r"^452\d{4}$")  # agreed test range: 452xxxx (never a real person's number)
EXC_RE = re.compile(r"^[A-Za-z_][\w.]{0,119}$")


class WorkbenchError(RuntimeError):
    pass


# ── what should happen in the run ─────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Outcome:
    key: str
    label: str
    note: str
    end: str  # clean | error | partial | hang
    needs: str = ""  # "" | system | seconds | error


OUTCOMES = [
    Outcome("clean", "Runs cleanly", "Nothing is uploaded – GenieGuard only reports failures.", "clean"),
    Outcome("file-locked", "Input file left open in Excel", "Answered by a rule; the user closes Excel and reruns.",
            "error"),
    Outcome("partial-data", "Bad input data – partly completed", "Partly completed, with input data warnings.",
            "partial"),
    Outcome("system-down", "A system is down", "Answered as 'not a bot problem'; several users at once open an outage.",
            "error", "system"),
    Outcome("bot-defect", "Bot defect (the same error for everyone)",
            "Runs of several users are grouped into one known issue.", "error"),
    Outcome("hang", "Bot hangs", "GenieGuard stops the bot after the chosen seconds of silence (HANG).", "hang",
            "seconds"),
    Outcome("unknown", "An error no rule knows", "Answered from the knowledge base or by the AI, for L2 to check.",
            "error"),
    Outcome("custom", "My own error", "Type the exception and message; it is written into the log.", "error", "error"),
]
BY_OUTCOME = {o.key: o for o in OUTCOMES}


def _ns(bot: str) -> str:
    return re.sub(r"\W", "", bot) or "Bot"


def _for_bot(lines: list[sc.Line], bot: str) -> list[sc.Line]:
    """The scenario lines use the IM bot's namespaces; another bot gets its own."""
    if bot == sc.BOT:
        return list(lines)
    ns = f"Genie.{_ns(bot)}."
    return [sc.Line(ln.level, ln.text.replace("Genie.IM.", ns), [x.replace("Genie.IM.", ns) for x in ln.stack])
            for ln in lines]


def _start_steps(bot: str, task: str) -> list[sc.Line]:
    if bot == sc.BOT and task == "DMDS Bond Set-up":
        return list(sc.LOGIN)
    return sc._steps("Reading input file Input.xlsx", "Input rows found: 12", f"Opening {task}", "Login successful")


def _clean_lines(bot: str, task: str) -> list[sc.Line]:
    if bot == sc.BOT:
        return sc.clean_lines(task)
    return _start_steps(bot, task) + sc._steps("Processing 12 items", "12 of 12 items processed", sc.COMPLETED)


def _system_texts(dep) -> list[str]:
    base = "System.Net.WebException: The remote server returned an error: (503) Service Unavailable. "
    return [base + f"{dep.name} is unavailable – service is down, not responding.",
            base + f"{dep.id} service is down – {dep.name} not responding.",
            base + f"{dep.id.lower().replace('_', '-')} service unavailable ({dep.name})."]


def lines_for(outcome: str, bot: str, task: str, *, system: dict | None = None, exc_type: str = "",
              message: str = "") -> list[sc.Line]:
    o = BY_OUTCOME.get(outcome)
    if o is None:
        raise WorkbenchError("unknown outcome")
    start = _start_steps(bot, task)
    if outcome == "clean":
        return _clean_lines(bot, task)
    if outcome == "file-locked":
        path = f"C:\\Genie\\Tasks\\{_ns(task)}\\Input.xlsx"
        err = sc.Line("ERROR", f"System.IO.IOException: The process cannot access the file '{path}' because it is "
                               "being used by another process.", sc.FILE_LOCKED.stack)
        return _for_bot(sc._steps("Reading input file Input.xlsx") + [err], bot)
    if outcome == "partial-data":
        return _for_bot(sc.BY_KEY["partial-data"].lines, bot)
    if outcome == "system-down":
        if not system:
            raise WorkbenchError("pick the system that is down")
        return _for_bot(start + [sc.Line("INFO", f"Calling {system['name']}"), sc.Line(
            "ERROR", system["text"], ["at Genie.IM.Client.Call(String endpoint) in Client.cs:line 33"])], bot)
    if outcome == "bot-defect":
        return _for_bot(start + sc._steps("Building the record for item 1") + [sc.NULL_REF], bot)
    if outcome == "hang":
        return start + sc._steps(f"Waiting for the {task} window")
    if outcome == "unknown":
        return _for_bot(start + [sc.BY_KEY["unknown"].lines[-1]], bot)
    # custom
    exc_type, message = exc_type.strip(), " ".join(message.split())
    if not EXC_RE.match(exc_type):
        raise WorkbenchError("exception type: letters, digits and dots, e.g. System.TimeoutException")
    if not message or len(message) > 300:
        raise WorkbenchError("message: 1–300 characters")
    return start + [sc.Line("ERROR", f"{exc_type}: {message}", [f"at Genie.{_ns(bot)}.Runner.Run() in Runner.cs:line 100"])]


# ── test users (kept next to the simulator's state, outside the repository) ────────────────────
def _users_path() -> Path:
    return Path(get_settings().data_dir) / "genieguard_sim" / "users.json"


def load_users() -> list[dict]:
    try:
        data = json.loads(_users_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [u for u in data.get("users", []) if USER_RE.match(str(u.get("user", "")))]


def _save_users(users: list[dict]) -> None:
    p = _users_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"users": users}, indent=1), encoding="utf-8")


def save_user(user: str, name: str, tasks: list[str] | None = None) -> dict:
    user, name = user.strip(), " ".join(name.split())[:60]
    if not USER_RE.match(user):
        raise WorkbenchError("test users are employee numbers 452xxxx (7 digits)")
    old = next((u for u in load_users() if u["user"] == user), None)
    if tasks is None:
        tasks = (old or {}).get("tasks", [])
    known = {t["ref"] for t in catalog()}
    users = [u for u in load_users() if u["user"] != user]
    entry = {"user": user, "name": name or user, "tasks": [t for t in tasks if t in known]}
    users.append(entry)
    _save_users(sorted(users, key=lambda u: u["user"]))
    return entry


def remove_user(user: str) -> None:
    _save_users([u for u in load_users() if u["user"] != user])


def _log_tasks_path() -> Path:
    return Path(get_settings().data_dir) / "genieguard_sim" / "log_tasks.json"


def _skip_folder(name: str) -> bool:
    n = name.strip()
    return (not n or n.upper().endswith("_SIM") or n.startswith((".", "_")) or (len(n) == 4 and n.isdigit())
            or n.lower() in _MONTH_NAMES)


_MONTH_NAMES = {m.lower() for m in ("January", "February", "March", "April", "May", "June", "July", "August",
                                    "September", "October", "November", "December")}


def logs_root(s=None) -> str:
    """The folder that holds one sub-folder per bot: BOT_LOG/ (also when the intake reads only BOT_LOG/IM/)."""
    from genie_ai.intake.log_keys import default_bot

    s = s or get_settings()
    prefix = s.intake_log_prefix
    if default_bot(prefix, s.log_key_pattern):
        parts = [p for p in prefix.split("/") if p]
        return "/".join(parts[:-1]) + "/"
    return prefix


def refresh_from_logs(max_bots: int = 200, max_tasks: int = 500) -> dict:
    """List the bot and task folders in the log bucket (BOT_LOG/<bot>/<task>/) – names only, no file is read."""
    from genie_ai.connectors.storage import get_log_store

    s = get_settings()
    store = get_log_store(s)
    if not hasattr(store, "list_folders"):
        raise WorkbenchError("this storage connector cannot list folders")
    root = logs_root(s)
    try:
        bots = [b for b in store.list_folders(root) if not _skip_folder(b)][:max_bots]
        found = []
        for bot in bots:
            for task in store.list_folders(f"{root}{bot}/"):
                if not _skip_folder(task) and len(found) < max_tasks:
                    found.append({"bot": bot, "task": task})
    except Exception as e:  # noqa: BLE001 – shown in the window
        raise WorkbenchError(f"could not list {root} in the log bucket: {type(e).__name__}") from e
    p = _log_tasks_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"root": root, "at": datetime.now(UTC).isoformat(), "tasks": found}, indent=1),
                 encoding="utf-8")
    return {"root": root, "bots": len({t["bot"] for t in found}), "tasks": len(found)}


def log_catalog_info() -> dict:
    try:
        d = json.loads(_log_tasks_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"root": logs_root(), "at": "", "tasks": 0}
    return {"root": d.get("root", ""), "at": d.get("at", ""), "tasks": len(d.get("tasks", []))}


def catalog() -> list[dict]:
    """Every bot task: the ones Genie Pulse knows (Bots & tasks) plus the folders found in BOT_LOG/ (Refresh from S3).
    Tasks switched off in Bots & tasks and the simulator's own folders are left out."""
    with session_scope() as s:
        rows = s.scalars(select(BotTask)).all()
        off = {(r.bot, r.task) for r in rows if not r.enabled}
        out = {(r.bot, r.task): "Genie Pulse" for r in rows if r.enabled and r.task and not _skip_folder(r.bot)}
    try:
        logs = json.loads(_log_tasks_path().read_text(encoding="utf-8")).get("tasks", [])
    except (OSError, ValueError):
        logs = []
    for t in logs:
        k = (str(t.get("bot", "")), str(t.get("task", "")))
        if k[0] and k[1] and k not in off and not _skip_folder(k[0]):
            out[k] = "Genie Pulse + BOT_LOG" if k in out else "BOT_LOG"
    return [{"ref": f"{b}/{t}", "bot": b, "task": t, "source": src} for (b, t), src in sorted(out.items())]


def database_label() -> str:
    """Which database this app reads (no user name or password) – it must be the one Genie Pulse uses."""
    from sqlalchemy.engine import make_url

    try:
        u = make_url(get_settings().database_url)
    except Exception:  # noqa: BLE001
        return "unknown"
    if u.drivername.startswith("sqlite"):
        return str(Path(u.database or "").resolve())
    return f"{u.get_backend_name()} · {u.host or ''}{':' + str(u.port) if u.port else ''} · {u.database or ''}"


def catalog_counts() -> dict:
    """For the 'no tasks' hint: how many bot tasks there are, and how many are switched off."""
    with session_scope() as s:
        rows = s.scalars(select(BotTask)).all()
        return {"all": len(rows), "disabled": sum(1 for r in rows if not r.enabled)}


def split_ref(ref: str) -> tuple[str, str]:
    bot, _, task = ref.partition("/")
    if not bot or not task:
        raise WorkbenchError("pick a task")
    return bot, task


def systems_for(bot: str, task: str) -> list[dict]:
    """Systems this task uses, each with an error text that Genie Pulse recognises as pointing at it."""
    from genie_ai.triage.knowledge import get_knowledge

    out = []
    for dep in get_knowledge(get_settings()).dependencies.values():
        if not dep.used_by(bot, task):
            continue
        text = next((t for t in _system_texts(dep) if dep.evidence_in(t)), None)
        if text:
            out.append({"id": dep.id, "name": dep.name, "text": text,
                        "needs_more_users": bool(dep.also_requires_correlation)})
    return sorted(out, key=lambda d: d["name"])


# ── one user's PC ─────────────────────────────────────────────────────────────────────────────
_guard = None
_guard_lock = threading.Lock()


def guard():
    global _guard
    with _guard_lock:
        if _guard is None:
            from genie_ai.sim.guard import Guard

            try:
                _guard = Guard(interactive=False, hang_s=30, speed=0.2, wait_s=180)
            except SimError as e:
                raise WorkbenchError(str(e)) from e
        return _guard


def _public(doc: dict | None) -> dict | None:
    if not doc:
        return None
    keep = ("state", "title", "message", "user_steps", "rerun", "ticket", "answered_by", "source", "next",
            "dependency_incident", "shadow", "partial", "known_issue", "user_view", "category")
    return {k: doc.get(k) for k in keep if k in doc}


_timeline: list[dict] = []
_timeline_lock = threading.Lock()


def timeline(limit: int = 200) -> list[dict]:
    """What happened on every PC, newest last – for the main window."""
    with _timeline_lock:
        return list(_timeline[-limit:])


def ticket_blockers(run_id: str) -> str:
    """'' when Genie Pulse will create the ticket by itself within ~15 s, otherwise the reason it will not."""
    from genie_ai import pilot
    from genie_ai.db import KnownIssue, TicketRequest

    s = get_settings()
    if not s.jira_enabled:
        return "Jira is off on this server (GENIE_JIRA_ENABLED) – the request waits in L2 Review → Ticket requests."
    if s.jira_create_mode != "auto":
        return "Tickets are created by L2 on this server (Jira create mode: manual) – see L2 Review → Ticket requests."
    if pilot.is_shadow():
        return "Shadow mode is on – no ticket is created. Switch Admin → Pilot control to Live."
    if not pilot.get("jira_auto_create"):
        return "'Create Jira tickets automatically' is off in Admin → Pilot control."
    with session_scope() as db:
        inc = db.scalar(select(Incident).where(Incident.run_id == run_id))
        if inc is None:
            return ""
        ids = [inc.id]
        if inc.known_issue_id:  # the ticket may have been asked for by another user of the same known problem
            ki = db.get(KnownIssue, inc.known_issue_id)
            if ki is not None and ki.jira_key:
                return ""
            ids = list(db.scalars(select(Incident.id).where(Incident.known_issue_id == inc.known_issue_id)))
        tr = db.scalar(select(TicketRequest).where(TicketRequest.incident_id.in_(ids))
                       .order_by(TicketRequest.id.desc()).limit(1))
        if tr is not None and tr.status == "failed":
            return f"Jira refused the ticket: {tr.jira_error[:200]} – L2 can retry in L2 Review → Ticket requests."
        if tr is not None and tr.jira_error:
            return f"Jira did not answer yet ({tr.jira_error[:120]}) – Genie Pulse tries again."
    return ""


def decided(doc: dict | None) -> str:
    """One line: what Genie Pulse decided for this run."""
    if not doc:
        return ""
    src = {"rule": "a known-error rule", "known_issue": "a known issue", "kb": "the knowledge base",
           "verified": "an L2-approved answer", "history": "a past fix", "dependency": "a system outage",
           "llm": "the AI", "ai": "the AI", "ai_kb": "the AI with the knowledge base"}.get(
        str(doc.get("answered_by") or doc.get("source") or ""), "")
    parts = []
    if src:
        parts.append(f"Answered by {src}")
    ki = doc.get("known_issue") or {}
    if ki.get("id"):
        parts.append(f"known issue KI-{ki['id']}")
    t = doc.get("ticket") or {}
    if t.get("key"):
        parts.append({"already_raised": f"ticket {t['key']} already open", "raised": f"ticket {t['key']} raised",
                      "linked": f"added to ticket {t['key']}"}.get(t.get("state", ""), f"ticket {t['key']}"))
    elif t.get("recommended"):
        parts.append("ticket recommended")
    dep = doc.get("dependency_incident") or {}
    if dep.get("dependency"):
        parts.append(f"{dep['dependency']} is down")
    if doc.get("state") == "FIX_READY":
        parts.append("fix ready – rerun")
    return " · ".join(parts)


def mailbox(user: str, limit: int = 30) -> list[dict]:
    """The e-mails Genie Pulse made for this user (sent, or preview only in DEV / shadow mode)."""
    from genie_ai.db import Notification

    with session_scope() as s:
        rows = s.scalars(select(Notification).order_by(Notification.id.desc()).limit(500)).all()
        out = []
        for n in rows:
            if f"user:{user}" not in (n.targets or []):
                continue
            out.append({"id": n.id, "at": n.created_at.isoformat() if n.created_at else "", "subject": n.subject,
                        "status": n.status, "kind": n.kind, "ref": n.ref, "body": _text(n.body_html)})
            if len(out) >= limit:
                break
        return out


def _text(html: str) -> str:
    """The e-mail as plain text for the preview pane."""
    t = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", "", html or "")
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d|table)>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = (t.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
         .replace("&#39;", "'").replace("&quot;", '"').replace("&middot;", "·"))
    return "\n".join(ln.strip() for ln in t.splitlines() if ln.strip())[:4000]


def _state_path(user: str) -> Path:
    return Path(get_settings().data_dir) / "genieguard_sim" / f"pc_{user}.json"


class Pc:
    """The GenieGuard on one test user's PC. Actions run in a background thread; the window reads snapshot()."""

    def __init__(self, user: str, name: str = ""):
        if not USER_RE.match(user):
            raise WorkbenchError("test users are employee numbers 452xxxx")
        self.user, self.name = user, name or user
        self.phase = "idle"  # idle running hang waiting answer no_answer blocked unattended shadow done ticket closed fix_ready error
        self.lines: list[str] = []
        self.doc: dict | None = None
        self.failed: dict | None = None  # the open failed run: {run_id, bot, task, outcome, opts}
        self.pending: dict | None = None  # the run held back by the pre-flight check
        self.blocked: list[dict] = []
        self.countdown: int | None = None
        self.error = ""
        self.notes: list[str] = []
        self.busy = False
        self.checked_at = 0.0
        self.guard_on = True  # GenieGuard (and the bot) running on this PC
        self._thread: threading.Thread | None = None
        self._restore()

    # -- kept on disk so a closed GenieGuard (or a restarted app) still knows the user's open failed run
    def _save(self) -> None:
        f = {k: v for k, v in (self.failed or {}).items() if k != "lines"} if self.failed else None
        try:
            p = _state_path(self.user)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"guard_on": self.guard_on, "failed": f, "doc": self.doc}, indent=1),
                         encoding="utf-8")
        except OSError:
            log.warning("could not save the workbench state of %s", self.user)

    def _restore(self) -> None:
        try:
            d = json.loads(_state_path(self.user).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        f = d.get("failed")
        if f and f.get("run_id"):
            try:
                o = f.get("opts") or {}
                f["lines"] = lines_for(f["outcome"], f["bot"], f["task"], system=o.get("system"),
                                       exc_type=o.get("exc_type", ""), message=o.get("message", ""))
            except Exception:  # noqa: BLE001 – the task may be gone; keep the run without its log
                f["lines"] = []
            self.failed, self.doc = f, d.get("doc")
        self.guard_on = bool(d.get("guard_on", True))
        self.phase = ("off" if not self.guard_on else "answer" if self.failed else "idle")
        if self.failed:
            self._note(f"Open failed run kept from before: {self.failed['task']}")

    # -- state for the window
    def why_no_ticket(self) -> str:
        """Why a requested ticket has no number yet – shown under 'Ticket requested' (FR-21)."""
        t = (self.doc or {}).get("ticket") or {}
        if not self.failed or t.get("key") or (self.phase != "ticket" and t.get("state") != "requested"):
            return ""
        return ticket_blockers(self.failed["run_id"])

    def snapshot(self) -> dict:
        return {"user": self.user, "name": self.name, "phase": self.phase, "busy": self.busy,
                "lines": self.lines[-200:], "doc": self.doc, "blocked": self.blocked, "countdown": self.countdown,
                "error": self.error, "notes": self.notes[-12:], "guard_on": self.guard_on,
                "task": (self.failed or {}).get("ref", ""), "can_rerun": bool(self.failed),
                "decided": decided(self.doc), "ticket": (self.doc or {}).get("ticket") or {},
                "why_no_ticket": self.why_no_ticket()}

    def _note(self, text: str) -> None:
        now = datetime.now()
        self.notes.append(f"{now:%H:%M:%S}  {text}")
        del self.notes[:-50]
        with _timeline_lock:
            _timeline.append({"at": f"{now:%H:%M:%S}", "user": self.user, "name": self.name, "text": text})
            del _timeline[:-500]

    def _spawn(self, fn, *args) -> None:
        if self.busy:
            raise WorkbenchError("this PC is still busy")
        self.busy, self.error = True, ""

        def body():
            try:
                fn(*args)
            except Exception as e:  # noqa: BLE001 – shown in the window
                log.exception("workbench step failed")
                self.phase, self.error = "error", f"{type(e).__name__}: {str(e)[:300]}"
                self._note(f"Error: {type(e).__name__}")
            finally:
                self.busy, self.countdown = False, None

        self._thread = threading.Thread(target=body, name=f"pc-{self.user}", daemon=True)
        self._thread.start()

    def join(self, timeout: float = 60) -> None:
        if self._thread:
            self._thread.join(timeout)

    # -- actions
    def run(self, ref: str, outcome: str, *, system: dict | None = None, hang_s: int = 30, exc_type: str = "",
            message: str = "", unattended: bool = False, check_systems: bool = True) -> None:
        if not self.guard_on:
            raise WorkbenchError("GenieGuard is closed on this PC – start it first")
        bot, task = split_ref(ref)
        lines = lines_for(outcome, bot, task, system=system, exc_type=exc_type, message=message)  # validate now
        job = {"ref": ref, "bot": bot, "task": task, "outcome": outcome, "lines": lines,
               "hang_s": max(5, min(int(hang_s or 30), 300)), "unattended": unattended,
               "opts": {"system": system, "exc_type": exc_type, "message": message}}
        self._spawn(self._play, job, check_systems)

    def run_anyway(self) -> None:
        if not self.pending:
            raise WorkbenchError("nothing is waiting")
        if "rerun" in self.pending:
            self._spawn(self._rerun, self.pending["rerun"], False)
        else:
            self._spawn(self._play, self.pending, False)

    def rerun(self, works: bool = True, check_systems: bool = True) -> None:
        if not self.guard_on:
            raise WorkbenchError("GenieGuard is closed on this PC – start it first")
        if not self.failed:
            raise WorkbenchError("no failed run to rerun")
        self._spawn(self._rerun, works, check_systems)

    def stop_guard(self) -> None:
        """The user closes the bot and GenieGuard (e.g. after raising a ticket). The open failed run is kept."""
        if self.busy:
            raise WorkbenchError("wait until the run has finished")
        self.guard_on, self.phase, self.blocked, self.pending = False, "off", [], None
        self._note("Bot and GenieGuard closed by the user")
        self._save()

    def start_guard(self) -> None:
        """The user starts GenieGuard again: start-up check of the open failed run (FR-20) – fix ready, system back,
        or still being worked on – then the task can be run (with the pre-flight check)."""
        self.guard_on = True
        self._note("GenieGuard started – checking the open failed run")
        if not self.failed:
            self.phase = "idle"
            self._note("No open failed run – ready")
        elif not self.check_fixes(force=True):
            self.phase = "answer"
            t = (self.doc or {}).get("ticket") or {}
            self._note(f"Still being worked on – {t['key']}" if t.get("key") else "No fix yet – the earlier answer stands")
        self._save()

    def ticket(self, comments: str = "", urgency: str = "normal") -> None:
        if not self.failed:
            raise WorkbenchError("no failed run")
        g = guard()
        g.submit_ticket({"run_id": self.failed["run_id"], "user": self.user},
                        " ".join(comments.split())[:500] or "Raised from the GenieGuard workbench",
                        "urgent" if urgency == "urgent" else "normal")
        added = ((self.doc or {}).get("ticket") or {}).get("action") == "add_me"
        self.phase = "ticket"
        self._note("Asked to be added to " + self.doc["ticket"]["key"] if added else "Ticket requested")
        self._save()

    def close(self) -> None:
        if self.failed and self.phase in ("answer", "no_answer"):
            guard().outcome(self.failed["run_id"], "not_rerun")
            self._note("Window closed – not rerun")
        self.phase = "closed" if self.failed else "idle"
        self._save()

    def check_fixes(self, force: bool = False) -> bool:
        """FR-20/21: re-read the answer of the open failed run – 'A fix is ready', 'system is back' and ticket changes
        ('Ticket raised – KEY', 'Ticket already raised – KEY') show up by themselves. Not while GenieGuard is closed."""
        if self.busy or not self.failed or (not force and (not self.guard_on or self.phase not in (
                "answer", "ticket", "closed", "no_answer"))):
            return False
        g = guard()
        doc = g.fetch_status(self.failed["run_id"])
        if not doc:
            return False
        old_t = (self.doc or {}).get("ticket") or {}
        new_t = doc.get("ticket") or {}
        if doc.get("state") != "FIX_READY" and (new_t.get("key"), new_t.get("state")) != (old_t.get("key"), old_t.get("state")):
            self.doc = _public(doc)
            if new_t.get("key"):
                self._note(new_t.get("message") or f"Ticket {new_t['key']}")
            self._save()
            if not force:
                return True
        dep = doc.get("dependency_incident") or {}
        if (doc.get("rerun") or {}).get("mode") == "on_recovery" and dep:
            name = dep.get("dependency", "The system")
            if not any(d.get("name") == name for d in g.down_systems(self.failed["task"], self.failed["bot"])):
                self.doc = {"state": "SYSTEM_BACK", "title": f"{name} is back",
                            "message": "You can run the task again now.", "user_steps": ["Run the task again."],
                            "rerun": {"allowed": True, "mode": "offer"}}
                self.phase = "fix_ready"
                self._note(f"{name} is back – rerun offered")
                self._save()
                return True
        if doc.get("state") == "FIX_READY":
            self.doc, self.phase = _public(doc), "fix_ready"
            self._note(doc.get("title", "A fix is ready"))
            self._save()
            return True
        return False

    def runs(self, limit: int = 25) -> list[dict]:
        """This user's runs that reached Genie Pulse, newest first."""
        with session_scope() as s:
            rows = s.execute(select(Incident, Run).join(Run, Run.run_id == Incident.run_id)
                             .where(Run.user_id == self.user).order_by(Incident.id.desc()).limit(limit)).all()
            return [{"incident": i.id, "at": i.created_at.isoformat() if i.created_at else "", "bot": r.bot,
                     "task": r.task or "", "state": i.state, "title": (i.decision or {}).get("title", "") or i.category or "", "known_issue": i.known_issue_id,
                     "simulated": bool((i.evidence or {}).get("simulated"))} for i, r in rows]

    # -- the work (background thread)
    def _run_bot(self, job: dict, lines: list[sc.Line], end: str, mode: str):
        g = guard()
        self.phase, self.lines, self.countdown, self.doc = "running", [], None, None

        def on_line(ln: str) -> None:
            self.lines.append(ln)

        def on_hang(left: int) -> None:
            self.phase, self.countdown = "hang", left

        return g.run_bot(lines, job["task"], self.user, mode, end, on_line=on_line, on_hang=on_hang,
                         bot=job["bot"], hang_s=job.get("hang_s"))

    def _play(self, job: dict, check_systems: bool) -> None:
        g, o = guard(), BY_OUTCOME[job["outcome"]]
        self.pending, self.blocked = None, []
        if check_systems:
            down = g.down_systems(job["task"], job["bot"])
            if down:
                self.pending, self.blocked, self.phase = job, [
                    {"name": d.get("name", ""), "message": d.get("message", ""), "eta": d.get("eta")} for d in down], "blocked"
                self._note(f"Pre-flight: {down[0].get('name', 'a system')} is down – task not started")
                return
        mode = "unattended" if job["unattended"] else "attended"
        self._note(f"Started {job['bot']} · {job['task']} – {o.label}")
        run = self._run_bot(job, job["lines"], o.end, mode)
        if o.end == "clean":
            self.phase = "done"
            self._note("Run finished without errors – nothing uploaded")
            return
        g.upload(run, None, f"workbench:{o.key}")
        self.failed = {"run_id": run["run_id"], "bot": job["bot"], "task": job["task"], "ref": job["ref"],
                       "outcome": o.key, "lines": job["lines"], "end": o.end, "hang_s": job["hang_s"],
                       "opts": job.get("opts") or {}}
        self._note(("Bot stopped (no log activity) – " if run["failure_type"] == "HANG" else "")
                   + "failure uploaded to Genie Pulse")
        self._answer(run, mode)

    def _answer(self, run: dict, mode: str) -> None:
        g = guard()
        self.phase, t0 = "waiting", time.time()
        doc = None
        while time.time() - t0 < g.wait_s:
            doc = g.fetch_status(run["run_id"])
            if doc is not None:
                break
            time.sleep(2)
        if doc is None:
            self.phase = "no_answer"
            self._note("No answer from Genie Pulse yet – is it reading the mailbox?")
            return
        self.doc = _public(doc)
        secs = round(time.time() - t0, 1)
        self._save()
        if mode == "unattended":
            self.phase = "unattended"
            t = doc.get("ticket") or {}
            self._note("Overnight run: no window" + (" – ticket requested automatically" if t.get("auto_submit") else ""))
        elif doc.get("shadow"):
            self.phase = "shadow"
            self._note("Shadow mode: the user sees nothing (Admin → Pilot control → Live)")
        else:
            self.phase = "answer"
            self._note(f"Answer in {secs} s: {doc.get('title', '')}")

    def _rerun(self, works: bool, check_systems: bool = True) -> None:
        g, f = guard(), self.failed
        self.pending, self.blocked = None, []
        if check_systems:  # FR-14: the pre-flight check runs before a rerun too
            down = g.down_systems(f["task"], f["bot"])
            if down:
                self.pending, self.blocked, self.phase = {"rerun": works}, [
                    {"name": d.get("name", ""), "message": d.get("message", ""), "eta": d.get("eta")} for d in down], "blocked"
                self._note(f"Pre-flight: {down[0].get('name', 'a system')} is down – rerun not started")
                return
        self._note("Rerun " + ("– works" if works else "– fails again"))
        if works:
            run = self._run_bot(f, _clean_lines(f["bot"], f["task"]), "clean", "attended")
            g.outcome(f["run_id"], "success", run["run_id"], 0)
            self.failed, self.phase, self.doc = None, "done", None
            self._note("Rerun worked – reported to Genie Pulse")
            self._save()
            return
        run = self._run_bot(f, f["lines"], f["end"], "attended")
        g.upload(run, f["run_id"], f"workbench:{f['outcome']}")
        g.outcome(f["run_id"], "failed", run["run_id"], run["exit_code"])
        self.failed = {**f, "run_id": run["run_id"]}
        self._note("Rerun failed again – uploaded with a link to the first run")
        self._answer(run, "attended")


class Workbench:
    """The PCs that are open, one per test user."""

    def __init__(self):
        self.pcs: dict[str, Pc] = {}

    def pc(self, user: str) -> Pc:
        if user not in self.pcs:
            u = next((x for x in load_users() if x["user"] == user), None)
            if u is None:
                raise WorkbenchError("add the user first")
            self.pcs[user] = Pc(user, u["name"])
        return self.pcs[user]

    def info(self) -> dict:
        s = get_settings()
        g = guard()
        return {"env": s.env.upper(), "polls_here": bool(g.poll_here), "started": datetime.now(UTC).isoformat()}

    def cleanup(self) -> dict:
        if any(p.busy for p in self.pcs.values()):
            raise WorkbenchError("wait until every PC is idle")
        return guard().cleanup()
