"""Shared bits of the Genie Bot PC simulator: folders, the test-control settings, the log format, Genie Pulse calls.

Everything the simulator writes on the PC lives under one folder (C:\\GenieSim on Windows, ~/GenieSim elsewhere,
or GENIE_SIM_ROOT). Nothing here holds S3 keys: files go to Genie Pulse with the short-lived simulator key.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(os.environ.get("GENIE_SIM_ROOT") or (r"C:\GenieSim" if sys.platform == "win32" else Path.home() / "GenieSim"))
HERE = Path(__file__).resolve().parent
USER_RE = re.compile(r"^452\d{4}$")  # test users only – never a real person's number
API_PORT = 8765  # the fake Pricing API run by the test controls

DEFAULT_CONTROLS = {
    "api": "ok",  # ok | slow | 503 | down
    "build": "good",  # good | defect
    "freeze_at": "",  # "" | login | pricing | icon
    "progress_lines": False,  # log "Processed N / total" every 500 rows
    "ms_per_row": 180,  # large file: 20,000 rows ≈ 60 minutes of real CPU work
}


def read_json(p: Path, default):
    try:
        return json.loads(p.read_text("utf-8"))
    except (OSError, ValueError):
        return default


def write_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".part")
    tmp.write_text(json.dumps(data, indent=1), "utf-8")
    tmp.replace(p)


def controls() -> dict:
    return {**DEFAULT_CONTROLS, **read_json(ROOT / "controls.json", {})}


def save_controls(c: dict) -> None:
    write_json(ROOT / "controls.json", {k: c[k] for k in DEFAULT_CONTROLS if k in c})


def settings() -> dict:
    return {"pulse_url": "http://localhost:8000", "genieguard": str(ROOT / "GenieGuard" / "GenieGuard.exe"),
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


def _req(method: str, path: str, url: str, key: str, body: bytes | None = None, timeout: int = 20):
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
