"""Shared bits of the Genie Bot PC simulator: folders, the test-control settings, the log format, Genie Pulse calls.

Everything the simulator writes on the PC lives under one folder (%LOCALAPPDATA%\\GenieSim on Windows, ~/GenieSim elsewhere,
or GENIE_SIM_ROOT). Nothing here holds S3 keys: files go to Genie Pulse with the short-lived simulator key.
"""

from __future__ import annotations

import json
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
FREEZE_STEPS = {"login": "Logging in to ICON", "pricing": "Calling Pricing API", "icon": "Creating ICON records"}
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
    return ROOT / user / "Tasks" / safe(bot) / safe(task)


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


def upload_bot_log(url: str, key: str, bot: str, task: str, user: str, started: datetime, body: bytes) -> str:
    q = urllib.parse.urlencode({"bot": bot, "task": task, "user": user, "started": started.replace(microsecond=0).isoformat()})
    return json.loads(_req("PUT", f"/bot-log?{q}", url, key, body))["key"]


def open_failures(url: str, key: str, user: str) -> dict:
    try:
        return json.loads(_req("GET", f"/object?key=incidents/users/{user}/open.json", url, key) or b"{}")
    except PulseError:
        return {}


# ── the input file the bot reads (a CSV that Excel opens – and locks – like the real input workbook) ─
def write_input(path: Path, kind: str) -> int:
    rows = {"normal": 12, "bad": 12, "large": 20000}[kind]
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
    write_json(path.with_suffix(".kind.json"), {"kind": kind})
    return rows


def input_kind(path: Path) -> str:
    return read_json(path.with_suffix(".kind.json"), {}).get("kind", "normal")
