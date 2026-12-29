"""Shared bits of the Genie Bot PC simulator: folders, the test-control settings, the log format, Genie Pulse calls.

Everything the simulator writes on the PC lives under one folder (%LOCALAPPDATA%\\GenieSim on Windows, ~/GenieSim elsewhere,
or GENIE_SIM_ROOT). Nothing here holds S3 keys: files go to Genie Pulse with the short-lived simulator key.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

# The user's own profile (no admin rights, nothing outside it): %LOCALAPPDATA%\GenieSim on Windows
ROOT = Path(os.environ.get("GENIE_SIM_ROOT") or (
    Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "GenieSim" if sys.platform == "win32"
    else Path.home() / "GenieSim"))
KEY_FILE = ROOT / ".simkey"  # the 12-hour test key – encrypted for this Windows user (DPAPI); deleted on Sign out
HERE = Path(__file__).resolve().parent
USER_RE = re.compile(r"^452\d{4}$")  # test users only – never a real person's number

# ── scenarios: what the next run of a task will run into (set in Test controls, kept until changed) ──
# The bot reads its scenario at the start of each run; the user only sees what a real user would see.
SCENARIOS: dict[str, dict] = {
    "clean": {"title": "Clean run", "group": "Works",
              "does": "Completes normally.",
              "expect": "Nothing to answer. If the user had an open failure of this task, this run counts as its rerun."},
    "file_in_use": {"title": "Input file in use (Excel)", "group": "User can fix it",
                    "does": "Fails opening its input: IOException – the file is being used by another process.",
                    "expect": "Answer: close the file and rerun. A clean rerun resolves the incident."},
    "file_missing": {"title": "Input file missing", "group": "User can fix it",
                     "does": "Fails at the start: FileNotFoundException for the input file.",
                     "expect": "Answer: put the input file back and rerun."},
    "api_503": {"title": "Pricing API returns 503", "group": "A system is down",
                "does": "Fails calling the Pricing API: WebException (503) Server Unavailable.",
                "expect": "Outage answer – nothing wrong with the PC. Several users: one outage, one ticket."},
    "api_timeout": {"title": "Pricing API does not answer", "group": "A system is down",
                    "does": "Waits 30 s at the Pricing API call (window not responding), then TimeoutException.",
                    "expect": "Outage answer."},
    "api_refused": {"title": "Pricing API unreachable", "group": "A system is down",
                    "does": "Fails calling the Pricing API: Unable to connect to the remote server.",
                    "expect": "Outage answer."},
    "icon_down": {"title": "ICON not responding", "group": "A system is down",
                  "does": "Fails at the ICON login: ICON is not responding.",
                  "expect": "One user: a normal answer. Two or more users within 30 min: an ICON outage."},
    "bad_rows": {"title": "Bad input rows", "group": "Data problems",
                 "does": "Skips 3 rows with [WARNING] [DATA] lines and ends Partially Completed.",
                 "expect": "Not a failure – no window. L2 sees the data warnings after the BOT_LOG scan."},
    "wrong_selection": {"title": "Nothing for the selection", "group": "User can fix it",
                        "does": "Form / file tasks: whatever the user picks, the bot finds no records for it "
                                "(e.g. no trades for the selected fund on that date) and stops.",
                        "expect": "Answer: check the selection (fund, date, file) and run again."},
    "defect": {"title": "Bot defect", "group": "The bot needs a fix",
               "does": "NullReferenceException while creating the 3rd ICON record.",
               "expect": "Bot defect answer, Raise ticket. Other users with the same defect: Add me to the ticket."},
    "unknown": {"title": "Unknown error", "group": "The bot needs a fix",
                "does": "An exception no rule knows (a workflow state the bot does not expect).",
                "expect": "Answered by the knowledge base or the AI; L2 reviews it."},
    "long_run": {"title": "Large file (long run)", "group": "Slow or stuck",
                 "does": "20,000 rows of real CPU work with no new log line (about an hour); window not responding.",
                 "expect": "Long run under Incidents → Long runs, a report every 5 min, then Finished. Never stopped."},
    "frozen": {"title": "Frozen bot", "group": "Slow or stuck",
               "does": "The window freezes at the chosen step: no CPU, no new log line.",
               "expect": "After the hang limit (30 min idle) GenieGuard stops it and uploads a HANG."},
}
FREEZE_STEPS = {"form": "Reading the selections", "login": "Logging in to ICON", "pricing": "Calling Pricing API", "icon": "Creating ICON records"}
ARMED = "scenarios.json"


def armed() -> list[dict]:
    """[{user, task, scenario, step}] – user / task "*" means all. Kept until changed."""
    return read_json(ROOT / ARMED, {}).get("armed", [])


def save_armed(rows: list[dict]) -> None:
    write_json(ROOT / ARMED, {"armed": rows})


def arm(user: str, task: str, scenario: str, step: str = "") -> None:
    rows = [r for r in armed() if not (r["user"] == user and r["task"] == task)]
    if scenario != "clean" or user != "*" or task != "*":
        rows.append({"user": user, "task": task, "scenario": scenario, "step": step})
    save_armed(rows)


def scenario_for(user: str, bot: str, task: str) -> dict:
    """The most specific armed scenario: this user + task, this user, this task, everyone."""
    label = f"{bot} · {task}"
    for u, t in ((user, label), (user, "*"), ("*", label), ("*", "*")):
        for r in armed():
            if r["user"] == u and r["task"] == t:
                return r
    return {"user": "*", "task": "*", "scenario": "clean", "step": ""}


# ── what happened on this PC (written by GenieGuard and the bot; shown in Test controls) ───────────
def note_run(entry: dict) -> None:
    p = ROOT / "runs.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), **entry}) + "\n")


def recent_runs(n: int = 12) -> list[dict]:
    try:
        lines = (ROOT / "runs.jsonl").read_text("utf-8").splitlines()[-200:]
    except OSError:
        return []
    out: dict[str, dict] = {}
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        out[e.get("run_id", line)] = {**out.get(e.get("run_id", line), {}), **e}
    return sorted(out.values(), key=lambda e: e.get("at", ""), reverse=True)[:n]


# ── one GenieGuard per signed-in user: the wrapper hands it tasks through a folder ──────────────────
def guard_dir(user: str) -> Path:
    return ROOT / user / "GenieGuard"


def guard_alive(user: str) -> bool:
    import time

    beat = read_json(guard_dir(user) / "alive.json", {})
    return time.time() - float(beat.get("at", 0)) < 6


def guard_running(user: str) -> list[dict]:
    """The tasks GenieGuard is watching right now: [{bot, task, state, since}]."""
    return read_json(guard_dir(user) / "running.json", {}).get("runs", []) if guard_alive(user) else []


def read_json(p: Path, default):
    try:
        return json.loads(p.read_text("utf-8"))
    except (OSError, ValueError):
        return default


def write_json(p: Path, data) -> None:
    """Write via a unique temp file and replace. On Windows a replace fails while another program has the file open
    (the Genie Bot window reads these files every 2 s) – retry instead of failing."""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.part")
    tmp.write_text(json.dumps(data, indent=1), "utf-8")
    for i in range(20):
        try:
            tmp.replace(p)
            return
        except PermissionError:
            time.sleep(0.05 * (i + 1))
    tmp.unlink(missing_ok=True)
    raise PermissionError(f"{p.name} is in use")


# ── the test key at rest: Windows DPAPI (this user on this PC only), owner-only file elsewhere ─────────
def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt, k32 = ctypes.WinDLL("crypt32"), ctypes.WinDLL("kernel32")
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), Blob()
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):  # 0x1: no UI
        raise OSError("DPAPI failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        k32.LocalFree(out.pbData)


def save_key(key: str) -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        KEY_FILE.write_bytes(_dpapi(key.encode(), True))
    else:
        KEY_FILE.touch(mode=0o600, exist_ok=True)
        KEY_FILE.write_text(key, "utf-8")


def load_key() -> str:
    try:
        raw = KEY_FILE.read_bytes()
        return (_dpapi(raw, False) if sys.platform == "win32" else raw).decode().strip()
    except (OSError, UnicodeDecodeError):
        return ""


def forget_key() -> None:
    KEY_FILE.unlink(missing_ok=True)


def settings() -> dict:
    return {"pulse_url": "http://localhost:8000",
            **read_json(ROOT / "sim.json", {})}


def save_settings(s: dict) -> None:
    write_json(ROOT / "sim.json", s)


def safe(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "_", name).strip() or "_"


def task_dir(user: str, bot: str, task: str) -> Path:
    """Where the bot writes a task's log and input: inside the bot's folder, one sub-folder per task."""
    return bot_dir(user, bot) / safe(task)


def wrapper_dir(env: str) -> Path:
    """The wrapper's own log folder – C:\\GenieWrapper_UAT on a real PC (one per environment, shared by the PC's
    users); in the simulator it sits in the user's profile so no admin rights are needed."""
    return ROOT / f"GenieWrapper_{(env or 'DEV').upper()}"


def wrapper_dirs() -> list[Path]:
    return sorted(p for p in ROOT.glob("GenieWrapper_*") if p.is_dir())


class WrapperLog:
    """One log per bot launch: <bot>_<date time>.txt, written line by line like the bot logs. Never holds the key."""

    def __init__(self, env: str, bot: str, user: str):
        now = datetime.now()
        folder = wrapper_dir(env)
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / f"{safe(bot)}_{now.strftime('%d%b%Y %I.%M.%S_%p')}.txt"
        self.f = self.path.open("a", encoding="utf-8")
        for t in ("Genie Wrapper triggered", "Version : Ver. 2.3.0", f"Logged in user : {user}",
                  f"Environment : {(env or 'DEV').upper()}", f"Bot selected : {bot}"):
            self.line("INFO", t)

    def line(self, level: str, text: str, stack: list[str] | None = None) -> None:
        stamp = datetime.now().strftime("%m/%d/%Y %I:%M:%S %p").lstrip("0")
        self.f.write(f"{stamp}\t[{level}] : {text};\n" + "".join(f"   {s}\n" for s in stack or []))
        self.f.flush()

    def close(self) -> None:
        self.f.close()

    def upload(self, url: str, key: str, bot: str, user: str) -> None:
        """Like the real wrapper: its log goes to the log bucket (Wrapper_logs/<bot>/…; here the simulator's
        Wrapper_logs_SIM/), so Genie Pulse can read it even when GenieGuard is off."""
        try:
            upload_wrapper_log(url, key, bot, user, self.path)
        except Exception as e:  # noqa: BLE001 – the upload never stops the wrapper
            logging.getLogger("wrapper").warning("wrapper log upload failed: %s", type(e).__name__)


def bot_dir(user: str, bot: str) -> Path:
    """Where the wrapper copies a bot's files – C:\\GenieBot\\<bot> on a real PC; under the user's own profile here, so the
    simulator never needs admin rights."""
    return ROOT / user / "Bots" / safe(bot)


def rerun_note(user: str) -> Path:
    """GenieGuard → wrapper: 'run <task> of <bot> again' (Rerun in the answer window relaunches the wrapper)."""
    return guard_dir(user) / "rerun.json"


def stamp(t: datetime) -> str:
    """The bots' Windows timestamp: 12/16/2026 10:12:09 AM."""
    h = t.hour % 12 or 12
    return f"{t.month}/{t.day}/{t.year} {h}:{t:%M:%S} {'AM' if t.hour < 12 else 'PM'}"


def log_name(user: str, t: datetime) -> str:
    return f"{user}_Log_{t:%d%b%Y %I.%M.%S_%p}.txt"


# ── Genie Pulse (the PC simulator door; the key travels in a header, never in a URL) ──────────────
class PulseError(RuntimeError):
    pass


def check_url(url: str) -> str:
    """HTTPS only (the key travels in a header); plain HTTP only to this PC itself (a local Genie Pulse)."""
    u = urllib.parse.urlparse(url.strip())
    local = (u.hostname or "") in ("localhost", "127.0.0.1", "::1")
    if u.scheme != "https" and not (u.scheme == "http" and local):
        raise PulseError("Use the https:// address of Genie Pulse (plain http is allowed only for localhost).")
    if u.username or u.password or not u.hostname:
        raise PulseError("Enter only the Genie Pulse address, e.g. https://genie-pulse-uat.example")
    return url.strip().rstrip("/")


def _req(method: str, path: str, url: str, key: str, body: bytes | None = None, timeout: int = 20):
    url = check_url(url)  # certificates are always verified (Windows certificate store)
    r = urllib.request.Request(url.rstrip("/") + "/api/v1/sim-pc" + path, data=body, method=method,
                               headers={"X-Genie-Sim-Key": key})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as res:  # noqa: S310 – the user's own Genie Pulse address
            return res.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        try:
            detail = json.loads(detail).get("detail", detail)
        except ValueError:
            pass
        raise PulseError(f"Genie Pulse said {e.code}: {detail}") from e
    except (urllib.error.URLError, OSError) as e:
        raise PulseError(f"cannot reach Genie Pulse at {url}: {e}") from e


def hello(url: str, key: str) -> dict:
    return json.loads(_req("GET", "/hello", url, key))


# test users and their task menus (kept in Genie Pulse; any DEV / UAT tester with the key may change them)
def catalog(url: str, key: str) -> dict:
    return json.loads(_req("GET", "/catalog", url, key))


def refresh_catalog(url: str, key: str) -> dict:
    return json.loads(_req("POST", "/catalog/refresh", url, key, b"", timeout=120))


def save_user(url: str, key: str, user: str, name: str, tasks: list[str], denied: list[str] | None = None) -> dict:
    if not USER_RE.match(user):
        raise PulseError("test users are employee numbers 452xxxx")
    body = json.dumps({"name": name, "tasks": tasks, **({"denied": denied} if denied is not None else {})}).encode()
    return json.loads(_req("PUT", f"/users/{user}", url, key, body))


def remove_user(url: str, key: str, user: str) -> None:
    _req("DELETE", f"/users/{user}", url, key)


def upload_wrapper_log(url: str, key: str, bot: str, user: str, path: Path) -> str:
    q = urllib.parse.urlencode({"bot": bot, "user": user, "name": path.name})
    return json.loads(_req("PUT", f"/wrapper-log?{q}", url, key, path.read_bytes()))["key"]


def upload_bot_log(url: str, key: str, bot: str, task: str, user: str, started: datetime, body: bytes) -> str:
    q = urllib.parse.urlencode({"bot": bot, "task": task, "user": user, "started": started.replace(microsecond=0).isoformat()})
    return json.loads(_req("PUT", f"/bot-log?{q}", url, key, body))["key"]


def open_failures(url: str, key: str, user: str) -> dict:
    try:
        return json.loads(_req("GET", f"/object?key=incidents/users/{user}/open.json", url, key) or b"{}")
    except PulseError:
        return {}


# ── the input file the bot reads (a CSV that Excel opens – and locks – like the real input workbook) ─
def write_input(path: Path, kind: str, rows: int = 0) -> int:
    rows = 20000 if kind == "large" else (rows or 12)
    lines = ["ISIN,Issuer,Coupon,Maturity"]
    for i in range(1, rows + 1):
        isin, coupon = f"XS{i:010d}", f"{(i % 7) + 1}.25"
        if kind == "bad" and i in (4, 9):
            isin = ""  # missing ISIN
        if kind == "bad" and i == 7:
            coupon = "n/a"  # not a number
        lines.append(f"{isin},Test Issuer {i},{coupon},2030-06-{(i % 28) + 1:02d}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", "utf-8")
    write_json(path.with_suffix(".kind.json"), {"kind": kind, "rows": rows})
    return rows


def input_kind(path: Path) -> str:
    d = read_json(path.with_suffix(".kind.json"), {})
    return f"{d.get('kind', 'normal')}:{d.get('rows', 12)}"


# ── how a task asks the user for input (simulator only; completely dummy data, never sent to Genie Pulse) ──
# batch: starts straight away · form: drop-downs and fields first · file: pick an input file from a list
TASK_TYPES = {"batch": "Runs straight away", "form": "Asks for selections first (a form)",
              "file": "Asks the user to pick an input file"}
DUMMY = {
    "Fund": ["Sample Fund A", "Sample Fund B", "Sample Bond Fund", "Sample Equity Fund"],
    "Region": ["EMEA", "APAC", "Americas"],
    "Instrument type": ["Bond", "Equity", "Fund unit"],
    "Account": ["ACC-0001", "ACC-0002", "ACC-0003"],
    "Book": ["Book 01", "Book 02"],
}
DUMMY_FILES = ["Sample_Input_01.csv", "Sample_Input_02.csv", "Sample_Input_03.csv"]
PROFILES = "task_profiles.json"


def default_profile(task: str) -> dict:
    """A sensible guess from the task's name; a tester changes it in Test controls → Users & tasks."""
    t = task.lower()
    if any(w in t for w in ("upload", "recon", "import", "load", "match")):
        kind = "file"
    elif any(w in t for w in ("set-up", "setup", "create", "booking", "allocation", "entry", "mf ")):
        kind = "form"
    else:
        kind = "batch"
    return {"type": kind, "rows": 12, "fields": [
        {"name": "Fund", "kind": "choice", "choices": DUMMY["Fund"]},
        {"name": "Trade date", "kind": "date"},
        {"name": "Instrument type", "kind": "choice", "choices": DUMMY["Instrument type"]},
        {"name": "ISIN", "kind": "text", "default": "XS0000000001"}] if kind == "form" else [],
        "files": list(DUMMY_FILES) if kind == "file" else []}


def profiles() -> dict:
    return read_json(ROOT / PROFILES, {})


def task_profile(bot: str, task: str) -> dict:
    p = profiles().get(f"{bot} · {task}")
    return {**default_profile(task), **(p or {})}


def save_profile(bot: str, task: str, profile: dict | None) -> None:
    allp = profiles()
    key = f"{bot} · {task}"
    if profile is None:
        allp.pop(key, None)
    else:
        allp[key] = clean_profile(profile)
    write_json(ROOT / PROFILES, allp)


def clean_profile(p: dict) -> dict:
    """Only the shapes the bot understands; text kept short; no paths (file names only)."""
    kind = p.get("type") if p.get("type") in TASK_TYPES else "batch"
    fields = []
    for f in (p.get("fields") or [])[:8]:
        name = str(f.get("name", "")).strip()[:40]
        if not name:
            continue
        k = f.get("kind") if f.get("kind") in ("choice", "date", "text") else "text"
        fields.append({"name": name, "kind": k,
                       "choices": [str(c).strip()[:40] for c in (f.get("choices") or []) if str(c).strip()][:12] if k == "choice" else [],
                       "default": str(f.get("default", ""))[:40]})
    files = [safe(Path(str(x)).name)[:60] for x in (p.get("files") or []) if str(x).strip()][:10]
    try:
        rows = max(1, min(int(p.get("rows", 12)), 100000))
    except (TypeError, ValueError):
        rows = 12
    return {"type": kind, "fields": fields, "files": files, "rows": rows}


def log_waiting_line() -> bool:
    """FR-28 (optional, not in today's bots): the bot writes 'Waiting for user input' when it shows a form."""
    return bool(settings().get("log_waiting_line", False))
