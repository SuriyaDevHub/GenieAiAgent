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


def catalog() -> list[dict]:
    """The bot tasks Genie Pulse knows (Bots & tasks), enabled ones only. Simulator folders are left out."""
    from genie_ai.intake.log_scan import SIM_BOT

    with session_scope() as s:
        rows = s.scalars(select(BotTask).where(BotTask.enabled.is_(True)).order_by(BotTask.bot, BotTask.task)).all()
        return [{"ref": f"{r.bot}/{r.task}", "bot": r.bot, "task": r.task} for r in rows
                if r.task and not r.bot.upper().endswith("_SIM") and r.bot != f"{SIM_BOT}_SIM"]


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
        self._thread: threading.Thread | None = None

    # -- state for the window
    def snapshot(self) -> dict:
        return {"user": self.user, "name": self.name, "phase": self.phase, "busy": self.busy,
                "lines": self.lines[-200:], "doc": self.doc, "blocked": self.blocked, "countdown": self.countdown,
                "error": self.error, "notes": self.notes[-12:],
                "task": (self.failed or {}).get("ref", ""), "can_rerun": bool(self.failed)}

    def _note(self, text: str) -> None:
        self.notes.append(f"{datetime.now():%H:%M:%S}  {text}")
        del self.notes[:-50]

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
        bot, task = split_ref(ref)
        lines = lines_for(outcome, bot, task, system=system, exc_type=exc_type, message=message)  # validate now
        job = {"ref": ref, "bot": bot, "task": task, "outcome": outcome, "lines": lines,
               "hang_s": max(5, min(int(hang_s or 30), 300)), "unattended": unattended}
        self._spawn(self._play, job, check_systems)

    def run_anyway(self) -> None:
        if not self.pending:
            raise WorkbenchError("nothing is waiting")
        self._spawn(self._play, self.pending, False)

    def rerun(self, works: bool = True) -> None:
        if not self.failed:
            raise WorkbenchError("no failed run to rerun")
        self._spawn(self._rerun, works)

    def ticket(self, comments: str = "", urgency: str = "normal") -> None:
        if not self.failed:
            raise WorkbenchError("no failed run")
        g = guard()
        g.submit_ticket({"run_id": self.failed["run_id"], "user": self.user},
                        " ".join(comments.split())[:500] or "Raised from the GenieGuard workbench",
                        "urgent" if urgency == "urgent" else "normal")
        self.phase = "ticket"
        self._note("Ticket requested")

    def close(self) -> None:
        if self.failed and self.phase in ("answer", "no_answer"):
            guard().outcome(self.failed["run_id"], "not_rerun")
            self._note("Window closed – not rerun")
        self.phase = "closed" if self.failed else "idle"

    def check_fixes(self) -> bool:
        """FR-20: re-read the answer of the open failed run – 'A fix is ready' / 'system is back' show up by themselves."""
        if self.busy or not self.failed or self.phase not in ("answer", "ticket", "closed", "no_answer"):
            return False
        g = guard()
        doc = g.fetch_status(self.failed["run_id"])
        if not doc:
            return False
        dep = doc.get("dependency_incident") or {}
        if (doc.get("rerun") or {}).get("mode") == "on_recovery" and dep:
            name = dep.get("dependency", "The system")
            if not any(d.get("name") == name for d in g.down_systems(self.failed["task"], self.failed["bot"])):
                self.doc = {"state": "SYSTEM_BACK", "title": f"{name} is back",
                            "message": "You can run the task again now.", "user_steps": ["Run the task again."],
                            "rerun": {"allowed": True, "mode": "offer"}}
                self.phase = "fix_ready"
                self._note(f"{name} is back – rerun offered")
                return True
        if doc.get("state") == "FIX_READY":
            self.doc, self.phase = _public(doc), "fix_ready"
            self._note(doc.get("title", "A fix is ready"))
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
                       "outcome": o.key, "lines": job["lines"], "end": o.end, "hang_s": job["hang_s"]}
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

    def _rerun(self, works: bool) -> None:
        g, f = guard(), self.failed
        self._note("Rerun " + ("– works" if works else "– fails again"))
        if works:
            run = self._run_bot(f, _clean_lines(f["bot"], f["task"]), "clean", "attended")
            g.outcome(f["run_id"], "success", run["run_id"], 0)
            self.failed, self.phase = None, "done"
            self._note("Rerun worked – reported to Genie Pulse")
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
