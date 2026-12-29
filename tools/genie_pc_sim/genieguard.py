"""GenieGuard for the PC simulator – Python standard library only, no .NET needed.

The flow on a real PC: the wrapper lists the user's BOTS; the user opens one; the bot shows its own task list and the
user runs a task there, then maybe another, in the same window (a bot may be open twice, a different task in each).
GenieGuard therefore watches bot WINDOWS, not tasks, and is generic across bots and tasks (FR-29):

* it starts the bot and watches it from OUTSIDE – the CPU of its process tree (the bot plus anything it started, e.g.
  Excel), whether its windows answer Windows, and the log files it writes. A new log file is a new task run; its first
  lines name the bot and the task. The run ends at its end line (Bot Run Completed / Partially Completed / Cancelled),
  or a quiet, idle bot after an [ERROR] (back at its task list), or a hang, or the bot ending mid-task (a crash). A bot
  sitting at its task list is not a run. How to read a bot's log comes from Genie Pulse (status/dependencies.json →
  "bots"), with defaults that fit today's bots – no per-bot code here.
* silent log + busy CPU = long run (reported, never stopped); silent + idle but the window answers = waiting for the
  user (FR-28); silent + idle + not responding = hung (the bot window is stopped and the run uploaded). FR-3..FR-5, FR-25.
* when a bot opens: systems that are down and the user's open failures in this bot (FR-14, FR-23). When a run starts:
  if that task has an open failure, or the user pressed Rerun, the run counts as its rerun (FR-30). On a failure:
  log.txt first, then meta.json (FR-6..FR-8); then the answer window, always on top, which keeps re-reading the answer.
  Rerun relaunches the wrapper with a note – the user opens the bot and picks the task again.
* every run is reported to the Run monitor (FR-26) and the open bot windows to the "Bots open" strip – L2 only; the
  user is never contacted about it. It talks to Genie Pulse through the simulator door with the 12-hour key.

Nothing here needs admin rights or installs: no services, no registry, no listening ports, no code downloaded; the key
is kept encrypted for this Windows user (DPAPI); only HTTPS to Genie Pulse; processes are read with the lowest access
right (PROCESS_QUERY_LIMITED_INFORMATION); windows and open files are only read (IsHungAppWindow, Restart Manager).
Its own log: %LOCALAPPDATA%\\GenieSim\\<employee no.>\\GenieGuard\\guard.log.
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
WRAPPER_LOOKBACK = 600  # seconds: a wrapper failure written just before GenieGuard started still counts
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


# ── generic: how GenieGuard reads ANY bot (defaults; Genie Pulse may override per bot in dependencies.json) ──
DEFAULT_PROFILE = {
    "log_glob": "**/*_Log_*.txt",  # where the bot writes a task run's log, relative to the bot's folder
    "header_lines": 5,  # the bot and task names are in the first few lines
    "bot_line": r"\]\s*:\s*(.+?)\s+(?:PROD\s+|UAT\s+|DEV\s+)?Bot triggered",
    "task_line": r"Task\s*:\s*(.+?)\s*;?\s*$",
    "version_line": r"Version\s*:\s*(?:Ver\.\s*)?([\w.\-]+)",
    "error_settle_seconds": 15,  # after an [ERROR], a quiet, idle bot is back at its task list: the run has ended
}


def bot_profile(deps: dict, bot: str) -> dict:
    return {**DEFAULT_PROFILE, **(((deps.get("bots") or {}).get(bot)) or {})}


def run_header(log: str, prof: dict) -> tuple[str, str, str]:
    """(bot, task, version) from the first lines of a task run's log – '' when not there yet."""
    head = log.splitlines()[: int(prof.get("header_lines", 5))]
    found = {}
    for k in ("bot_line", "task_line", "version_line"):
        try:
            rx = re.compile(prof[k], re.I)
        except re.error:
            rx = re.compile(DEFAULT_PROFILE[k], re.I)
        found[k] = next((m.group(1).strip() for line in head if (m := rx.search(line.rstrip("\r")))), "")
    return found["bot_line"], found["task_line"], found["version_line"]


if WIN:
    class _RmUniqueProcess(ctypes.Structure):
        _fields_ = [("dwProcessId", wintypes.DWORD), ("ProcessStartTime", wintypes.FILETIME)]

    class _RmProcessInfo(ctypes.Structure):
        _fields_ = [("Process", _RmUniqueProcess), ("strAppName", ctypes.c_wchar * 256),
                    ("strServiceShortName", ctypes.c_wchar * 64), ("ApplicationType", ctypes.c_int),
                    ("AppStatus", wintypes.ULONG), ("TSSessionId", wintypes.DWORD), ("bRestartable", wintypes.BOOL)]


def log_owner(path: Path, pids: set[int]) -> int | None:
    """Which of these processes has the log file open – so two windows of the same bot get their own runs.
    Windows: the Restart Manager API (read-only, no admin rights); Linux: /proc/<pid>/fd. None when nobody holds it
    open (a bot that opens and closes the file per line) – the caller then decides another way."""
    if not pids:
        return None
    if WIN:
        try:
            rm = ctypes.WinDLL("rstrtmgr")
            sess, key = wintypes.DWORD(), ctypes.create_unicode_buffer(64)
            if rm.RmStartSession(ctypes.byref(sess), 0, key) != 0:
                return None
            try:
                files = (ctypes.c_wchar_p * 1)(str(path))
                if rm.RmRegisterResources(sess, 1, files, 0, None, 0, None) != 0:
                    return None
                needed, count, reasons = wintypes.UINT(0), wintypes.UINT(16), wintypes.DWORD(0)
                infos = (_RmProcessInfo * 16)()
                if rm.RmGetList(sess, ctypes.byref(needed), ctypes.byref(count), infos, ctypes.byref(reasons)) != 0:
                    return None
                return next((infos[i].Process.dwProcessId for i in range(count.value)
                             if infos[i].Process.dwProcessId in pids), None)
            finally:
                rm.RmEndSession(sess)
        except OSError:
            return None
    want = str(path.resolve())
    for pid in pids:
        try:
            for fd in Path(f"/proc/{pid}/fd").iterdir():
                try:
                    if os.readlink(fd) == want:
                        return pid
                except OSError:
                    continue
        except OSError:
            continue
    return None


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


# ── GenieGuard: one watcher per open bot window ───────────────────────────────────────────────────
class Run:
    """One task run inside a bot window: from its new log file to its end line (or error, hang, crash)."""

    def __init__(self, path: Path, bot: str, task: str, version: str, mode: str, started: float):
        self.id = uuid.uuid4().hex  # FR-2: a GUID without dashes
        self.path, self.bot, self.task, self.version, self.mode = path, bot, task, version, mode
        self.started = started
        self.parent: str | None = None
        self.trigger = "user"
        self.size, self.last_grow = 0, started
        self.long_since: float | None = None
        self.last_report = started
        self.waiting = False
        self.last_wait_check = 0.0
        self.cpu_since_report = 0.0
        self.error_seen = False


class BotWatch:
    """FR-27/FR-29: watches ONE bot window from OUTSIDE – its process tree's CPU, its windows, and the log files it
    writes. The bot shows its own task list; each task run writes a new log file whose first lines name the bot and the
    task, so GenieGuard needs no knowledge of any bot or task. An idle bot at its task list is not a run."""

    def __init__(self, session: Session, bot: str, folder: Path, mode: str, window: int):
        self.s, self.ui, self.box = session, session.ui, session.box
        self.a = session.a
        self.bot, self.folder, self.mode, self.window = bot, folder, mode, window
        self.user, self.machine = self.a.user, platform.node() or "TEST-PC"
        self.key = f"{bot} · window {window}"
        self.opened = time.time()
        self.proc: subprocess.Popen | None = None
        self.run: Run | None = None
        self.state = "opening"
        self.ran_any = False
        self.last_cpu: float | None = None
        self.last_sample = 0.0
        self.last_busy = self.opened
        self.recent_cpu = 0.0
        self.names: list[str] = []
        self.deps: dict = {}
        self.prof = DEFAULT_PROFILE

    # ── helpers ────────────────────────────────────────────────────────────────────────────────────
    def pids(self) -> set[int]:
        return {p for p, _ in _tree(self.proc.pid)} if self.proc and self.proc.poll() is None else set()

    def set_state(self, text: str) -> None:
        self.state = text
        self.ui.status(self.key, f"{self.run.task} – {text}" if self.run else text)
        self.s.changed()

    def limits(self, task: str) -> tuple[float, float, float]:
        """FR-25: limits from Genie Pulse – default, then this bot (key 'bot|*'), then this bot task."""
        a = self.a
        if a.hang_seconds:
            return a.hang_seconds, a.long_run_seconds or 900, a.report_seconds or 300
        lr = self.deps.get("long_run") or {}
        t = lr.get("tasks") or {}
        lim = {"long_after_min": 15, "hang_idle_min": 30, "report_every_min": 5, **(lr.get("default") or {}),
               **(t.get(f"{self.bot}|*") or {}), **(t.get(f"{self.bot}|{task}") or {})}
        return lim["hang_idle_min"] * 60, lim["long_after_min"] * 60, lim["report_every_min"] * 60

    def bot_cmd(self) -> list[str]:
        py = Path(sys.executable)
        pyw = py.with_name("pythonw.exe") if WIN and py.with_name("pythonw.exe").exists() else py
        return [str(pyw), str(common.HERE / "bot.py"), "--bot-dir", str(self.folder)]

    # ── open the bot ───────────────────────────────────────────────────────────────────────────────
    def open(self) -> bool:
        self.deps = self.box.get("status/dependencies.json") or {}
        self.prof = bot_profile(self.deps, self.bot)
        # FR-14: a system this bot uses is down – say so before it opens; the user may still open it
        down = next((d for d in self.deps.get("dependencies", []) if d.get("status") == "OPEN" and
                     (not d.get("used_by_bots") or self.bot.lower() in [b.lower() for b in d["used_by_bots"]])), None)
        if down and self.mode == "attended":
            eta = f" Expected back: {down['eta']}." if down.get("eta") else ""
            if not self.ui.ask_run_anyway(f"{down.get('name')} is not available. {down.get('message', '')}{eta}\n\n"
                                          f"{self.bot} tasks will probably fail until it is back. Open the bot anyway?"):
                return False
        # FR-23: this user's open failures in this bot – information only, never blocks
        mine = [x for x in (self.box.get(f"incidents/users/{self.user}/open.json") or {}).get("tasks", [])
                if x.get("bot") == self.bot]
        new = [x for x in mine if (x.get("run_id"), x.get("phase")) not in self.s.told]  # once per session
        if new and self.mode == "attended":
            self.s.told.update((x.get("run_id"), x.get("phase")) for x in new)
            self.ui.toast("\n\n".join(f"{x.get('task')}: {x.get('message', '')}" for x in new))
        self.proc = subprocess.Popen(self.bot_cmd(), cwd=self.folder,  # noqa: S603 – the bot's own program
                                     env={**os.environ, "GENIE_GUARD_ON": "1"})
        glog.info("opened %s (pid %s)", self.key, self.proc.pid)
        self.set_state("at its task list")
        return True

    # ── the watch loop ─────────────────────────────────────────────────────────────────────────────
    def watch(self) -> None:
        hang0 = self.limits("")[0]
        startup = max(hang0, 180.0)
        last_scan = 0.0
        while self.proc.poll() is None:
            time.sleep(0.5)
            now = time.time()
            r = self.run
            hang, long_after, report_every = self.limits(r.task) if r else (hang0, 0, 0)
            sample_every = min(max(hang / 10, 1), 60)
            if now - self.last_sample >= sample_every:
                cpu, self.names = tree_cpu(self.proc.pid)
                if self.last_cpu is not None:
                    delta = cpu - self.last_cpu
                    self.recent_cpu = delta
                    if r:
                        r.cpu_since_report += delta
                    if delta >= 0.05 * (now - self.last_sample):  # ≥ 5 % of one core: busy
                        self.last_busy = now
                self.last_cpu, self.last_sample = cpu, now
            busy = now - self.last_busy < sample_every * 2
            if r is None:
                if now - last_scan >= 1:
                    last_scan = now
                    self.find_run()
                elif not self.ran_any and now - self.opened > startup and not busy and \
                        window_responding(self.pids()) is False:  # frozen before any task was picked
                    self.hung(Run(self.folder / "-", self.bot, "Bot start", "", self.mode, self.opened))
                    return
                continue
            self.watch_run(r, now, busy, hang, long_after, report_every, sample_every)
            if self.proc.poll() is not None or self.run is None and self.state == "stopped":
                return
        time.sleep(0.3)  # let the last write land
        if self.run:  # the bot ended in the middle of a task: a crash
            code = self.proc.returncode
            self.end_run(self.run, code if code else -1, False)
        glog.info("%s closed", self.key)

    def find_run(self) -> None:
        """A new log file under the bot's folder, written by THIS window, is a new task run (FR-29)."""
        pattern = str(self.prof.get("log_glob") or DEFAULT_PROFILE["log_glob"])
        for f in sorted(self.folder.glob(pattern), key=lambda x: x.stat().st_mtime):
            try:
                if f.stat().st_mtime < self.opened - 2 or not self.s.claim(f, self):
                    continue
            except OSError:
                continue
            text = read_log(f)
            bot, task, version = run_header(text, self.prof)
            if not task:
                task = f.parent.name if f.parent != self.folder else "Unknown task"  # the log's folder names the task
            r = Run(f, bot or self.bot, task, version or str(common.read_json(self.folder / "bot.json", {}).get("version", "")),
                    self.mode, f.stat().st_mtime if f.stat().st_mtime > self.opened else time.time())
            self.start_run(r)
            return

    def start_run(self, r: Run) -> None:
        # FR-30 / FR-23: the run of a task the user was asked to rerun, or that has an open failure, is its rerun
        r.parent = self.s.pending.pop((r.bot, r.task), None)
        if r.parent is None:
            mine = next((x for x in (self.box.get(f"incidents/users/{self.user}/open.json") or {}).get("tasks", [])
                         if x.get("bot") == r.bot and x.get("task") == r.task), None)
            if mine:
                r.parent, r.trigger = mine.get("run_id"), "next_run"
        self.run, self.ran_any = r, True
        common.note_run({"run_id": r.id, "user": self.user, "bot": r.bot, "task": r.task, "result": "running",
                         "guard": True, "mode": self.mode})
        glog.info("%s: task %s started, run %s%s", self.key, r.task, r.id[:8],
                  f" (rerun of {r.parent[:8]})" if r.parent else "")
        self.set_state("running")
        self.report(r, "started", 0, True)

    def watch_run(self, r: Run, now: float, busy: bool, hang: float, long_after: float, report_every: float,
                  sample_every: float) -> None:
        length = r.path.stat().st_size if r.path.exists() else 0
        if length > r.size:
            r.size, r.last_grow = length, now
            text = read_log(r.path)
            if COMPLETED.search(text) or CANCELLED.search(text):  # the run's own end line: back at the task list
                self.end_run(r, None, False, text)
                return
            r.error_seen = r.error_seen or any(ERROR_LINE.search(x) for x in text.splitlines())
        silent = now - r.last_grow
        settle = float(self.prof.get("error_settle_seconds", 15))
        if r.error_seen and silent >= settle and not busy:  # error, then the bot went back to its task list
            self.end_run(r, None, False)
            return
        if r.long_since is None and busy and silent >= long_after:
            r.long_since = now  # a long run: report it, never stop it
            self.set_state("long run – busy, Genie support can see it")
        was = r.waiting
        if busy or silent < min(hang, 60):
            r.waiting = False
        elif now - r.last_wait_check >= sample_every:  # FR-28: checked at most once per CPU sample
            r.last_wait_check = now
            r.waiting = self.waiting_for_user(r)
        if r.waiting != was:
            self.set_state("waiting for the user's input" if r.waiting else "running")
            r.last_report = 0.0  # tell Genie Pulse straight away
        if now - r.last_report >= report_every:  # FR-26: every run reports every few minutes while it runs
            r.last_report = now
            phase = "waiting" if r.waiting else ("long_run" if busy else "quiet") if r.long_since is not None else "running"
            self.report(r, phase, silent, busy)
            r.cpu_since_report = 0.0
        idle_for = now - max(r.last_grow, self.last_busy)
        if silent > hang and idle_for > hang and not r.waiting:  # silent AND idle AND not answering: really hung
            self.hung(r)

    def waiting_for_user(self, r: Run) -> bool:
        """A form is open: the window still answers Windows, or the bot's last line says it waits (FR-28)."""
        responding = window_responding(self.pids())
        if responding is not None:
            return responding
        tail = read_log(r.path).rstrip().splitlines()[-1:]
        return bool(tail and WAITING.search(tail[0]))

    def hung(self, r: Run) -> None:
        self.run = r
        self.set_state("stopped responding – stopped by GenieGuard")
        glog.info("%s: %s hung – stopping the bot", self.key, r.task)
        kill_tree(self.proc)
        self.end_run(r, None, True)
        self.state = "stopped"

    def end_run(self, r: Run, code: int | None, hung: bool, text: str | None = None) -> None:
        """The run is over; the bot is (usually) back at its task list. Report it and, on a failure, hand it over
        in its own thread – the window keeps being watched for the next task."""
        self.run = None
        text = read_log(r.path) if text is None else text
        failure = classify(code, hung, text)
        end = (("hung" if hung else "failed") if failure else "cancelled" if CANCELLED.search(text)
               else "partial" if re.search(r"Partially Completed", text, re.I) else "completed")
        glog.info("%s: %s ended (%s), run %s", self.key, r.task, failure or end, r.id[:8])
        self.state = "at its task list"
        self.ui.status(self.key, f"{r.task} – {'failed – checking with Genie support' if failure else end}; "
                                 "back at its task list" if not hung else f"{r.task} – stopped (hung)")
        self.s.changed()
        threading.Thread(target=self.s.after_run, args=(self, r, failure, end, code, text), daemon=True,
                         name=f"after {r.id[:8]}").start()

    def report(self, r: Run, phase: str, silent: float, busy: bool, log: str | None = None) -> None:
        """FR-26: incidents/watch/<run_id>.json, rewritten at each report – L2 sees it on the Run monitor; the user is
        not contacted. A report that can't be sent is skipped (the next one replaces it); it never stops the watch."""
        now = time.time()
        log = read_log(r.path) if log is None else log
        try:
            self.box.put_json(f"incidents/watch/{r.id}.json", {
                "parent_run_id": r.parent or "",
                "schema": 1, "run_id": r.id, "bot": r.bot, "task": r.task, "bot_version": r.version,
                "user_id": self.user, "machine": self.machine, "mode": r.mode, "started_at": iso(r.started),
                "utc_offset": datetime.now().astimezone().isoformat()[-6:], "updated_at": iso(now), "phase": phase,
                "minutes_running": round((now - r.started) / 60, 1), "silent_minutes": round(silent / 60, 1),
                "busy": busy, "cpu_seconds_recent": round(r.cpu_since_report, 1),
                "lines": len([x for x in log.splitlines() if x.strip()]), "last_step": last_step(log),
                "progress": progress(log), "processes": self.names})
        except Exception as e:  # noqa: BLE001
            glog.warning("report %s for %s not sent: %s", phase, r.id[:8], e)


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
        self.idle = tk.Label(self.lines, text="Waiting for a bot to open…", anchor="w", width=48, font=("Segoe UI", 9))
        self.idle.pack(fill="x")
        self.answer_wins: dict[str, AnswerWindow] = {}  # ONE window per failed run: checking → answer → following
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
            row.config(text=f"{key}: {text}", fg="#a4262c" if "failed" in text or "stopped" in text else
                       "#9a6700" if "long run" in text else "#1b1b1b")
            self._place()
        self.calls.put(go)

    def gone(self, key: str) -> None:
        """The bot window was closed: its line goes."""
        self.state.pop(key, None)

        def go():
            row = self.rows.pop(key, None)
            if row is not None:
                row.destroy()
            if not self.rows:
                self.idle.pack(fill="x")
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

    def _window(self, run_id: str, task: str) -> AnswerWindow:
        w = self.answer_wins.get(run_id)
        if w is None or not w.w.winfo_exists():
            offset = 30 * (self.windows % 6)  # several failures at once: cascade them, never on top of each other
            self.windows += 1
            w = self.answer_wins[run_id] = AnswerWindow(self.root, self.box, run_id, task, offset,
                                                        lambda: self.answer_wins.pop(run_id, None))
        return w

    def checking(self, run_id: str, task: str, on: bool) -> None:
        """The failure's window opens straight away in 'Checking what happened…'; the answer replaces it in place."""
        if on:
            self.calls.put(lambda: self._window(run_id, task).show_checking())

    def end_checking(self, run_id: str, task: str, text: str) -> None:
        """No answer to show (none yet, or shadow mode): the same window says so and offers Close."""
        self.calls.put(lambda: self._window(run_id, task).show_note(text))

    def ask_run_anyway(self, text: str) -> bool:
        return bool(self._call(lambda: messagebox.askyesno("GenieGuard", text, parent=self.root)))

    def show_answer(self, run_id: str, task: str, answer: dict | None, following: bool) -> str:
        """Blocks the task's thread until the user picks: rerun | ticket | add_me | access | close. Uses the run's one
        window: after Raise ticket / Request access it stays open and follows the ticket (following=True)."""
        done, pick = threading.Event(), {"v": "close"}
        self.calls.put(lambda: self._window(run_id, task).ask(answer, following,
                                                              lambda c: (pick.update(v=c), done.set())))
        done.wait()
        return pick["v"]


class AnswerWindow:
    """One window per failed run (UX-2): always on top. Shows 'Checking what happened…' while Genie Pulse diagnoses,
    then the answer in the same window; after Raise ticket / Request access it stays and follows the ticket.
    Re-reads incidents/status/<run_id>.json every 5 s while it shows an answer (FR-20, FR-21). The answer text can be
    selected and copied (Copy text)."""

    def __init__(self, root: tk.Tk, box: Mailbox, run_id: str, task: str, offset: int, closed):
        self.box, self.run_id, self.task, self.closed = box, run_id, task, closed
        self.following, self.done = False, None
        self.w = tk.Toplevel(root)
        self.w.title(f"GenieGuard – {task}")
        self.w.attributes("-topmost", True)
        self.w.geometry(f"580x480+{120 + offset}+{80 + offset}")
        self.w.minsize(420, 300)
        self.w.protocol("WM_DELETE_WINDOW", self._close_button)
        self.buttons = tk.Frame(self.w, padx=12, pady=10)
        self.buttons.pack(fill="x", side="bottom")
        frame = tk.Frame(self.w)
        frame.pack(fill="both", expand=True)
        bar = tk.Scrollbar(frame)
        bar.pack(side="right", fill="y")
        self.t = tk.Text(frame, wrap="word", padx=18, pady=14, relief="flat", font=("Segoe UI", 10), cursor="arrow",
                         yscrollcommand=bar.set, highlightthickness=0, spacing3=6)
        self.t.pack(side="left", fill="both", expand=True)
        bar.config(command=self.t.yview)
        for tag, opts in {"title": {"font": ("Segoe UI", 13, "bold")}, "bold": {"font": ("Segoe UI", 10, "bold")},
                          "muted": {"foreground": "#616161", "font": ("Segoe UI", 9)},
                          "info": {"foreground": "#005a9e", "font": ("Segoe UI", 10, "bold")}}.items():
            self.t.tag_configure(tag, **opts)
        # read-only, but text can still be selected and copied (Ctrl+C, right-click → Copy)
        self.t.bind("<Key>", lambda e: None if (e.state & 4 and e.keysym.lower() in ("c", "a")) else "break")
        self.t.bind("<Control-a>", lambda e: (self.t.tag_add("sel", "1.0", "end-1c"), "break")[1])
        menu = tk.Menu(self.w, tearoff=0)
        menu.add_command(label="Copy", command=lambda: self.t.event_generate("<<Copy>>"))
        menu.add_command(label="Copy all", command=self.copy_all)
        self.t.bind("<Button-3>", lambda e: menu.tk_popup(e.x_root, e.y_root))
        self.mode, self.shown, self.fresh, self.last = "", "", None, None
        self.polling = False
        self.w.lift()
        self.w.focus_force()

    # ── states ────────────────────────────────────────────────────────────────────────────────────────────────
    def show_checking(self) -> None:
        self.mode = "checking"
        self._write([("Checking what happened…\n", "title"),
                     (f"{self.task} stopped. Genie support is looking at the run – this takes a few seconds. "
                      "The answer appears in this window.\n", "")])
        self._buttons([])
        self._dots(0)

    def _dots(self, n: int) -> None:
        if self.mode == "checking" and self.w.winfo_exists():
            self.w.title(f"GenieGuard – {self.task} – checking{'.' * (n % 4)}")
            self.w.after(500, self._dots, n + 1)

    def show_note(self, text: str) -> None:
        self.mode = "note"
        self.w.title(f"GenieGuard – {self.task}")
        self._write([(text + "\n", "")])
        self._buttons([("Close", "close", False)])

    def ask(self, answer: dict | None, following: bool, done) -> None:
        """Show the answer (or keep the current one when following) and wait for a button."""
        self.mode, self.done, self.following = "answer", done, following
        self.w.title(f"GenieGuard – {self.task}")
        self.shown = ""
        if answer or self.fresh or self.last:
            self.render(answer or self.fresh or self.last)
        if not self.polling:
            self.polling = True
            self.w.after(500, self.reload)
        self.w.deiconify()
        self.w.lift()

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
        if self.fresh and self.mode == "answer" and self.w.winfo_exists():
            self.render(self.fresh)

    # ── buttons ───────────────────────────────────────────────────────────────────────────────────────────────
    def _close_button(self) -> None:
        if self.mode == "checking":  # the run is still being diagnosed: hide it, the answer brings it back
            self.w.iconify()
            return
        self.pick("close")

    def pick(self, choice: str) -> None:
        cb, self.done = self.done, None
        if choice in ("ticket", "add_me", "access") and cb is not None:
            self.following, self.shown = True, ""  # the same window follows the ticket / access request
            self.render(self.fresh or self.last or {})
            cb(choice)
            return
        self.w.destroy()
        self.closed()
        if cb is not None:
            cb(choice)

    def copy_all(self) -> None:
        self.w.clipboard_clear()
        self.w.clipboard_append(self.t.get("1.0", "end-1c").strip())
        self.copied.config(text="Copied") if getattr(self, "copied", None) else None

    def _buttons(self, items: list[tuple[str, str, bool]]) -> None:
        for b in self.buttons.winfo_children():
            b.destroy()
        if self.mode != "checking":
            tk.Button(self.buttons, text="Copy text", padx=10, pady=4, command=self.copy_all).pack(side="left")
            self.copied = tk.Label(self.buttons, text="", fg="#107c10", bg=self.buttons["bg"])
            self.copied.pack(side="left", padx=6)
        for label, choice, primary in items:
            tk.Button(self.buttons, text=label, padx=12, pady=4, command=lambda c=choice: self.pick(c),
                      bg="#0f6cbd" if primary else None, fg="white" if primary else None).pack(side="right", padx=4)

    def _write(self, parts: list[tuple[str, str]]) -> None:
        self.t.delete("1.0", "end")
        for text, tag in parts:
            self.t.insert("end", text, tag or ())
        self.t.yview_moveto(0)

    def render(self, a: dict) -> None:
        sig = json.dumps(a, sort_keys=True) + str(self.following)
        if sig == self.shown:
            return
        self.shown, self.last = sig, a
        fix = a.get("state") == "FIX_READY"
        bg = "#e8f5e9" if fix else "#ffffff"
        for w in (self.w, self.t, self.buttons):
            w.config(bg=bg)
        parts: list[tuple[str, str]] = [
            (("A fix is ready – please run the task again" if fix else a.get("title", "")) + "\n", "title")]
        if a.get("ai_generated"):
            parts.append(("AI suggestion – not verified\n", "muted"))
        if a.get("message"):
            parts.append((a["message"] + "\n", ""))
        steps = a.get("user_steps") or []
        if steps:
            parts.append(("What to do\n", "bold"))
            parts += [(f"{i}. {x}\n", "") for i, x in enumerate(steps, 1)]
        if a.get("owner"):
            parts.append((f"Who fixes this: {a['owner']}\n", "muted"))
        t = a.get("ticket") or {}
        acc = a.get("access") or {}
        if acc.get("message"):  # Request access was clicked (here or in an earlier run of the same task)
            parts.append((acc["message"] + "\n", "info"))
        elif acc and self.following:
            parts.append(("Access requested – the Genie team gets the request. You will get an email when it is "
                          "done.\n", "muted"))
        elif t.get("message") and not acc:
            parts.append((t["message"] + "\n", "info"))
        elif self.following:
            parts.append(("Ticket requested – the ticket number appears here when Genie support has it.\n", "muted"))
        parts.append((f"\nReference: {self.run_id[:8]}\n", "muted"))
        self._write(parts)
        items: list[tuple[str, str, bool]] = [("Close", "close", False)]
        if not self.following:
            if acc:  # missing access: the user asks the Genie team for it – never a support ticket
                if acc.get("can_request"):
                    items.append(("Request access", "access", True))
            else:
                if t.get("action") == "add_me" and t.get("key"):
                    items.append((f"Add me to {t['key']}", "add_me", False))
                elif t.get("recommended") and not t.get("key") and t.get("state") != "already_on":
                    items.append(("Raise ticket", "ticket", False))
                if (a.get("rerun") or {}).get("allowed") or fix:
                    items.append(("Run the task again" if fix else "Rerun", "rerun", True))
        self._buttons(items)


class Session:
    """FR-27: one GenieGuard per signed-in user. Picks up the wrapper's 'open bot' requests and watches each bot window
    in its own thread; tells the wrapper (running.json) and Genie Pulse (the Bots open strip) what is open."""

    def __init__(self, ui: Ui, box: Mailbox, a: argparse.Namespace):
        self.ui, self.box, self.a = ui, box, a
        self.dir = common.guard_dir(a.user)
        (self.dir / "requests").mkdir(parents=True, exist_ok=True)
        self.watches: list[BotWatch] = []
        self.claimed: set[str] = set()
        self.pending: dict[tuple[str, str], str] = {}  # (bot, task) → the failed run the user was asked to rerun
        self.told: set[tuple] = set()  # open failures already shown in this session
        self.lock = threading.RLock()
        self.last_busy = time.time()
        self.dirty, self.last_sent = True, 0.0
        self.wrapper_busy = 0  # wrapper failures being reported – GenieGuard stays open meanwhile
        self.wseen: dict[str, str] = common.read_json(self.dir / "wrapper_seen.json", {})

    def changed(self) -> None:
        self.dirty = True

    def loop(self) -> None:
        """Never ends on an error (one bad file or a busy file on Windows must not stop new bots being picked up)."""
        while True:
            try:
                if self.tick():
                    return
            except Exception:  # noqa: BLE001
                glog.exception("session loop")
            time.sleep(1)

    def open_bots(self) -> list[dict]:
        with self.lock:
            return [{"window": w.window, "bot": w.bot, "task": w.run.task if w.run else "", "state": w.state,
                     "since": w.opened, "mode": w.mode} for w in self.watches]

    def tick(self) -> bool:
        """One pass; True when GenieGuard should close: signed out, or no bot open for idle_minutes (default 1)."""
        common.write_json(self.dir / "alive.json", {"at": time.time(), "pid": os.getpid()})
        for req in sorted((self.dir / "requests").glob("*.json")):
            doc = common.read_json(req, None)
            try:
                req.unlink(missing_ok=True)
            except PermissionError:
                continue  # the wrapper is still writing it: next pass
            if doc:
                self.start(doc)
        self.scan_wrapper()
        bots = self.open_bots()
        common.write_json(self.dir / "running.json", {"runs": bots})
        if self.dirty or time.time() - self.last_sent > 120:
            self.send_sessions(bots)
        with self.lock:
            if self.watches or self.wrapper_busy:
                self.last_busy = time.time()
            idle = not self.watches and time.time() - self.last_busy > self.a.idle_minutes * 60
        stop = self.dir / "stop"
        if stop.exists() or idle:
            glog.info("closing: %s", "signed out" if stop.exists() else "no bot open")
            self.send_sessions([])
            stop.unlink(missing_ok=True)
            (self.dir / "alive.json").unlink(missing_ok=True)
            (self.dir / "running.json").unlink(missing_ok=True)
            self.ui.calls.put(self.ui.root.destroy)
            return True
        return False

    # ── FR-33: the wrapper's own log (C:\\GenieWrapper_<ENV>\\<bot>_<date time>.txt) ─────────────────────
    def scan_wrapper(self) -> None:
        """New wrapper logs of THIS user with an [ERROR] (e.g. the bot download refused) are reported like a failed
        run – once per file. Files from the last 10 minutes count, so a failure written just before GenieGuard
        started is not missed (the wrapper starts GenieGuard)."""
        now = time.time()
        for d in common.wrapper_dirs():
            for f in d.glob("*.txt"):
                k = str(f)
                if k in self.wseen:
                    continue
                try:
                    st = f.stat()
                    if now - st.st_mtime > WRAPPER_LOOKBACK:
                        continue
                    head = f.read_text("utf-8", errors="replace")[:MAX_LOG]
                except OSError:
                    continue
                if f"Logged in user : {self.a.user};" not in head:
                    continue  # another user of this PC – their own GenieGuard reports it
                if "[ERROR]" not in head:
                    continue  # still running or fine – looked at again next pass
                self.wseen[k] = "reported"
                common.write_json(self.dir / "wrapper_seen.json",
                                  {p: v for p, v in self.wseen.items() if Path(p).exists()})
                with self.lock:
                    self.wrapper_busy += 1
                threading.Thread(target=self.wrapper_failed, args=(f, head, st.st_mtime), daemon=True,
                                 name=f"wrapper {f.name}").start()

    def wrapper_failed(self, f: Path, text: str, mtime: float) -> None:
        try:
            m = re.search(r"Bot selected : (.+?);", text)
            v = re.search(r"Version : Ver\. (.+?);", text)
            bot = m.group(1).strip() if m else f.stem.split("_")[0]
            r = Run(f, bot, "", v.group(1) if v else "", "attended", min(mtime, time.time()))
            common.note_run({"run_id": r.id, "user": self.a.user, "bot": bot, "task": "(wrapper)", "result": "failed",
                             "guard": True})
            self.upload_and_answer(r, platform.node() or "TEST-PC", "WRAPPER", None, text)
        except Exception:  # noqa: BLE001
            glog.exception("wrapper log %s", f.name)
        finally:
            with self.lock:
                self.wrapper_busy -= 1

    def send_sessions(self, bots: list[dict]) -> None:
        """incidents/sessions/<user>.json – the bots this user has open right now, for L2's 'Bots open' strip."""
        self.dirty, self.last_sent = False, time.time()
        try:
            self.box.put_json(f"incidents/sessions/{self.a.user}.json", {
                "user_id": self.a.user, "updated_at": iso(time.time()), "machine": platform.node() or "TEST-PC",
                "bots": [{**b, "since": iso(b["since"])} for b in bots]})
        except Exception as e:  # noqa: BLE001 – the strip is nice to have; it never affects the bots
            glog.warning("sessions not sent: %s", e)

    def claim(self, path: Path, w: BotWatch) -> bool:
        """A new log file belongs to exactly one bot window: the one that has it open, else the only free window of
        that bot (no task running), else the free window that used the CPU most just now."""
        k = str(path)
        with self.lock:
            if k in self.claimed:
                return False
            peers = [x for x in self.watches if x.folder == w.folder and x.proc and x.proc.poll() is None]
            owner = log_owner(path, {p for x in peers for p in x.pids()})
            if owner is not None:
                if owner not in w.pids():
                    return False
            else:
                free = [x for x in peers if x.run is None]
                if w not in free or w is not max(free, key=lambda x: (x.recent_cpu, -x.opened)):
                    return False
            self.claimed.add(k)
            return True

    def start(self, doc: dict) -> None:
        bot = str(doc.get("bot", ""))
        with self.lock:
            n = 1 + max((x.window for x in self.watches if x.bot == bot), default=0)
            w = BotWatch(self, bot, Path(doc["bot_dir"]), doc.get("mode", "attended"), n)
            self.watches.append(w)

        def work():
            try:
                if w.open():
                    w.watch()
            except common.PulseError as e:
                self.ui.status(w.key, "could not reach Genie Pulse")
                self.ui.toast(f"GenieGuard could not reach Genie Pulse:\n{e}")
            except Exception as e:  # noqa: BLE001 – one bot's problem never stops the others
                glog.exception("bot %s", w.key)
                self.ui.status(w.key, f"GenieGuard error: {type(e).__name__}")
            finally:
                with self.lock:
                    self.watches.remove(w)
                self.ui.gone(w.key)
                self.changed()
        threading.Thread(target=work, daemon=True, name=w.key).start()

    # ── after a run: report, rerun result, upload, answer ─────────────────────────────────────────
    def after_run(self, w: BotWatch, r: Run, failure: str | None, end: str, code: int | None, text: str) -> None:
        try:
            self._after_run(w, r, failure, end, code, text)
        except Exception:  # noqa: BLE001
            glog.exception("after run %s", r.id[:8])

    def _after_run(self, w: BotWatch, r: Run, failure: str | None, end: str, code: int | None, text: str) -> None:
        w.report(r, end, 0, False, text)  # FR-26: every run's end, for the Run monitor
        if r.parent and end != "cancelled":  # FR-12: report this run against the FAILED run (a cancel proves nothing)
            self.box.put_json(f"incidents/outcome/{r.parent}.json", {
                "run_id": r.parent, "result": "failed" if failure else "success", "rerun_run_id": r.id,
                "trigger": r.trigger, "exit_code": code})
        common.note_run({"run_id": r.id, "result": failure or {"cancelled": "cancelled", "partial": "partially completed"}.get(end, "completed"),
                         "counted_as_rerun": bool(r.parent)})
        if failure is None:
            return
        self.upload_and_answer(r, w.machine, failure, code, text)

    def upload_and_answer(self, r: Run, machine: str, failure: str, code: int | None, text: str) -> None:
        """Upload a failure and show Genie Pulse's answer – for a task run, or for the wrapper itself (task empty)."""
        title = f"{r.bot} · {r.task}" if r.task else f"{r.bot} · Genie wrapper"
        # FR-6..FR-8: log.txt FIRST, then meta.json (its arrival tells Genie Pulse the upload is complete)
        self.box.put(f"incidents/incoming/{r.id}/log.txt", text.encode("utf-8")[-MAX_LOG:])
        off = datetime.now().astimezone().strftime("%z")
        self.box.put_json(f"incidents/incoming/{r.id}/meta.json", {
            "run_id": r.id, "parent_run_id": r.parent, "bot": r.bot, "task": r.task, "bot_version": r.version,
            "user_id": self.a.user, "machine": machine, "mode": r.mode, "failure_type": failure, "exit_code": code,
            "last_step": last_step(text), "write_step_reached": "Saving to ICON" in text or "Creating ICON record" in text,
            "started_at": iso(r.started), "ended_at": iso(time.time()), "utc_offset": off[:3] + ":" + off[3:]})
        # FR-9: wait for the answer and show it
        attended = r.mode == "attended"
        if attended:
            self.ui.checking(r.id, title, True)
        answer = w_answer = self.wait_answer(r.id)
        if answer:
            common.note_run({"run_id": r.id, "answer": answer.get("title", "")})
        if answer is None:
            msg = "No answer from Genie support yet – your failure is recorded and they can see it."
            self.ui.end_checking(r.id, title, msg) if attended else self.ui.toast(msg)
            return
        if r.mode == "unattended":  # FR-16: no window; a ticket is raised automatically when the answer says so
            t = answer.get("ticket") or {}
            if t.get("auto_submit") and not t.get("key"):
                self.box.put_json(f"incidents/submitted/{r.id}.json",
                                  {"run_id": r.id, "user_id": self.a.user, "comments": "Overnight run", "urgency": "normal"})
            return
        if answer.get("shadow"):
            msg = "Genie support has your failure (shadow mode – no answer is shown yet)."
            self.ui.end_checking(r.id, title, msg) if attended else self.ui.toast(msg)
            return
        choice = self.ui.show_answer(r.id, title, w_answer, following=False)
        if choice == "rerun":  # FR-30: the user picks the task again – relaunch the wrapper; the next run is linked
            self.ask_rerun(r)
        elif choice in ("ticket", "add_me", "access"):  # FR-10 / FR-21 / FR-32 (Request access)
            self.box.put_json(f"incidents/submitted/{r.id}.json",
                              {"run_id": r.id, "user_id": self.a.user, "comments": "", "urgency": "normal"})
            self.ui.show_answer(r.id, title, None, following=True)
        else:  # FR-12: the user did not rerun (the failure stays open; a later run of the task still counts)
            self.box.put_json(f"incidents/outcome/{r.id}.json",
                              {"run_id": r.id, "result": "not_rerun", "rerun_run_id": None, "trigger": "user",
                               "exit_code": None})

    def ask_rerun(self, r: Run) -> None:
        """The task is chosen inside the bot, so GenieGuard can't start it: it relaunches the wrapper with a note
        ('open the bot and pick the task again') and treats the user's next run of that task as the rerun."""
        with self.lock:
            self.pending[(r.bot, r.task)] = r.id
        common.write_json(common.rerun_note(self.a.user), {"bot": r.bot, "task": r.task, "run_id": r.id,
                                                           "at": time.time()})
        if time.time() - float(common.read_json(self.dir / "wrapper.json", {}).get("at", 0)) > 6:
            py = Path(sys.executable)
            pyw = py.with_name("pythonw.exe") if WIN and py.with_name("pythonw.exe").exists() else py
            subprocess.Popen([str(pyw), str(common.HERE / "wrapper.py"), "--user", self.a.user],  # noqa: S603
                             cwd=common.HERE, env=os.environ.copy())
        glog.info("rerun of %s · %s asked – wrapper relaunched", r.bot, r.task)

    def wait_answer(self, run_id: str) -> dict | None:
        until = time.time() + 120
        while time.time() < until:
            doc = self.box.get(f"incidents/status/{run_id}.json")
            if doc:
                return doc
            time.sleep(3)
        return None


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
