"""Runtime pilot controls: shadow / live mode and kill switches, changeable from the console without a restart."""

from __future__ import annotations

import threading
import time

from genie_ai.config import get_settings
from genie_ai.db import ControlSetting, audit, session_scope

CONTROLS = {
    "pilot_mode": "shadow = diagnose silently; live = users see answers",
    "auto_rerun": "automatic reruns (unattended / outage recovery)",
    "ai_enabled": "AI diagnosis calls (rules, verified answers and past tickets still work)",
    "user_emails": "emails to bot users (Prod Support emails always go)",
    "jira_auto_create": "create Jira tickets automatically from ticket requests",
    "ai_l2_share": "share of the daily AI token cap that L2 advice may use (cause & fix suggestions, code fixes, "
                   "\"same problem?\" checks); the rest stays for diagnosing users' failures",
}
SHARE_MIN, SHARE_MAX = 5, 80  # % – above 80 L2 advice could leave nothing for diagnosing users' failures
_lock = threading.Lock()
_cache: tuple[float, dict] | None = None
TTL_S = 5.0


def defaults() -> dict:
    s = get_settings()
    return {"pilot_mode": s.pilot_mode_default, "auto_rerun": s.auto_rerun_enabled, "ai_enabled": True,
            "user_emails": True, "jira_auto_create": True, "ai_l2_share": 20}


def controls() -> dict:
    global _cache
    with _lock:
        if _cache and time.monotonic() - _cache[0] < TTL_S:
            return dict(_cache[1])
    values = defaults()
    with session_scope() as s:
        for row in s.query(ControlSetting).all():
            if row.key in values:
                values[row.key] = row.value.get("v")
    with _lock:
        _cache = (time.monotonic(), values)
    return dict(values)


def get(key: str):
    return controls()[key]


def is_shadow() -> bool:
    return get("pilot_mode") == "shadow"


def reset_cache() -> None:
    global _cache
    with _lock:
        _cache = None


def set_control(key: str, value, actor: str) -> dict:
    if key not in CONTROLS:
        raise KeyError(key)
    if key == "pilot_mode" and value not in ("shadow", "live"):
        raise ValueError("pilot_mode must be shadow or live")
    if key == "ai_l2_share":
        if isinstance(value, bool) or not isinstance(value, int) or not SHARE_MIN <= value <= SHARE_MAX:
            raise ValueError(f"The AI share for L2 advice must be a whole number from {SHARE_MIN} to {SHARE_MAX} (%)")
    elif key != "pilot_mode" and not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false")
    with session_scope() as s:
        row = s.get(ControlSetting, key) or ControlSetting(key=key)
        old = row.value.get("v") if row.value else defaults()[key]
        row.value, row.updated_by = {"v": value}, actor
        s.merge(row)
        audit(s, actor, "control.changed", "control", key, old=old, new=value)
    reset_cache()
    # GenieGuard reads pilot mode and the rerun kill switch from status/dependencies.json
    from genie_ai.intake.processor import publish_dependencies

    try:
        publish_dependencies()
    except Exception:  # noqa: BLE001 – S3 down: the next status / poll publishes it
        pass
    return controls()
