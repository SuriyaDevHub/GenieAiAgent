"""The Genie Bot PC simulator's door into Genie Pulse (DEV / UAT only).

The PC simulator (tools/genie_pc_sim) runs the real chain on a Windows PC: GenieBot.bat → wrapper → GenieGuard (C#,
its own process and window) → a fake bot (its own process and window). GenieGuard talks to the same S3 mailbox as the
workbench – incidents/ and status/ in the service store – and the fake bot uploads its log at the end of the run to the
simulator's BOT_LOG folder (BOT_LOG/IM_SIM/), as the real bot does to BOT_LOG.

The PC holds no S3 keys. It sends each file through this door with a short-lived simulator key that a manager creates
in the console. The door only lets through the files GenieGuard reads and writes in the contract, only for test users
452xxxx, and marks every run as simulated, so it never counts as a real run or as proof that a fix works.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from genie_ai.config import get_settings
from genie_ai.db import ControlSetting, audit, session_scope, utcnow

KEY = "sim_pc_key"
KEY_HOURS = 12
USER_RE = re.compile(r"^452\d{4}$")  # the agreed test range – never a real person's number
RUN = r"[A-Za-z0-9][A-Za-z0-9_-]{7,63}"
MAX_LOG = 20 * 1024 * 1024
MAX_JSON = 64 * 1024

# What GenieGuard may write and read (docs/GENIEGUARD_REQUIREMENTS.md → Interface with Genie Pulse)
WRITE = [
    (re.compile(rf"^incidents/incoming/({RUN})/log\.txt$"), "log"),
    (re.compile(rf"^incidents/incoming/({RUN})/meta\.json$"), "meta"),
    (re.compile(rf"^incidents/submitted/({RUN})\.json$"), "submitted"),
    (re.compile(rf"^incidents/outcome/({RUN})\.json$"), "outcome"),
    (re.compile(rf"^incidents/watch/({RUN})\.json$"), "watch"),
    (re.compile(r"^incidents/sessions/(452\d{4})\.json$"), "session"),  # the bots this user has open (L2's strip)
]
READ = [
    re.compile(rf"^incidents/status/{RUN}\.json$"),
    re.compile(r"^incidents/users/452\d{4}/open\.json$"),
    re.compile(r"^status/dependencies\.json$"),
]


class SimPcError(ValueError):
    """Shown to the PC simulator as a 400 with this text."""


def allowed() -> bool:
    return get_settings().env in ("dev", "uat")


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


# ── the simulator key (created by a manager, valid 12 hours, one at a time) ──────────────────────
def key_status() -> dict:
    with session_scope() as s:
        row = s.get(ControlSetting, KEY)
        v = dict(row.value or {}) if row else {}
    exp = v.get("expires_at", "")
    live = bool(v.get("hash")) and exp > datetime.now(UTC).isoformat()
    return {"allowed": allowed(), "active": live, "expires_at": exp if live else "", "created_by": v.get("by", "") if live else ""}


def create_key(actor: str) -> dict:
    if not allowed():
        raise SimPcError("the PC simulator is only for DEV and UAT")
    key = "gsim_" + secrets.token_urlsafe(24)
    exp = (datetime.now(UTC) + timedelta(hours=KEY_HOURS)).replace(microsecond=0).isoformat()
    with session_scope() as s:
        row = s.get(ControlSetting, KEY) or ControlSetting(key=KEY)
        row.value, row.updated_by = {"hash": _hash(key), "expires_at": exp, "by": actor}, actor
        s.merge(row)
        audit(s, actor, "sim_pc.key_created", "control", KEY, expires_at=exp)
    return {"key": key, "expires_at": exp}


def revoke_key(actor: str) -> None:
    with session_scope() as s:
        row = s.get(ControlSetting, KEY)
        if row:
            row.value = {}
            audit(s, actor, "sim_pc.key_revoked", "control", KEY)


def check_key(key: str | None) -> bool:
    if not key or not allowed():
        return False
    with session_scope() as s:
        row = s.get(ControlSetting, KEY)
        v = dict(row.value or {}) if row else {}
    return bool(v.get("hash")) and v.get("expires_at", "") > datetime.now(UTC).isoformat() and \
        hmac.compare_digest(v["hash"], _hash(key))


# ── what the PC simulator wrote (for Clean up) – kept in the data folder, never in Git ─────────────
_lock = threading.Lock()


def _state_path() -> Path:
    return Path(get_settings().data_dir) / "genieguard_sim" / "pc_state.json"


def _remember(store: str, key: str) -> None:
    with _lock:
        p = _state_path()
        try:
            d = json.loads(p.read_text("utf-8"))
        except (OSError, ValueError):
            d = {"keys": []}
        if not any(k == [store, key] for k in d["keys"]):
            d["keys"].append([store, key])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d), "utf-8")


def cleanup(actor: str) -> dict:
    from genie_ai.connectors.storage import get_log_store, get_store

    with _lock:
        p = _state_path()
        try:
            keys = json.loads(p.read_text("utf-8")).get("keys", [])
        except (OSError, ValueError):
            keys = []
        stores = {"service": get_store(get_settings()), "log": get_log_store(get_settings())}
        done, left = 0, []
        from genie_ai.sim.guard import _delete

        for store, key in keys:
            if _delete(stores[store], key):
                done += 1
            else:
                left.append([store, key])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"keys": left}), "utf-8")
    with session_scope() as s:
        audit(s, actor, "sim_pc.cleanup", "control", KEY, deleted=done, left=len(left))
    return {"deleted": done, "not_deleted": len(left)}


# ── the door ───────────────────────────────────────────────────────────────────────────────────────
def _json(body: bytes, what: str) -> dict:
    if len(body) > MAX_JSON:
        raise SimPcError(f"{what}: larger than 64 KB")
    try:
        doc = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise SimPcError(f"{what}: not UTF-8 JSON") from e
    if not isinstance(doc, dict):
        raise SimPcError(f"{what}: expected a JSON object")
    return doc


def put(key: str, body: bytes) -> str:
    from genie_ai.connectors.storage import get_store

    kind, run_id = next(((k, m.group(1)) for rx, k in WRITE if (m := rx.match(key))), (None, None))
    if kind is None:
        raise SimPcError(f"GenieGuard may not write {key}")
    if kind == "log":
        if len(body) > MAX_LOG:
            raise SimPcError("log.txt: larger than 20 MB")
    else:
        doc = _json(body, key.rsplit("/", 1)[-1])
        if str(doc.get("run_id", run_id)) != run_id:
            raise SimPcError(f"{key}: run_id inside does not match the file name")
        user = str(doc.get("user_id", ""))
        if kind in ("meta", "watch", "submitted") and not USER_RE.match(user):
            raise SimPcError("the PC simulator only takes test users 452xxxx")
        if kind == "session" and user != run_id:
            raise SimPcError(f"{key}: user_id inside does not match the file name")
        if kind in ("meta", "watch"):
            doc["simulated"] = True  # never a real run, never proof that a fix works
        body = json.dumps(doc).encode()
    get_store(get_settings()).put(key, body, "text/plain" if kind == "log" else "application/json")
    _remember("service", key)
    return kind


def get(key: str) -> bytes | None:
    from genie_ai.connectors.storage import get_store

    if not any(rx.match(key) for rx in READ):
        raise SimPcError(f"GenieGuard may not read {key}")
    store = get_store(get_settings())
    return store.get(key) if store.exists(key) else None


def put_bot_log(bot: str, task: str, user: str, started: str, body: bytes) -> str:
    """The bot's own end-of-run upload (today's flow) – into the simulator's BOT_LOG folder, never the real one."""
    from genie_ai.connectors.storage import get_log_store
    from genie_ai.intake import log_scan

    if not USER_RE.match(user):
        raise SimPcError("the PC simulator only takes test users 452xxxx")
    if not task.strip() or "/" in task or ".." in task or len(task) > 120:
        raise SimPcError("bad task name")
    if len(body) > MAX_LOG:
        raise SimPcError("log: larger than 20 MB")
    try:
        t = datetime.fromisoformat(started)
    except ValueError as e:
        raise SimPcError("started: ISO 8601 time") from e
    key = f"{log_scan.sim_prefix()}{task}/{t:%Y}/{t:%B}/{user}_Log_{t:%d%b%Y %I.%M.%S_%p}.txt"
    get_log_store(get_settings()).put(key, body, "text/plain")
    _remember("log", key)
    return key


def put_wrapper_log(bot: str, user: str, name: str, body: bytes) -> str:
    """The wrapper's own upload – into the simulator's wrapper folder (Wrapper_logs_SIM/<bot>/<year>/<month>/<file>)."""
    from genie_ai.connectors.storage import get_log_store
    from genie_ai.intake import wrapper_logs

    if not USER_RE.match(user):
        raise SimPcError("the PC simulator only takes test users 452xxxx")
    if not re.fullmatch(r"[A-Za-z0-9 ._-]{1,60}", bot) or ".." in bot:
        raise SimPcError("bad bot name")
    if not re.fullmatch(r"[A-Za-z0-9 ._-]{1,120}\.txt", name) or ".." in name:
        raise SimPcError("bad file name")
    if len(body) > MAX_LOG:
        raise SimPcError("log: larger than 20 MB")
    if f"Logged in user : {user};" not in body[:4000].decode("utf-8", "replace"):
        raise SimPcError("the wrapper log is not this test user's")
    t = datetime.now()
    key = f"{wrapper_logs.sim_prefix()}{bot}/{t:%Y}/{t:%B}/{name}"
    get_log_store(get_settings()).put(key, body, "text/plain")
    _remember("log", key)
    return key


def hello() -> dict:
    """What the wrapper needs: the environment and the test users with their task menus."""
    from genie_ai.sim import workbench as wb

    cat = {t["ref"]: t for t in wb.catalog()}
    def item(u: dict, r: str) -> dict:
        no = set(u.get("denied") or [])
        return {"bot": cat[r]["bot"], "task": cat[r]["task"], "allowed": r not in no,
                "bot_allowed": f"bot:{cat[r]['bot']}" not in no}

    users = [{"user": u["user"], "name": u.get("name", u["user"]),
              "tasks": [item(u, r) for r in u.get("tasks", []) if r in cat], "denied": list(u.get("denied") or [])}
             for u in wb.load_users()]
    return {"env": get_settings().env.upper(), "users": users, "at": utcnow().isoformat()}


# ── test users and their task menus, edited from Test controls on the test PC (DEV / UAT testers with the key) ─
def catalog() -> dict:
    from genie_ai.sim import workbench as wb

    return {"tasks": wb.catalog(), "bot_log": wb.log_catalog_info()}


def refresh_catalog() -> dict:
    """Bot and task FOLDER names from BOT_LOG in the log bucket – no file is read."""
    from genie_ai.sim import workbench as wb

    try:
        found = wb.refresh_from_logs()
    except wb.WorkbenchError as e:
        raise SimPcError(str(e)) from e
    with session_scope() as s:
        audit(s, "sim-pc", "sim_pc.catalog_refreshed", "control", KEY, bots=found["bots"], tasks=found["tasks"])
    return found


def users() -> list[dict]:
    from genie_ai.sim import workbench as wb

    return wb.load_users()


def save_user(user: str, name: str, tasks: list[str], denied: list[str] | None = None) -> dict:
    from genie_ai.sim import workbench as wb

    if not isinstance(tasks, list) or len(tasks) > 200 or not all(isinstance(t, str) for t in tasks):
        raise SimPcError("tasks must be a list of 'bot/task' names")
    try:
        if denied is not None and (not isinstance(denied, list) or len(denied) > 400
                                   or not all(isinstance(d, str) for d in denied)):
            raise SimPcError("denied must be a list of 'bot/task' or 'bot:<name>'")
        entry = wb.save_user(user, name, tasks, denied)
    except wb.WorkbenchError as e:
        raise SimPcError(str(e)) from e
    with session_scope() as s:
        audit(s, "sim-pc", "sim_pc.user_saved", "control", KEY, user=entry["user"], tasks=len(entry["tasks"]))
    return entry


def remove_user(user: str) -> None:
    from genie_ai.sim import workbench as wb

    if not wb.USER_RE.match(user or ""):
        raise SimPcError("test users are employee numbers 452xxxx")
    wb.remove_user(user)
    with session_scope() as s:
        audit(s, "sim-pc", "sim_pc.user_removed", "control", KEY, user=user)
