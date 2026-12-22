"""Scenario packs for the GenieGuard workbench: short stories that play themselves, step by step, on several test
PCs – with a check after each step and a link to where to look in Genie Pulse.

Steps that need a person (moving a Jira ticket, adding a rule) pause the pack until "Continue" is clicked.
Test users are 452xxxx only; every run is marked simulated (DEV/UAT).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from genie_ai.sim.workbench import Workbench, WorkbenchError, catalog, load_users, save_user

PACK_USERS = [("4529001", "Asha (pack)"), ("4529002", "Ben (pack)"), ("4529003", "Chen (pack)"),
              ("4529004", "Dana (pack)"), ("4529005", "Eli (pack)"), ("4529006", "Fay (pack)")]
WAIT_S = 120


@dataclass
class Step:
    kind: str  # run | ticket | wait_key | expect | manual | stop | start | updates | rerun
    user: int = 0  # index into PACK_USERS
    ref: str = ""  # "X1" (bot X task 1), "X2", "Y1"
    outcome: str = ""
    text: str = ""  # shown to the presenter
    check: Callable[[dict], bool] | None = None
    look: str = ""  # console page to open
    opts: dict = field(default_factory=dict)


@dataclass
class Pack:
    key: str
    title: str
    story: str
    steps: list[Step]


def _t(d: dict) -> dict:
    return (d.get("doc") or {}).get("ticket") or {}


PACKS = [
    Pack("same-bot-two-tasks", "Same bot, two tasks – one ticket",
         "Two users of one bot hit the same defect in different tasks. The first raises a ticket; the second sees "
         "'Ticket already raised' and clicks Add me. The Jira summary drops the task name and lists both tasks.", [
             Step("run", 0, "X1", "bot-defect", "Asha runs task 1 – bot defect"),
             Step("ticket", 0, text="Asha clicks Raise ticket"),
             Step("wait_key", 0, text="Waiting for the Jira number"),
             Step("run", 1, "X2", "bot-defect", "Ben runs task 2 of the same bot – same defect"),
             Step("expect", 1, text="Ben is offered Add me to the same ticket",
                  check=lambda d: _t(d).get("action") == "add_me" and bool(_t(d).get("key"))),
             Step("ticket", 1, text="Ben clicks Add me"),
             Step("expect", 1, text="Ben is on the ticket",
                  check=lambda d: _t(d).get("state") in ("linked", "already_on", "raised")),
             Step("manual", text="Open the ticket in Jira about a minute later: the summary names the bot only, "
                                 "Users Affected lists both tasks and both users, and Log File Path(s) has both runs.",
                  look="/incidents/known"),
         ]),
    Pack("two-bots-same-error", "Same error in two bots – Correlation",
         "Two bots fail in the same shared Genie code. Each bot gets its own known issue; Incidents → Correlation "
         "suggests they are the same root cause and L2 decides.", [
             Step("run", 2, "X1", "shared-defect", "Chen runs bot X – error in shared code"),
             Step("run", 4, "X1", "shared-defect", "Eli runs bot X – the same: a known issue for bot X"),
             Step("run", 3, "Y1", "shared-defect", "Dana runs bot Y – the same error in the same shared code"),
             Step("run", 5, "Y1", "shared-defect", "Fay runs bot Y – a separate known issue for bot Y"),
             Step("expect", 5, text="Fay's run is in bot Y's own known issue",
                  check=lambda d: bool((d.get("doc") or {}).get("known_issue"))),
             Step("manual", text="Open Incidents → Correlation → Suggested links: the two known issues are listed "
                                 "('same shared code'). Click Same root cause.", look="/incidents/correlation"),
         ]),
    Pack("silent-outage", "Silent outage – several bots, one system",
         "Three users of two bots get the same 503 from a system that is not registered. Correlation shows it "
         "under 'Same time, same system' so L2 can declare the outage.", [
             Step("run", 0, "X1", "ext-503", "Asha – 503 from the pricing service"),
             Step("run", 1, "Y1", "ext-503", "Ben (other bot) – the same 503"),
             Step("run", 4, "X2", "ext-503", "Eli – the same 503"),
             Step("manual", text="Open Incidents → Correlation → Same time, same system: one burst, 2 bots, 3 users. "
                                 "Declare the outage under Runbooks → Systems & outages if it was really down.",
                  look="/incidents/correlation"),
         ]),
    Pack("data-warnings", "Partly completed run with data warnings",
         "The bot finishes but skips rows with bad input. No user e-mail; L2 sees the data warnings as evidence if "
         "the user later says the output is wrong.", [
             Step("run", 5, "X1", "partial-data", "Fay runs a task with bad input rows"),
             Step("manual", text="Open Findings → Data warnings: the warning is listed with its count.",
                  look="/incidents/data-warnings"),
         ]),
    Pack("overnight", "Unattended overnight run",
         "An overnight run fails while nobody watches. No window is shown; a ticket is raised automatically and "
         "the user is listed on it.", [
             Step("run", 4, "Y1", "bot-defect", "Eli's overnight run of bot Y fails", opts={"unattended": True}),
             Step("wait_key", 4, text="Waiting for the automatic ticket"),
             Step("manual", text="Open the incident: 'Raised automatically – unattended run'. Users Affected lists "
                                 "Eli (overnight).", look="/incidents"),
         ]),
    Pack("fix-in-testing", "Fix in testing – the user is told after GenieGuard restarts",
         "The user raised a ticket and closed the bot. L2 moves the ticket to In Testing. When the user starts "
         "GenieGuard again, the start-up check says the fix is ready and the rerun works.", [
             Step("run", 2, "Y2", "bot-defect", "Chen runs bot Y task 2 – bot defect"),
             Step("ticket", 2, text="Chen raises a ticket"),
             Step("wait_key", 2, text="Waiting for the Jira number"),
             Step("stop", 2, text="Chen closes the bot and GenieGuard"),
             Step("manual", text="In Jira, move the ticket to In Testing (fill L2 RCA and L2 Resolution). Then on the "
                                 "known issue page click Check Jira now, and come back here.", look="/incidents/known"),
             Step("start", 2, text="Chen starts GenieGuard again – start-up check of open failures"),
             Step("expect", 2, text="'A fix is ready – please run the task again'",
                  check=lambda d: (d.get("doc") or {}).get("state") == "FIX_READY" or d.get("phase") == "fix_ready"),
             Step("rerun", 2, text="Chen reruns – it works"),
         ]),
]
BY_KEY = {p.key: p for p in PACKS}


def refs() -> dict[str, str]:
    """Pick real tasks: bot X with two tasks (X1, X2) and another bot Y (Y1, Y2 – Y2 may equal Y1)."""
    cat = catalog()
    by_bot: dict[str, list[str]] = {}
    for c in cat:
        by_bot.setdefault(c["bot"], []).append(c["ref"])
    bots = sorted(by_bot, key=lambda b: -len(by_bot[b]))
    if len(bots) < 2 or len(by_bot[bots[0]]) < 2:
        raise WorkbenchError("scenario packs need two bots and a bot with two tasks – add them under Bots & tasks "
                             "or click Refresh from S3")
    x, y = by_bot[bots[0]], by_bot[bots[1]]
    return {"X1": x[0], "X2": x[1], "Y1": y[0], "Y2": y[1] if len(y) > 1 else y[0]}


def ensure_users() -> None:
    have = {u["user"] for u in load_users()}
    for user, name in PACK_USERS:
        if user not in have:
            save_user(user, name)


class Player:
    """Plays one pack (or all of them) in a background thread; the window reads state()."""

    def __init__(self, wb: Workbench):
        self.wb = wb
        self.lock = threading.Lock()
        self.queue: list[str] = []
        self.current = ""
        self.index = 0
        self.log: list[dict] = []
        self.waiting = ""  # manual step text while paused
        self.look = ""
        self.running = False
        self.failed = 0
        self._go = threading.Event()
        self._thread: threading.Thread | None = None

    def state(self) -> dict:
        p = BY_KEY.get(self.current)
        return {"running": self.running, "pack": self.current, "title": p.title if p else "", "step": self.index,
                "steps": len(p.steps) if p else 0, "waiting": self.waiting, "look": self.look,
                "log": self.log[-60:], "queue": list(self.queue), "failed": self.failed}

    def play(self, keys: list[str]) -> None:
        if self.running:
            raise WorkbenchError("a pack is already playing")
        bad = [k for k in keys if k not in BY_KEY]
        if bad or not keys:
            raise WorkbenchError("unknown pack")
        self.refs = refs()  # fail early when the catalog is too small
        ensure_users()
        self.queue, self.log, self.failed, self.running = list(keys), [], 0, True
        self._thread = threading.Thread(target=self._body, name="workbench-packs", daemon=True)
        self._thread.start()

    def resume(self) -> None:
        self._go.set()

    def stop(self) -> None:
        self.queue.clear()
        self._stop = True
        self._go.set()

    # -- internals
    def _say(self, text: str, result: str = "") -> None:
        with self.lock:
            self.log.append({"at": time.strftime("%H:%M:%S"), "pack": self.current, "text": text, "result": result})

    def _pc(self, i: int):
        return self.wb.pc(PACK_USERS[i][0])

    def _settle(self, pc, timeout: float = WAIT_S) -> None:
        end = time.time() + timeout
        while pc.busy and time.time() < end:
            time.sleep(0.3)
        if pc.phase == "notice" and pc.pending:  # pre-flight only informs: the presenter would click Run anyway
            pc.run_anyway()
            self._settle(pc, timeout)

    def _body(self) -> None:
        self._stop = False
        try:
            while self.queue and not self._stop:
                self.current = self.queue.pop(0)
                pack = BY_KEY[self.current]
                self._say(f"▶ {pack.title}")
                for n, st in enumerate(pack.steps, 1):
                    if self._stop:
                        break
                    self.index = n
                    try:
                        self._step(st)
                    except WorkbenchError as e:
                        self.failed += 1
                        self._say(f"{st.text or st.kind}: {e}", "fail")
                self._say(f"■ {pack.title} – done")
        finally:
            self.running, self.waiting, self.look, self.current = False, "", "", ""

    def _step(self, st: Step) -> None:
        if st.kind == "manual":
            self.waiting, self.look = st.text, st.look
            self._say("Your turn: " + st.text, "wait")
            self._go.clear()
            self._go.wait()
            self.waiting, self.look = "", ""
            self._say("Continued", "ok")
            return
        pc = self._pc(st.user)
        if st.kind == "run":
            if not pc.guard_on:
                pc.start_guard()
            self._settle(pc)
            pc.run(self.refs[st.ref], st.outcome, unattended=bool(st.opts.get("unattended")), check_open=False)
            self._settle(pc)
            self._say(f"{st.text} → {pc.phase}", "error" if pc.phase == "error" else "ok")
            if pc.phase == "error":
                raise WorkbenchError(pc.error or "the run failed")
        elif st.kind == "ticket":
            pc.ticket("Scenario pack")
            self._say(st.text, "ok")
        elif st.kind == "wait_key":
            end = time.time() + WAIT_S
            while time.time() < end and not _t(pc.snapshot()).get("key"):
                pc.check_updates()
                time.sleep(3)
            key = _t(pc.snapshot()).get("key")
            if not key:
                raise WorkbenchError("no Jira number after 2 minutes – is Jira on? (Integrations)")
            self._say(f"{st.text}: {key}", "ok")
        elif st.kind == "expect":
            end = time.time() + 30
            ok = False
            while time.time() < end and not ok:
                pc.check_updates() if pc.open else None
                ok = bool(st.check and st.check(pc.snapshot()))
                if not ok:
                    time.sleep(2)
            if not ok:
                raise WorkbenchError("expected: " + st.text)
            self._say(st.text, "ok")
        elif st.kind == "stop":
            self._settle(pc)
            pc.stop_guard()
            self._say(st.text, "ok")
        elif st.kind == "start":
            pc.start_guard()
            self._say(st.text, "ok")
        elif st.kind == "rerun":
            self._settle(pc)
            pc.rerun(works=True, check_systems=False)
            self._settle(pc)
            self._say(f"{st.text} → {pc.phase}", "ok")
        else:
            raise WorkbenchError(f"unknown step {st.kind}")
