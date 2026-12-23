"""GenieGuard for the PC simulator – Python standard library only, no .NET needed.

The same flow and the same files as the C# skeleton (tools/genieguard-csharp) and the Node reference, so the demo
shows what the real GenieGuard will do:

* a separate program that starts the bot and watches it from OUTSIDE – its log file and the CPU of its process tree
  (the bot plus anything it started, e.g. Excel). Silent log + busy CPU = long run (reported, never stopped);
  silent log + idle = hung (stopped and uploaded). FR-3..FR-5, FR-25.
* before the start: this user's open failure of the task (the run counts as the rerun) and systems that are down
  (FR-14, FR-23). On a failure: log.txt first, then meta.json (FR-6..FR-8); then the answer window, always on top,
  which keeps re-reading the answer (ticket number, "Ticket already raised – Add me", "A fix is ready").
* it talks to Genie Pulse through the simulator door with the 12-hour key – no S3 keys on the PC.

Every run is reported to the Run monitor (FR-26): incidents/watch/<run_id>.json at the start, every few minutes while
it runs and at its end – Genie Pulse shows L2 every run live, per bot and per user. The user is never contacted about
it. A run that passes its task's long-run limit is a long run (busy, not an error).

Nothing here needs admin rights or installs: no services, no registry, no listening ports, no code downloaded; the key
is kept encrypted for this Windows user (DPAPI); only HTTPS to Genie Pulse; it reads the CPU of its own bot's processes
with the lowest access right (PROCESS_QUERY_LIMITED_INFORMATION). Its own log: <profile>\\GenieSim\\<emp>\\GenieGuard\\guard.log.

One GenieGuard per signed-in user watches every task that user starts (FR-27): the wrapper starts it once and hands
it each task as a small request file in %LOCALAPPDATA%\\GenieSim\\<employee no.>\\GenieGuard\\requests\\. Tasks are watched
independently – their own run ID, log, CPU and limits – so a frozen task is stopped without touching the others. The
same task twice at the same time is refused.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import logging.handlers
import os
import platform
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.parse
import uuid
from datetime import datetime
from pathlib import Path
from tkinter import messagebox

import common

glog = logging.getLogger("genieguard")

WIN = sys.platform == "win32"
MAX_LOG = 20 * 1024 * 1024
ERROR_LINE = re.compile(r"\t\[(ERROR|FATAL)\]", re.I)
INFO_LINE = re.compile(r"\t\[INFO\] : (.*?);?$")
COMPLETED = re.compile(r"Bot Run (Partially )?Completed", re.I)
CANCELLED = re.compile(r"Bot Run Cancelled", re.I)  # the user pressed Cancel on the task's own form – not a failure
WAITING = re.compile(r"\t\[INFO\] : Waiting for user input", re.I)  # FR-28 – optional line, not in today's bots
PROGRESS = re.compile(r"Processed\s+([\d,]+\s*/\s*[\d,]+)", re.I)


# ── the mailbox: incidents/… through Genie Pulse ───────────────────────────────────────────────────
class Mailbox:
    def __init__(self, url: str, key: str):
        self.url, self.key = url, key

    def get(self, key: str) -> dict | None:
        try:
            body = common._req("GET", "/object?key=" + urllib.parse.quote(key), self.url, self.key)
        except common.PulseError as e:
            if "said 404" in str(e):
                return None
            raise
        try:
            return json.loads(body.decode("utf-8-sig"))
        except ValueError:
            return None

    def put(self, key: str, body: bytes) -> None:
        common._req("PUT", "/object?key=" + urllib.parse.quote(key), self.url, self.key, body, timeout=60)

    def put_json(self, key: str, doc: dict) -> None:
        self.put(key, json.dumps(doc).encode())


# ── CPU of the bot and everything it started (standard library: Win32 calls via ctypes, /proc on Linux) ─
if WIN:
    from ctypes import wintypes

    class _PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.Process32FirstW.argtypes = _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PE)]
    _k32.Process32FirstW.restype = _k32.Process32NextW.restype = wintypes.BOOL
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    _k32.GetProcessTimes.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _INVALID = ctypes.c_void_p(-1).value


def _all_processes() -> list[tuple[int, int, str]]:
    """(pid, parent pid, name) of every process."""
    out: list[tuple[int, int, str]] = []
    if WIN:
        snap = _k32.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == _INVALID:
            return out
        try:
            e = _PE()
            e.dwSize = ctypes.sizeof(_PE)
            ok = _k32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                out.append((e.th32ProcessID, e.th32ParentProcessID, e.szExeFile))
                ok = _k32.Process32NextW(snap, ctypes.byref(e))
        finally:
            _k32.CloseHandle(snap)
        return out
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                stat = (d / "stat").read_text()
                name = stat[stat.index("(") + 1:stat.rindex(")")]
                out.append((int(d.name), int(stat[stat.rindex(")") + 2:].split()[1]), name))
            except (OSError, ValueError):
                pass
    return out


def _tree(root: int) -> list[tuple[int, str]]:
    procs = _all_processes()
    ids = {root}
    grew = True
    while grew:
        grew = False
        for pid, parent, _ in procs:
            if parent in ids and pid not in ids:
                ids.add(pid)
                grew = True
    return [(pid, name) for pid, _, name in procs if pid in ids]


def _cpu_seconds(pid: int) -> float:
    if WIN:
        h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return 0.0
        try:
            c, e, k, u = (wintypes.FILETIME() for _ in range(4))
            if not _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                return 0.0
            ticks = ((k.dwHighDateTime << 32) | k.dwLowDateTime) + ((u.dwHighDateTime << 32) | u.dwLowDateTime)
            return ticks / 10_000_000
        finally:
            _k32.CloseHandle(h)
    try:
        f = Path(f"/proc/{pid}/stat").read_text()
        parts = f[f.rindex(")") + 2:].split()
        return (int(parts[11]) + int(parts[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError):
        return 0.0


def window_responding(pids: set[int]) -> bool | None:
    """FR-28: does the bot still answer Windows messages? True = some visible window of the bot (or a process it
    started) responds – it is waiting for the user, not frozen; False = all its windows are 'Not Responding'; None = no
    visible window, or not Windows. Read-only (EnumWindows / IsHungAppWindow): GenieGuard never touches the window."""
    if not WIN or not pids:
        return None
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    seen: list[bool] = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _lp):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            seen.append(not user32.IsHungAppWindow(hwnd))
        return True

    try:
        user32.EnumWindows(proto(each), 0)
    except OSError:
        return None
    return any(seen) if seen else None


def tree_cpu(root: int) -> tuple[float, list[str]]:
    """CPU seconds used so far by the bot and its child processes, and their names."""
    tree = _tree(root)
    names: list[str] = []
    for _, n in tree:
        n = n.removesuffix(".exe")
        if n not in names:
            names.append(n)
    return sum(_cpu_seconds(pid) for pid, _ in tree), names


def kill_tree(p: subprocess.Popen) -> None:
    if WIN:
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, check=False)  # noqa: S607
    else:
        for pid, _ in reversed(_tree(p.pid)):
            try:
                os.kill(pid, 9)
            except OSError:
                pass
    try:
        p.wait(10)
    except subprocess.TimeoutExpired:
        pass


# ── the bot's log ──────────────────────────────────────────────────────────────────────────────────
def read_log(path: Path | None) -> str:
    if path is None or not path.exists():
        return ""
    data = path.read_bytes()  # opened read-only and shared – the bot keeps writing
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    return data.decode("utf-8-sig", "replace")


def find_log(folder: Path, started: float) -> Path | None:
    logs = [f for f in folder.glob("*_Log_*.txt") if f.stat().st_mtime >= started - 2]
    return max(logs, key=lambda f: f.stat().st_mtime) if logs else None


def classify(exit_code: int | None, hung: bool, log: str) -> str | None:
    """HANG | CRASH | ERROR_EXIT, or None for a run that worked (same rules as the C# and Node GenieGuard)."""
    if hung:
        return "HANG"
    errors = any(ERROR_LINE.search(line) for line in log.splitlines())
    if not errors and CANCELLED.search(log):
        return None
    done = bool(COMPLETED.search(log))
    if exit_code != 0 and not errors and not done:
        return "CRASH"
    if not errors and done:  # FR-4: completed with data warnings only – not a failure
        return None
    return "ERROR_EXIT" if exit_code != 0 or errors else None


def last_step(log: str) -> str:
    steps = [m.group(1) for line in log.splitlines() if (m := INFO_LINE.search(line.rstrip("\r")))]
    return steps[-1] if steps else ""


def progress(log: str) -> str:
    found = PROGRESS.findall(log)
    return found[-1] if found else ""


def iso(t: float) -> str:
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


# ── GenieGuard ─────────────────────────────────────────────────────────────────────────────────────
class Guard:
    def __init__(self, ui: Ui, box: Mailbox, a: argparse.Namespace):
        """a: bot, task, task_dir, mode, user and the optional limit overrides – one Guard per started task."""
        self.ui, self.box, self.a = ui, box, a
        self.key = f"{a.bot} · {a.task}"
        self.user, self.machine = a.user, platform.node() or "TEST-PC"
        self.folder = Path(a.task_dir)
        task = common.read_json(self.folder / "task.json", {})
        self.version = str(task.get("version", ""))

    def bot_cmd(self) -> list[str]:
        py = Path(sys.executable)
        pyw = py.with_name("pythonw.exe") if WIN and py.with_name("pythonw.exe").exists() else py
        return [str(pyw), str(common.HERE / "bot.py"), "--task-dir", str(self.folder)]

    def run(self, parent: str | None = None, trigger: str = "user") -> None:
        a, run_id = self.a, uuid.uuid4().hex  # FR-2: a GUID without dashes
        # FR-23: this user's open failure of this task – this run counts as its rerun (never blocks)
        open_doc = self.box.get(f"incidents/users/{self.user}/open.json") or {}
        mine = next((x for x in open_doc.get("tasks", []) if x.get("bot") == a.bot and x.get("task") == a.task), None)
        if mine and parent is None:
            self.ui.toast(mine.get("message", ""))
            parent, trigger = mine.get("run_id"), "next_run"
        # FR-14: a system this bot uses is down – say so before the start; the user may still run it
        deps = self.box.get("status/dependencies.json") or {}
        down = next((d for d in deps.get("dependencies", []) if d.get("status") == "OPEN" and
                     (not d.get("used_by_bots") or a.bot.lower() in [b.lower() for b in d["used_by_bots"]])), None)
        if down and a.mode == "attended":
            eta = f" Expected back: {down['eta']}." if down.get("eta") else ""
            if not self.ui.ask_run_anyway(f"{down.get('name')} is not available. {down.get('message', '')}{eta}\n\n"
                                          "The task will probably fail until it is back. Run it anyway?"):
                return
        hang, long_after, report_every = self.limits(deps)

        # start the bot exactly as the wrapper does today – the bot itself is unchanged
        started = time.time()
        self.ui.status(self.key, "running")
        common.note_run({"run_id": run_id, "user": self.user, "bot": a.bot, "task": a.task, "result": "running",
                         "guard": True, "mode": a.mode})
        self.parent = parent
        bot = subprocess.Popen(self.bot_cmd(), cwd=self.folder, env={**os.environ, "GENIE_GUARD_RUN": run_id})  # noqa: S603 – the task's own program
        glog.info("started %s run %s (pid %s)", self.key, run_id[:8], bot.pid)
        self.report(run_id, started, "started", 0, True, 0, [], "")
        code, hung, text, long_run = self.watch(bot, started, run_id, hang, long_after, report_every)
        failure = classify(code, hung, text)
        glog.info("%s run %s ended: exit %s, %s", self.key, run_id[:8], code, failure or "no failure")
        end = (("hung" if hung else "failed") if failure else "cancelled" if CANCELLED.search(text)
               else ("partial" if code == 2 else "completed"))
        self.report(run_id, started, end, 0, True, 0, [], text)  # FR-26: every run's end, for the Run monitor
        log = text
        if parent and end != "cancelled":  # FR-12: report this run against the FAILED run (a cancel proves nothing)
            self.box.put_json(f"incidents/outcome/{parent}.json", {
                "run_id": parent, "result": "failed" if failure else "success", "rerun_run_id": run_id,
                "trigger": trigger, "exit_code": code})
        common.note_run({"run_id": run_id, "result": failure or {"cancelled": "cancelled", "partial": "partially completed"}.get(end, "completed"),
                         "counted_as_rerun": bool(parent)})
        if failure is None:
            self.ui.status(self.key, "finished – nothing to report")
            return

        # FR-6..FR-8: log.txt FIRST, then meta.json (its arrival tells Genie Pulse the upload is complete)
        raw = log.encode("utf-8")[-MAX_LOG:]
        self.box.put(f"incidents/incoming/{run_id}/log.txt", raw)
        self.box.put_json(f"incidents/incoming/{run_id}/meta.json", {
            "run_id": run_id, "parent_run_id": parent, "bot": a.bot, "task": a.task, "bot_version": self.version,
            "user_id": self.user, "machine": self.machine, "mode": a.mode, "failure_type": failure, "exit_code": code,
            "last_step": last_step(log), "write_step_reached": "Saving to ICON" in log or "Creating ICON record" in log,
            "started_at": iso(started), "ended_at": iso(time.time()),
            "utc_offset": datetime.now().astimezone().strftime("%z")[:3] + ":" + datetime.now().astimezone().strftime("%z")[3:]})

        # FR-9: wait for the answer and show it
        self.ui.status(self.key, "failed – checking with Genie support")
        if a.mode == "attended":
            self.ui.checking(run_id, a.task, True)
        answer = self.wait_answer(run_id)
        self.ui.checking(run_id, a.task, False)
        if answer:
            common.note_run({"run_id": run_id, "answer": answer.get("title", "")})
        if answer is None:
            self.ui.toast("No answer from Genie support yet – your failure is recorded and they can see it.")
            return
        if a.mode == "unattended":  # FR-16: no window; a ticket is raised automatically when the answer says so
            t = answer.get("ticket") or {}
            if t.get("auto_submit") and not t.get("key"):
                self.box.put_json(f"incidents/submitted/{run_id}.json",
                                  {"run_id": run_id, "user_id": self.user, "comments": "Overnight run", "urgency": "normal"})
            return
        if answer.get("shadow"):
            self.ui.toast("Genie support has your failure (shadow mode – no answer is shown yet).")
            return
        self.ui.status(self.key, "failed – answer shown")
        choice = self.ui.show_answer(run_id, a.task, answer, following=False)
        if choice == "rerun":  # FR-11: same task, NEW run ID, parent_run_id = this run
            self.run(parent=run_id, trigger="user")
        elif choice in ("ticket", "add_me"):  # FR-10 / FR-21
            self.box.put_json(f"incidents/submitted/{run_id}.json",
                              {"run_id": run_id, "user_id": self.user, "comments": "", "urgency": "normal"})
            self.ui.show_answer(run_id, a.task, None, following=True)
        else:  # FR-12: the user did not rerun
            self.box.put_json(f"incidents/outcome/{run_id}.json",
                              {"run_id": run_id, "result": "not_rerun", "rerun_run_id": None, "trigger": "user",
                               "exit_code": None})

    def limits(self, deps: dict) -> tuple[float, float, float]:
        """FR-25: limits per bot task from Genie Pulse (status/dependencies.json) unless given on the command line."""
        a = self.a
        if a.hang_seconds:
            return a.hang_seconds, a.long_run_seconds or 900, a.report_seconds or 300
        lr = deps.get("long_run") or {}
        lim = {"long_after_min": 15, "hang_idle_min": 30, "report_every_min": 5, **(lr.get("default") or {}),
               **((lr.get("tasks") or {}).get(f"{a.bot}|{a.task}") or {})}
        return lim["hang_idle_min"] * 60, lim["long_after_min"] * 60, lim["report_every_min"] * 60

    def watch(self, bot: subprocess.Popen, started: float, run_id: str, hang: float, long_after: float,
              report_every: float) -> tuple[int | None, bool, str, bool]:
        """FR-3..FR-5, FR-25: watch from OUTSIDE – a frozen bot can't report itself."""
        startup = max(hang, 180.0)
        size, last_grow, last_busy = 0, started, started
        last_cpu: float | None = None
        last_sample, cpu_since_report = 0.0, 0.0
        long_since: float | None = None
        last_report: float | None = None
        sample_every = min(max(hang / 10, 1), 60)
        names: list[str] = []
        log_path: Path | None = None
        waiting = False  # FR-28: silent and idle, but the window answers (or the log says so) – the user's turn
        last_wait_check = 0.0
        while bot.poll() is None:
            time.sleep(0.5)
            now = time.time()
            log_path = log_path or find_log(self.folder, started)
            length = log_path.stat().st_size if log_path and log_path.exists() else 0
            if length > size:
                size, last_grow = length, now
            if now - last_sample >= sample_every:
                cpu, names = tree_cpu(bot.pid)
                if last_cpu is not None:
                    delta = cpu - last_cpu
                    cpu_since_report += delta
                    if delta >= 0.05 * (now - last_sample):  # ≥ 5 % of one core: busy
                        last_busy = now
                last_cpu, last_sample = cpu, now
            silent = now - last_grow
            busy = now - last_busy < sample_every * 2
            if long_since is None and size > 0 and busy and silent >= long_after:
                long_since = now  # a long run: report it, never stop it
                self.ui.status(self.key, "long run – busy, Genie support can see it")
            if last_report is None:
                last_report = started
            idle_for = now - max(last_grow, last_busy)
            was = waiting
            if busy or silent < min(hang, 60):
                waiting = False
            elif now - last_wait_check >= sample_every:  # checked at most once per CPU sample
                last_wait_check = now
                waiting = self.waiting_for_user(bot.pid, log_path)
            if waiting != was:
                self.ui.status(self.key, "waiting for the user's input" if waiting else "running")
                glog.info("%s run %s %s", self.key, run_id[:8], "waits for the user" if waiting else "runs again")
                last_report = 0.0  # tell Genie Pulse straight away
            if now - last_report >= report_every:  # FR-26: every run reports every few minutes while it runs
                last_report = now
                phase = "waiting" if waiting else ("long_run" if busy else "quiet") if long_since is not None else "running"
                self.report(run_id, started, phase, silent, busy, cpu_since_report, names, read_log(log_path))
                cpu_since_report = 0.0
            limit = hang if size > 0 else startup
            if silent > limit and idle_for > limit and not waiting:  # silent AND idle AND not answering: really hung
                self.ui.status(self.key, "stopped responding – stopped by GenieGuard")
                kill_tree(bot)
                return None, True, read_log(log_path), long_since is not None
        time.sleep(0.3)  # let the last write land
        return bot.returncode, False, read_log(log_path or find_log(self.folder, started)), long_since is not None

    def waiting_for_user(self, pid: int, log_path: Path | None) -> bool:
        """A form is open: the window still answers Windows, or the bot's last line says it waits (FR-28)."""
        responding = window_responding({p for p, _ in _tree(pid)})
        if responding is not None:
            return responding
        tail = read_log(log_path).rstrip().splitlines()[-1:] if log_path else []
        return bool(tail and WAITING.search(tail[0]))

    def report(self, run_id: str, started: float, phase: str, silent: float, busy: bool, cpu: float,
               names: list[str], log: str) -> None:
        """FR-26: incidents/watch/<run_id>.json, rewritten at each report – L2 sees it on the Run monitor; the user is
        not contacted. A report that can't be sent is skipped (the next one replaces it); it never stops the watch."""
        now = time.time()
        try:
            self._report(run_id, started, phase, silent, busy, cpu, names, log, now)
        except Exception as e:  # noqa: BLE001
            glog.warning("report %s for %s not sent: %s", phase, run_id[:8], e)

    def _report(self, run_id: str, started: float, phase: str, silent: float, busy: bool, cpu: float,
                names: list[str], log: str, now: float) -> None:
        a = self.a
        self.box.put_json(f"incidents/watch/{run_id}.json", {
            "parent_run_id": getattr(self, "parent", None) or "",
            "schema": 1, "run_id": run_id, "bot": a.bot, "task": a.task, "bot_version": self.version,
            "user_id": self.user, "machine": self.machine, "mode": a.mode, "started_at": iso(started),
            "utc_offset": datetime.now().astimezone().isoformat()[-6:], "updated_at": iso(now), "phase": phase,
            "minutes_running": round((now - started) / 60, 1), "silent_minutes": round(silent / 60, 1), "busy": busy,
            "cpu_seconds_recent": round(cpu, 1), "lines": len([x for x in log.splitlines() if x.strip()]),
            "last_step": last_step(log), "progress": progress(log), "processes": names})

    def wait_answer(self, run_id: str) -> dict | None:
        until = time.time() + 120
        while time.time() < until:
            doc = self.box.get(f"incidents/status/{run_id}.json")
            if doc:
                return doc
            time.sleep(3)
        return None


# ── the windows (Tk runs on the main thread; GenieGuard's work runs in a background thread) ──────────
class Ui:
    """The status strip – one line per task being watched – plus toasts and answer windows. Tk runs on the main
    thread; each task's Guard runs in its own thread and calls in through a queue."""

    def __init__(self, box: Mailbox, user: str):
        self.box, self.user = box, user
        self.root = tk.Tk()
        self.root.title("GenieGuard")
        self.root.attributes("-topmost", True)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.root.iconify)  # it keeps watching; the wrapper ends it
        self.calls: queue.Queue = queue.Queue()
        bar = tk.Frame(self.root, bg="#1f3a5f", padx=12, pady=8)
        bar.pack(fill="x")
        tk.Label(bar, text="🛡  GenieGuard", fg="white", bg="#1f3a5f", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        tk.Label(bar, text=f"Watching the Genie Bot tasks of {user}", fg="#c8d6e8", bg="#1f3a5f",
                 font=("Segoe UI", 9)).pack(anchor="w")
        self.lines = tk.Frame(self.root, padx=12, pady=6)
        self.lines.pack(fill="x")
        self.rows: dict[str, tk.Label] = {}
        self.state: dict[str, str] = {}
        self.idle = tk.Label(self.lines, text="Waiting for a task…", anchor="w", width=48, font=("Segoe UI", 9))
        self.idle.pack(fill="x")
        self.checking_wins: dict[str, tk.Toplevel] = {}
        self.windows = 0
        self._place()
        self.root.after(200, self._pump)

    def _place(self) -> None:
        self.root.update_idletasks()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        self.root.geometry(f"+{self.root.winfo_screenwidth() - w - 24}+{self.root.winfo_screenheight() - h - 80}")

    # called from a task's thread: run fn on the Tk thread and wait for its result
    def _call(self, fn, *args):
        done, box = threading.Event(), {}

        def go():
            try:
                box["v"] = fn(*args)
            finally:
                done.set()
        self.calls.put(go)
        done.wait()
        return box.get("v")

    def _pump(self) -> None:
        while not self.calls.empty():
            self.calls.get()()
        self.root.after(100, self._pump)

    def status(self, key: str, text: str) -> None:
        self.state[key] = text  # read by the session for running.json (the wrapper's "Running now")

        def go():
            self.idle.pack_forget()
            row = self.rows.get(key)
            if row is None:
                row = self.rows[key] = tk.Label(self.lines, anchor="w", width=48, font=("Segoe UI", 9))
                row.pack(fill="x")
            row.config(text=f"{key} – {text}", fg="#a4262c" if "failed" in text or "stopped" in text else
                       "#9a6700" if "long run" in text else "#1b1b1b")
            self._place()
        self.calls.put(go)

    def toast(self, text: str) -> None:
        if not text:
            return

        def go():
            t = tk.Toplevel(self.root)
            t.title("GenieGuard")
            t.attributes("-topmost", True)
            tk.Label(t, text=text, wraplength=380, justify="left", padx=16, pady=14, font=("Segoe UI", 10)).pack()
            t.after(9000, t.destroy)
        self.calls.put(go)

    def checking(self, run_id: str, task: str, on: bool) -> None:
        def go():
            if on and run_id not in self.checking_wins:
                t = self.checking_wins[run_id] = tk.Toplevel(self.root)
                t.title(f"GenieGuard – {task}")
                t.attributes("-topmost", True)
                tk.Label(t, text="Checking what happened…", font=("Segoe UI", 11, "bold"), padx=20, pady=14).pack()
                tk.Label(t, text=f"{task} stopped. Genie support is looking at the run – this takes a few seconds.",
                         padx=20, pady=10, wraplength=360).pack()
            elif not on and run_id in self.checking_wins:
                self.checking_wins.pop(run_id).destroy()
        self.calls.put(go)

    def ask_run_anyway(self, text: str) -> bool:
        return bool(self._call(lambda: messagebox.askyesno("GenieGuard", text, parent=self.root)))

    def show_answer(self, run_id: str, task: str, answer: dict | None, following: bool) -> str:
        """Blocks the task's thread until the user picks: rerun | ticket | add_me | close."""
        done, pick = threading.Event(), {"v": "close"}

        def open_window():
            offset = 30 * (self.windows % 6)  # several answers at once: cascade them, never on top of each other
            self.windows += 1
            AnswerWindow(self.root, self.box, run_id, task, answer, following, offset,
                         lambda c: (pick.update(v=c), done.set()))
        self.calls.put(open_window)
        done.wait()
        return pick["v"]


class AnswerWindow:
    """UX-2: always on top; re-reads incidents/status/<run_id>.json every 5 s while open (FR-20, FR-21)."""

    def __init__(self, root: tk.Tk, box: Mailbox, run_id: str, task: str, answer: dict | None, following: bool,
                 offset: int, done):
        self.box, self.run_id, self.following, self.done = box, run_id, following, done
        self.w = tk.Toplevel(root)
        self.w.title(f"GenieGuard – {task}")
        self.w.attributes("-topmost", True)
        self.w.geometry(f"560x460+{120 + offset}+{80 + offset}")
        self.w.protocol("WM_DELETE_WINDOW", lambda: self.pick("close"))
        self.body = tk.Frame(self.w, padx=18, pady=14)
        self.body.pack(fill="both", expand=True)
        self.buttons = tk.Frame(self.w, padx=12, pady=10)
        self.buttons.pack(fill="x", side="bottom")
        self.shown = ""
        self.fresh: dict | None = None
        if answer:
            self.render(answer)
        self.w.after(500, self.reload)
        self.w.lift()
        self.w.focus_force()

    def reload(self) -> None:
        if not self.w.winfo_exists():
            return

        def fetch():
            try:
                self.fresh = self.box.get(f"incidents/status/{self.run_id}.json")
            except common.PulseError:
                pass
        threading.Thread(target=fetch, daemon=True).start()
        self.w.after(400, self._apply)
        self.w.after(5000, self.reload)

    def _apply(self) -> None:
        if self.fresh and self.w.winfo_exists():
            self.render(self.fresh)

    def pick(self, choice: str) -> None:
        self.w.destroy()
        self.done(choice)

    def text(self, s: str, size: int = 10, bold: bool = False, color: str = "#1b1b1b") -> None:
        tk.Label(self.body, text=s, wraplength=510, justify="left", anchor="w", fg=color, bg=self.bg,
                 font=("Segoe UI", size, "bold" if bold else "normal")).pack(anchor="w", pady=(0, 8))

    def render(self, a: dict) -> None:
        sig = json.dumps(a, sort_keys=True)
        if sig == self.shown:
            return
        self.shown = sig
        for w in (*self.body.winfo_children(), *self.buttons.winfo_children()):
            w.destroy()
        fix = a.get("state") == "FIX_READY"
        self.bg = "#e8f5e9" if fix else "#ffffff"
        for w in (self.w, self.body, self.buttons):
            w.config(bg=self.bg)
        self.text("A fix is ready – please run the task again" if fix else a.get("title", ""), 13, True)
        if a.get("ai_generated"):
            self.text("AI suggestion – not verified", 9, color="#616161")
        self.text(a.get("message", ""))
        steps = a.get("user_steps") or []
        if steps:
            self.text("What to do", bold=True)
            for i, s in enumerate(steps, 1):
                self.text(f"{i}. {s}")
        if a.get("owner"):
            self.text(f"Who fixes this: {a['owner']}", color="#616161")
        t = a.get("ticket") or {}
        if t.get("message"):
            self.text(t["message"], bold=True, color="#005a9e")
        elif self.following:
            self.text("Ticket requested – the ticket number appears here when Genie support has it.", color="#616161")
        self.button("Close", "close")
        if self.following:
            return
        if t.get("action") == "add_me" and t.get("key"):
            self.button(f"Add me to {t['key']}", "add_me")
        elif t.get("recommended") and not t.get("key") and t.get("state") != "already_on":
            self.button("Raise ticket", "ticket")
        if (a.get("rerun") or {}).get("allowed") or fix:
            self.button("Run the task again" if fix else "Rerun", "rerun", primary=True)

    def button(self, label: str, choice: str, primary: bool = False) -> None:
        tk.Button(self.buttons, text=label, padx=12, pady=4, command=lambda: self.pick(choice),
                  bg="#0f6cbd" if primary else None, fg="white" if primary else None).pack(side="right", padx=4)


class Session:
    """FR-27: one GenieGuard per signed-in user. Picks up the wrapper's start requests and watches each task in its
    own thread; refuses a task that is already running; tells the wrapper what is running (running.json)."""

    def __init__(self, ui: Ui, box: Mailbox, a: argparse.Namespace):
        self.ui, self.box, self.a = ui, box, a
        self.dir = common.guard_dir(a.user)
        (self.dir / "requests").mkdir(parents=True, exist_ok=True)
        self.running: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.last_busy = time.time()

    def loop(self) -> None:
        """Never ends on an error (one bad file or a busy file on Windows must not stop new tasks being picked up)."""
        while True:
            try:
                if self.tick():
                    return
            except Exception:  # noqa: BLE001
                glog.exception("session loop")
            time.sleep(1)

    def tick(self) -> bool:
        """One pass; True when GenieGuard should close: signed out, or nothing to watch for idle_minutes (default 1)."""
        common.write_json(self.dir / "alive.json", {"at": time.time(), "pid": os.getpid()})
        for req in sorted((self.dir / "requests").glob("*.json")):
            doc = common.read_json(req, None)
            try:
                req.unlink(missing_ok=True)
            except PermissionError:
                continue  # the wrapper is still writing it: next pass
            if doc:
                self.start(doc)
        with self.lock:
            common.write_json(self.dir / "running.json", {"runs": [
                {**r, "state": self.ui.state.get(k, "starting")} for k, r in self.running.items()]})
            if self.running:
                self.last_busy = time.time()
            idle = not self.running and time.time() - self.last_busy > self.a.idle_minutes * 60
        stop = self.dir / "stop"
        if stop.exists() or idle:
            glog.info("closing: %s", "signed out" if stop.exists() else "nothing to watch")
            stop.unlink(missing_ok=True)
            (self.dir / "alive.json").unlink(missing_ok=True)
            (self.dir / "running.json").unlink(missing_ok=True)
            self.ui.calls.put(self.ui.root.destroy)
            return True
        return False

    def start(self, doc: dict) -> None:
        key = f"{doc['bot']} · {doc['task']}"
        with self.lock:
            if key in self.running:  # the same task twice at the same time – as the real wrapper refuses it
                self.ui.toast(f"{doc['task']} is already running. Wait for it to finish before starting it again.")
                return
            self.running[key] = {"bot": doc["bot"], "task": doc["task"], "mode": doc.get("mode", "attended"),
                                 "since": time.time()}
        a = argparse.Namespace(bot=doc["bot"], task=doc["task"], task_dir=doc["task_dir"],
                               mode=doc.get("mode", "attended"), user=self.a.user, hang_seconds=self.a.hang_seconds,
                               long_run_seconds=self.a.long_run_seconds, report_seconds=self.a.report_seconds)

        def work():
            try:
                Guard(self.ui, self.box, a).run()
            except common.PulseError as e:
                self.ui.status(key, "could not reach Genie Pulse")
                self.ui.toast(f"GenieGuard could not reach Genie Pulse:\n{e}")
            except Exception as e:  # noqa: BLE001 – one task's problem never stops the others
                glog.exception("task %s", key)
                self.ui.status(key, f"GenieGuard error: {type(e).__name__}")
            finally:
                with self.lock:
                    self.running.pop(key, None)
        threading.Thread(target=work, daemon=True, name=key).start()


def request_start(user: str, bot: str, task: str, task_dir: str, mode: str) -> None:
    """Used by the wrapper: hand a task to the user's GenieGuard."""
    common.write_json(common.guard_dir(user) / "requests" / f"{time.time_ns()}.json",
                      {"bot": bot, "task": task, "task_dir": task_dir, "mode": mode})


def main() -> None:
    p = argparse.ArgumentParser(description="GenieGuard (PC simulator, Python) – one per signed-in user")
    p.add_argument("--user", required=True)
    p.add_argument("--idle-minutes", type=float, default=1, help="closes itself this long after the last task ends")
    p.add_argument("--hang-seconds", type=float, default=0, help="tests only – otherwise the limits come from Genie Pulse")
    p.add_argument("--long-run-seconds", type=float, default=0)
    p.add_argument("--report-seconds", type=float, default=0)
    a = p.parse_args()
    url, key = os.environ.get("GENIE_PULSE_URL", ""), os.environ.get("GENIE_SIM_KEY", "")
    if common.guard_alive(a.user):
        return  # this user's GenieGuard is already running
    gdir = common.guard_dir(a.user)
    gdir.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(gdir / "guard.log", maxBytes=512_000, backupCount=1, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    glog.addHandler(h)
    glog.setLevel(logging.INFO)
    glog.info("GenieGuard started for %s (pid %s)", a.user, os.getpid())
    box = Mailbox(url, key)
    ui = Ui(box, a.user)
    if not url or not key:
        messagebox.showwarning("GenieGuard", "No Genie Pulse address or simulator key – start tasks from GenieBot.bat.")
        return
    threading.Thread(target=Session(ui, box, a).loop, daemon=True).start()
    ui.root.mainloop()


if __name__ == "__main__":
    main()
