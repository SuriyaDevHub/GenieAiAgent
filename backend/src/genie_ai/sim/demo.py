"""Live demo (DEV / UAT only): three users' PCs played in real time against the real Genie Pulse.

Every step uses the real path: the GenieGuard simulator writes the log and meta.json to the service bucket,
Genie Pulse's poller picks them up, the answer comes back as incidents/status/<run>.json, the user's choice goes
back as submitted/ or outcome/ files, Jira is the real Jira (L2 moves tickets there) and team emails really go out.
Nothing here changes how Genie Pulse decides; the page only plays the users and watches what happens.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import UTC, datetime

from sqlalchemy import select

from genie_ai.config import get_settings
from genie_ai.db import (
    DEMO_RESET_REASON,
    ControlSetting,
    DependencyIncident,
    Incident,
    JiraTicket,
    KnownIssue,
    Notification,
    Run,
    TicketRequest,
    audit,
    session_scope,
    utcnow,
)
from genie_ai.sim import scenarios as sc

log = logging.getLogger(__name__)

PERSONAS = [
    {"id": "asha", "name": "Asha", "user": "90000101", "task": "DMDS Bond Set-up", "team": "Bond operations"},
    {"id": "ben", "name": "Ben", "user": "90000102", "task": "DMDS Bond Set-up", "team": "Bond operations"},
    {"id": "chen", "name": "Chen", "user": "90000103", "task": "Warrants Recon", "team": "Warrants"},
]
BY_PERSONA = {p["id"]: p for p in PERSONAS}
USERS = {p["user"]: p for p in PERSONAS}

ACTS = [
    {"id": "1", "title": "I can fix it myself",
     "story": "Asha left her input file open in Excel. Genie Pulse answers in seconds; she closes Excel and reruns.",
     "runs": [("asha", "file-locked")],
     "say": ["No IT ticket: the user gets a plain answer on her own PC within seconds.",
             "The rerun result comes back automatically, so the incident closes itself."]},
    {"id": "2", "title": "It's not the bot",
     "story": "The Pricing API goes down. Asha, Ben and Chen fail within a minute of each other.",
     "runs": [("asha", "outage"), ("ben", "outage"), ("chen", "outage")],
     "say": ["Three failures, one cause: Genie Pulse opens one outage instead of three bot tickets.",
             "Users are told it is not a bot problem, and the next run waits until the system is back."]},
    {"id": "3", "title": "One problem, one ticket",
     "story": "A bot defect hits all three users in two tasks. One known issue, one Jira ticket, one fix, "
              "tested by the users who had the problem.",
     "runs": [("asha", "bot-defect"), ("ben", "bot-defect"), ("chen", "bot-defect")],
     "say": ["Genie Pulse groups the three failures into one known issue – L2 confirms it and raises one ticket.",
             "When L2 moves the ticket to In Testing, each affected user's GenieGuard says 'A fix is ready'.",
             "When every rerun works, the team is asked to move the ticket to Done – Genie Pulse never does it."]},
    {"id": "4", "title": "Safety nets",
     "story": "A run hangs, an overnight run fails with nobody watching, and the fixed defect comes back.",
     "runs": [("ben", "hang"), ("asha", "unattended"), ("chen", "regression")],
     "say": ["A frozen bot is stopped after 30 seconds of silence and still reported.",
             "Unattended runs show no window: a ticket is requested automatically.",
             "A defect that returns after Done is flagged as a regression and the team is alerted."]},
    {"id": "x", "title": "Extras",
     "story": "Bad input data that still lets the run finish, and an error no rule knows (AI answer).",
     "runs": [("asha", "partial-data"), ("ben", "unknown")],
     "say": ["Data warnings point the user at the input, not the bot.",
             "For a new error the AI suggests an answer, labelled 'not verified' until L2 checks it."]},
]
BY_ACT = {a["id"]: a for a in ACTS}

SESSION_KEY = "demo_session"
_states: dict[str, dict] = {}
_threads: dict[str, threading.Thread] = {}
_lock = threading.Lock()
_guard = None


class DemoError(RuntimeError):
    pass


# ── setup ─────────────────────────────────────────────────────────────────────────────────────
def allowed() -> bool:
    return get_settings().env in ("dev", "uat")


def guard():
    """One simulator Guard, refreshed when the settings change (it reads S3 through the service's connector)."""
    global _guard
    if not allowed():
        raise DemoError("the live demo only runs in DEV or UAT")
    if _guard is None:
        from genie_ai.sim.guard import Guard

        _guard = Guard(interactive=False, poll_here=False, hang_s=30, speed=0.35, wait_s=180)
    return _guard


def session_started() -> datetime:
    with session_scope() as s:
        row = s.get(ControlSetting, SESSION_KEY)
        v = (row.value or {}).get("started") if row else None
    if v:
        return datetime.fromisoformat(v)
    return datetime(2000, 1, 1, tzinfo=UTC)


def _state(pid: str) -> dict:
    if pid not in _states:
        _states[pid] = {"phase": "idle", "lines": [], "history": [], "doc": None, "run_id": None,
                        "failed_run_id": None, "scenario": None, "countdown": None, "busy": False,
                        "fix_seen": False, "blocked": None, "answer_s": None, "checked_at": 0.0}
    return _states[pid]


def _note(st: dict, text: str) -> None:
    st["history"].append({"at": datetime.now(UTC).isoformat(), "text": text})
    del st["history"][:-30]


def _poller_running() -> bool:
    from genie_ai.intake.poller import poller

    return bool(poller.status.get("running"))


def _hand_over() -> None:
    """When Genie Pulse's background poller is off, hand the new files over at once – the same poll code."""
    if _poller_running():
        return
    from genie_ai.intake.poller import poller

    try:
        poller.poll_once()
    except Exception as e:  # noqa: BLE001 – shown on the page as 'waiting'
        log.warning("demo poll failed: %s", type(e).__name__)


def _read_status(run_id: str) -> dict | None:
    g = guard()
    key = f"incidents/status/{run_id}.json"
    try:
        if not g.store.exists(key):
            return None
        return json.loads(g.store.get(key))
    except Exception:  # noqa: BLE001 – not there yet / unreadable
        return None


def _public_doc(doc: dict | None) -> dict | None:
    if not doc:
        return None
    keep = ("state", "title", "message", "user_steps", "owner", "ai_generated", "answered_by", "rerun", "ticket",
            "dependency_incident", "shadow", "partial", "known_issue", "user_view", "category")
    return {k: doc.get(k) for k in keep if k in doc}


# ── playing a user ────────────────────────────────────────────────────────────────────────────
def _start(pid: str, target, *args) -> None:
    st = _state(pid)
    with _lock:
        if st["busy"]:
            raise DemoError(f"{BY_PERSONA[pid]['name']}'s PC is still busy")
        st["busy"] = True

    def body():
        try:
            target(pid, *args)
        except Exception as e:  # noqa: BLE001 – show it on the user's window instead of losing it
            log.exception("demo step failed")
            st["phase"], st["error"] = "error", f"{type(e).__name__}: {str(e)[:300]}"
            _note(st, f"Error: {type(e).__name__}")
        finally:
            st["busy"], st["countdown"] = False, None

    t = threading.Thread(target=body, name=f"demo-{pid}", daemon=True)
    _threads[pid] = t
    t.start()


def _run_bot(pid: str, scenario: sc.Scenario, *, clean: bool = False, mode: str | None = None) -> dict:
    p, st, g = BY_PERSONA[pid], _state(pid), guard()
    st.update(phase="running", lines=[], countdown=None, error=None)
    lines = sc.clean_lines(p["task"]) if clean else scenario.lines
    end = "clean" if clean else scenario.end

    def on_line(ln: str) -> None:
        st["lines"].append(ln)
        del st["lines"][:-60]

    def on_hang(left: int) -> None:
        st["phase"], st["countdown"] = "hang", left

    _note(st, f"Started {sc.BOT} · {p['task']}" + (" (overnight, unattended)" if (mode or scenario.mode) == "unattended" else ""))
    run = g.run_bot(lines, p["task"], p["user"], mode or scenario.mode, end, on_line=on_line, on_hang=on_hang)
    if run["failure_type"] == "HANG":
        _note(st, f"No log line for {g.hang_s} s – GenieGuard stopped the bot")
    return run


def _wait_answer(pid: str, run_id: str) -> dict | None:
    st = _state(pid)
    st["phase"], t0 = "waiting", time.time()
    while time.time() - t0 < guard().wait_s:
        _hand_over()
        doc = _read_status(run_id)
        if doc is not None:
            st["answer_s"] = round(time.time() - t0, 1)
            return doc
        time.sleep(2)
    st["phase"] = "no_answer"
    _note(st, "No answer from Genie Pulse yet – GenieGuard offers 'Email support'")
    return None


def _show_answer(pid: str, run: dict, doc: dict | None) -> None:
    st = _state(pid)
    if doc is None:
        return
    st["doc"] = _public_doc(doc)
    if run["mode"] == "unattended":
        st["phase"] = "unattended"
        t = doc.get("ticket") or {}
        _note(st, "Overnight run: no window" + (" – ticket requested automatically" if t.get("auto_submit") else ""))
        return
    if doc.get("shadow"):
        st["phase"] = "shadow"
        _note(st, "Shadow mode: the user sees nothing")
        return
    st["phase"] = "answer"
    _note(st, f"Answer in {st['answer_s']} s: {doc.get('title', '')}")


def _play(pid: str, key: str, check_systems: bool) -> None:
    g, st, p = guard(), _state(pid), BY_PERSONA[pid]
    s = sc.BY_KEY[key]
    st.update(scenario=key, doc=None, run_id=None, blocked=None, fix_seen=False)
    if check_systems:
        down = _down_systems(p["task"])
        if down:
            st.update(phase="blocked", blocked=down)
            _note(st, f"GenieGuard checked first: {down[0]['name']} is down – the task was not started")
            return
    run = _run_bot(pid, s)
    st["run_id"] = run["run_id"]
    if not s.guard_uploads:
        st["phase"] = "done"
        _note(st, "Run finished without errors – GenieGuard uploads nothing")
        return
    g.upload(run, None, s.key)
    st["failed_run_id"] = run["run_id"]
    _note(st, "Failure uploaded to Genie Pulse (log + run details)")
    _show_answer(pid, run, _wait_answer(pid, run["run_id"]))


def _down_systems(task: str) -> list[dict]:
    try:
        doc = json.loads(guard().store.get("status/dependencies.json"))
    except Exception:  # noqa: BLE001 – no file: nothing is down
        return []
    return [{"name": d.get("name", ""), "message": d.get("message", ""), "eta": d.get("eta")}
            for d in doc.get("dependencies", []) if d.get("status") in ("OPEN", "SUSPECTED")
            and (not d.get("used_by_bots") or sc.BOT in d["used_by_bots"] or f"{sc.BOT}/{task}" in d["used_by_bots"])]


def _rerun(pid: str, works: bool) -> None:
    g, st = guard(), _state(pid)
    failed = st.get("failed_run_id")
    s = sc.BY_KEY.get(st.get("scenario") or "") or sc.SCENARIOS[1]
    _note(st, "Rerun started")
    run = _run_bot(pid, s, clean=works, mode="attended")
    if works:
        g.outcome(failed, "success", run["run_id"], 0)
        _hand_over()
        _tick_testing()
        st.update(phase="done", run_id=run["run_id"], failed_run_id=None)
        _note(st, "Rerun worked – GenieGuard reported it to Genie Pulse")
        return
    g.upload(run, failed, s.key)
    g.outcome(failed, "failed", run["run_id"], run["exit_code"])
    st.update(run_id=run["run_id"], failed_run_id=run["run_id"])
    _note(st, "Rerun failed again – uploaded with a link to the first run")
    _show_answer(pid, run, _wait_answer(pid, run["run_id"]))


def _tick_testing() -> None:
    """Reruns during In Testing are counted by the integration worker's tick; run it now so the page is live."""
    try:
        from genie_ai import ki_testing

        ki_testing.tick()
    except Exception as e:  # noqa: BLE001
        log.debug("testing tick skipped: %s", type(e).__name__)


def _starting() -> bool:
    t = _threads.get("_act")
    return bool(t and t.is_alive())


def start_act(act_id: str, actor: str) -> dict:
    act = BY_ACT.get(act_id)
    if act is None:
        raise DemoError("no such act")
    if _starting():
        raise DemoError("the previous act is still starting its users")
    busy = [BY_PERSONA[pid]["name"] for pid, _ in act["runs"] if _state(pid)["busy"]]
    if busy:
        raise DemoError(f"still busy: {', '.join(busy)}")
    guard()
    with session_scope() as s:
        audit(s, actor, "demo.act_started", "demo", act_id)

    def stagger():
        for n, (pid, key) in enumerate(act["runs"]):
            if n:
                time.sleep(1.5)  # a few seconds apart, like real users
            try:
                _start(pid, _play, key, key not in ("outage",))
            except DemoError as e:
                log.warning("demo: %s", e)

    t = threading.Thread(target=stagger, name="demo-act", daemon=True)
    _threads["_act"] = t
    t.start()
    return {"started": act_id}


def act_on(pid: str, action: str, comments: str = "", urgency: str = "normal") -> dict:
    if pid not in BY_PERSONA:
        raise DemoError("no such user")
    st, g = _state(pid), guard()
    if action == "start":  # the user starts the task again (act 2: GenieGuard checks the systems first)
        _start(pid, _play, "clean", True)
    elif action == "run_anyway":
        _start(pid, _play, "clean", False)
    elif action in ("rerun", "rerun_fail"):
        if not st.get("failed_run_id"):
            raise DemoError("nothing to rerun")
        works = action == "rerun" and st.get("scenario") != "rerun-fails"
        _start(pid, _rerun, works)
    elif action == "ticket":
        if not st.get("failed_run_id"):
            raise DemoError("no failed run")
        g.submit_ticket({"run_id": st["failed_run_id"], "user": BY_PERSONA[pid]["user"]},
                        comments[:500] or "Raised from the live demo", "urgent" if urgency == "urgent" else "normal")
        _hand_over()
        st["phase"] = "ticket"
        _note(st, "Ticket requested from the GenieGuard window")
    elif action == "close":
        if st.get("failed_run_id") and st["phase"] in ("answer", "no_answer"):
            g.outcome(st["failed_run_id"], "not_rerun")
            _hand_over()
        st["phase"] = "closed"
        _note(st, "Window closed")
    elif action == "dismiss":
        st.update(phase="idle", lines=[], doc=None, blocked=None)
    else:
        raise DemoError("unknown action")
    return view(pid)


def _watch_fix(pid: str) -> None:
    """GenieGuard re-reads the answer of an open failed run (FR-20): 'A fix is ready' shows up on its own."""
    st = _state(pid)
    if st["busy"] or not st.get("failed_run_id") or st["phase"] not in ("answer", "ticket", "closed", "no_answer"):
        return
    if time.time() - st["checked_at"] < 3:
        return
    st["checked_at"] = time.time()
    doc = _read_status(st["failed_run_id"])
    dep = (doc or {}).get("dependency_incident") or {}
    if doc and (doc.get("rerun") or {}).get("mode") == "on_recovery" and dep and st["phase"] != "fix_ready":
        name = dep.get("dependency", "The system")
        if not any(d["name"] == name for d in _down_systems(BY_PERSONA[pid]["task"])):  # status/dependencies.json
            st.update(phase="fix_ready", fix_seen=False, doc={
                "state": "SYSTEM_BACK", "title": f"{name} is back", "message": "You can run the task again now.",
                "user_steps": ["Run the task again."], "rerun": {"allowed": True, "mode": "offer"}})
            _note(st, f"GenieGuard: {name} is back – rerun offered")
            return
    if doc and doc.get("state") == "FIX_READY":
        st.update(phase="fix_ready", doc=_public_doc(doc), fix_seen=True)
        _note(st, f"GenieGuard: {doc.get('title', 'A fix is ready')}")


def view(pid: str) -> dict:
    p, st = BY_PERSONA[pid], _state(pid)
    try:
        _watch_fix(pid)
    except Exception:  # noqa: BLE001 – the window keeps what it had
        pass
    return {**p, "phase": st["phase"], "busy": st["busy"], "lines": st["lines"][-14:], "doc": st["doc"],
            "countdown": st["countdown"], "blocked": st["blocked"], "history": st["history"][-8:],
            "scenario": st["scenario"], "answer_s": st["answer_s"], "error": st.get("error"),
            "run_id": (st["run_id"] or "")[:8], "can_rerun": bool(st.get("failed_run_id"))}


# ── what Genie Pulse did (read from the database, live) ──────────────────────────────────────
def _incidents(db, since) -> list[tuple[Incident, Run]]:
    rows = db.execute(select(Incident, Run).join(Run, Run.run_id == Incident.run_id)
                      .where(Run.user_id.in_(list(USERS)), Incident.created_at >= since)
                      .order_by(Incident.id)).all()
    return [(i, r) for i, r in rows if (i.evidence or {}).get("simulated")]


def _check(label: str, done: bool, detail: str = "", link: str = "", action: str = "") -> dict:
    return {"label": label, "done": bool(done), "detail": detail, "link": link, "action": action}


def checklist(act_id: str) -> list[dict]:
    since = session_started()
    out: list[dict] = []
    with session_scope() as db:
        rows = _incidents(db, since)


        if act_id == "1":
            inc = next((i for i, r in rows if r.user_id == "90000101" and i.rule_id == "FILE_LOCKED"), None)
            st = _state("asha")
            out += [
                _check("Asha's failure reached Genie Pulse", inc, f"incident #{inc.id}" if inc else "",
                       f"/incidents/{inc.id}" if inc else ""),
                _check("Answered by a known-error rule", inc and inc.source == "rule",
                       f"in {st['answer_s']} s" if st["answer_s"] else ""),
                _check("Asha sees the answer on her PC", st["phase"] in ("answer", "done", "closed") and inc),
                _check("Asha reran – the incident closed itself", inc and inc.state == "RESOLVED"),
            ]
        elif act_id == "2":
            deps = [i for i, r in rows if i.category == "EXTERNAL_DEPENDENCY"]
            dis = list(db.scalars(select(DependencyIncident).where(DependencyIncident.opened_at >= since)))
            opened = next((d for d in dis), None)
            told = len({r.user_id for i, r in rows if i.dependency_incident_id and i.status_written})
            blocked = any(_state(pid)["blocked"] for pid in BY_PERSONA)
            out += [
                _check(f"{len(deps)} of 3 failures reached Genie Pulse", len(deps) >= 3),
                _check("One outage opened – not three bot tickets", opened,
                       f"{opened.dependency_id} · {opened.state}" if opened else "", "/incidents/outages"),
                _check(f"Users told it is not a bot problem ({told}/3)", told >= 3),
                _check("The next run waits until the system is back", blocked, "",
                       "", "start:asha" if opened and opened.state != "RECOVERED" and not blocked else ""),
                _check("L2 closes the outage when the API is back", opened and opened.state == "RECOVERED", "",
                       "/incidents/outages"),
            ]
        elif act_id in ("3", "4"):
            defect = [i for i, r in rows if i.known_issue_id and i.category == "BOT_DEFECT"]
            ki = db.get(KnownIssue, defect[0].known_issue_id) if defect else None
            if act_id == "3":
                n_users = len({r.user_id for i, r in rows if ki and i.known_issue_id == ki.id})
                status = ki.status if ki else ""
                fix_seen = sum(1 for pid in BY_PERSONA if _state(pid)["fix_seen"])
                ok = sum(1 for i, r in rows if ki and i.known_issue_id == ki.id and i.state == "RESOLVED")
                after = ("in_testing", "testing_failed", "ready_to_close", "resolved", "regression")
                out += [
                    _check(f"Grouped into one known issue ({n_users} users)", ki and n_users >= 3,
                           f"KI-{ki.id}" if ki else "", f"/incidents/known/{ki.id}" if ki else ""),
                    _check("L2 confirmed it and raised one Jira ticket", ki and ki.jira_key,
                           ki.jira_key if ki and ki.jira_key else "Open the known issue → Confirm → Raise Jira",
                           f"/incidents/known/{ki.id}" if ki else ""),
                    _check("L2 moved the ticket to In Testing (in Jira)", status in after,
                           "Move it in Jira, then Check Jira now" if ki and ki.jira_key and status not in after else "",
                           "", "check_jira" if ki and ki.jira_key and status not in after else ""),
                    _check(f"Each user's GenieGuard says 'A fix is ready' ({fix_seen}/3)", fix_seen >= 3),
                    _check(f"Reruns worked ({ok}/3)", ok >= 3),
                    _check("Team asked to move the ticket to Done", status in ("ready_to_close", "resolved")),
                    _check("L2 moved the ticket to Done (in Jira)", status == "resolved", "",
                           "", "check_jira" if status == "ready_to_close" else ""),
                ]
            else:
                hang = next((i for i, r in rows if r.failure_type == "HANG"), None)
                auto = db.scalar(select(TicketRequest).join(Incident, Incident.id == TicketRequest.incident_id)
                                 .where(TicketRequest.source == "auto", Incident.created_at >= since))
                reg = ki and (ki.status == "regression" or ki.regression)
                out += [
                    _check("Frozen run stopped after 30 s and reported", hang, f"incident #{hang.id}" if hang else "",
                           f"/incidents/{hang.id}" if hang else ""),
                    _check("Overnight run: ticket requested automatically", auto),
                    _check("Defect came back after Done: regression, team alerted", reg,
                           f"KI-{ki.id}" if ki else "Play act 3 to the end first", f"/incidents/known/{ki.id}" if ki else ""),
                ]
        else:
            part = next((i for i, r in rows if (i.evidence or {}).get("partial")), None)
            ai = next((i for i, r in rows if r.user_id == "90000102" and i.source in ("ai", "none")), None)
            out += [
                _check("Partly completed run with data warnings", part, "", f"/incidents/{part.id}" if part else ""),
                _check("New error: AI suggestion for L2 (or 'no answer' when the AI is off)", ai,
                       ("AI" if ai and ai.source == "ai" else "AI is off – L2 answers it") if ai else "",
                       f"/incidents/{ai.id}" if ai else ""),
            ]
    return out


def journey(pid: str) -> list[dict]:
    """Follow one user ID through Genie Pulse, from the uploaded log to the answer and the emails."""
    p = BY_PERSONA[pid]
    since = session_started()
    out: list[dict] = []
    with session_scope() as db:
        for i, r in _incidents(db, since):
            if r.user_id != p["user"]:
                continue
            out.append({"at": r.received_at, "step": "Upload",
                        "text": f"GenieGuard sent log.txt + meta.json with user_id {r.user_id} (run {r.run_id[:8]}"
                                + (f", rerun of {r.parent_run_id[:8]}" if r.parent_run_id else "") + ")"})
            out.append({"at": i.created_at, "step": "Incident",
                        "text": f"#{i.id} · {i.category} · answered by {(i.decision or {}).get('answered_by') or i.source}"
                                f" · now {i.state}", "link": f"/incidents/{i.id}"})
            if i.known_issue_id:
                ki = db.get(KnownIssue, i.known_issue_id)
                out.append({"at": i.created_at, "step": "Known issue",
                            "text": f"KI-{ki.id} ({ki.status})" + (f" · Jira {ki.jira_key}: shows the number of users, "
                                                                     "never their IDs" if ki.jira_key else ""),
                            "link": f"/incidents/known/{ki.id}"})
            if i.dependency_incident_id:
                d = db.get(DependencyIncident, i.dependency_incident_id)
                if d:
                    out.append({"at": i.created_at, "step": "Outage",
                                "text": f"{d.dependency_id} · {d.state}", "link": "/incidents/outages"})
            tr = db.scalar(select(TicketRequest).where(TicketRequest.incident_id == i.id))
            if tr:
                out.append({"at": tr.submitted_at, "step": "Ticket request",
                            "text": f"{tr.source} · {tr.status}" + (f" · {tr.jira_key}" if tr.jira_key else "")})
            if i.outcome:
                out.append({"at": i.outcome.get("at"), "step": "Rerun result",
                            "text": f"{i.outcome.get('result')} (reported by GenieGuard)"})
        for n in db.scalars(select(Notification).where(Notification.created_at >= since).order_by(Notification.id)):
            if f"user:{p['user']}" in (n.targets or []):
                out.append({"at": n.created_at, "step": "Email to the user",
                            "text": f"{n.subject} · {n.status}", "email_id": n.id})
    for e in out:
        at = e["at"]
        if isinstance(at, str) and at:
            at = datetime.fromisoformat(at)
        if isinstance(at, datetime) and at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        e["at"] = at.isoformat() if isinstance(at, datetime) else ""
    out.sort(key=lambda e: e["at"])
    return out


def emails() -> list[dict]:
    since = session_started()
    with session_scope() as db:
        rows = list(db.scalars(select(Notification).where(Notification.created_at >= since)
                               .order_by(Notification.id.desc()).limit(40)))
        out = []
        for n in rows:
            users = [t.split(":", 1)[1] for t in (n.targets or []) if t.startswith("user:")]
            who = ", ".join(USERS[u]["name"] if u in USERS else "a user" for u in users) or "Genie support team"
            out.append({"id": n.id, "kind": n.kind, "to": who, "team": not users, "subject": n.subject,
                        "status": n.status, "at": n.created_at})
    return out


def overview() -> dict:
    from genie_ai import pilot

    s = get_settings()
    return {
        "allowed": allowed(), "env": s.env, "poller_running": _poller_running(), "jira": bool(s.jira_enabled),
        "mail": s.notify_provider, "shadow": pilot.is_shadow(), "session_started": session_started(),
        "personas": [view(p["id"]) for p in PERSONAS],
        "acts": [{k: a[k] for k in ("id", "title", "story", "say")} | {"users": [BY_PERSONA[p]["name"] for p, _ in a["runs"]]}
                 for a in ACTS],
    }


# ── start again ───────────────────────────────────────────────────────────────────────────────
def reset(actor: str) -> dict:
    """Close what the earlier demo left open (simulated items only) and start a new session. Nothing is deleted
    from the database; real incidents, known issues and outages are never touched."""
    if _starting() or any(st["busy"] for st in _states.values()):
        raise DemoError("wait until every PC is idle")
    now = utcnow()
    closed = dismissed = recovered = 0
    with session_scope() as db:
        sims = [i for i in db.scalars(select(Incident)) if (i.evidence or {}).get("simulated")]
        sim_ids = {i.id for i in sims}
        for i in sims:
            if i.state not in ("RESOLVED", "CLOSED"):
                i.state, i.closed_reason, i.closed_at = "CLOSED", DEMO_RESET_REASON, now
                closed += 1
        for ki in db.scalars(select(KnownIssue).where(KnownIssue.status != "dismissed")):
            ids = set(db.scalars(select(Incident.id).where(Incident.known_issue_id == ki.id)))
            if ids and ids <= sim_ids:
                ki.status = "dismissed"
                dismissed += 1
        for d in db.scalars(select(DependencyIncident).where(DependencyIncident.state.in_(("OPEN", "SUSPECTED")))):
            ids = set(db.scalars(select(Incident.id).where(Incident.dependency_incident_id == d.id)))
            if ids and ids <= sim_ids:
                d.state, d.recovered_at = "RECOVERED", now
                d.note = (d.note + " · closed by the live demo reset").strip(" ·")
                recovered += 1
        for jt in db.scalars(select(JiraTicket).join(TicketRequest, TicketRequest.jira_key == JiraTicket.key)
                             .where(TicketRequest.incident_id.in_(sim_ids or {-1}))):
            if jt.signature and not jt.signature.startswith("demo:"):
                jt.signature = f"demo:{jt.signature}"[:40]  # never seen as an earlier fix of a new demo run
        row = db.get(ControlSetting, SESSION_KEY)
        if row is None:
            db.add(ControlSetting(key=SESSION_KEY, value={"started": now.isoformat()}))
        else:
            row.value = {"started": now.isoformat()}
        audit(db, actor, "demo.reset", "demo", "", closed=closed, dismissed=dismissed, recovered=recovered)
    from genie_ai import known_issues
    from genie_ai.intake.processor import publish_dependencies

    known_issues.reset_condition_cache()
    try:
        publish_dependencies(guard().store)
        files = guard().cleanup()
    except Exception as e:  # noqa: BLE001 – the database part is done
        files = {"deleted": 0, "error": type(e).__name__}
    _states.clear()
    return {"closed": closed, "dismissed": dismissed, "recovered": recovered, "files": files}
