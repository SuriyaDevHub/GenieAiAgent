"""How GenieGuard reads each bot (FR-29) – the only per-bot knowledge GenieGuard needs, kept in Genie Pulse.

GenieGuard is generic: it starts a bot, then finds each task run from the new log file the bot writes and reads the bot
and task names from its first lines. The defaults fit today's Genie bots; L2 can override them per bot here (Bots &
tasks → How GenieGuard reads this bot) without a GenieGuard release. Published in status/dependencies.json → "bots".
"""

from __future__ import annotations

import logging
import re

from genie_ai.db import ControlSetting, audit, session_scope

log = logging.getLogger(__name__)
KEY = "bot_profiles"

DEFAULT = {
    "log_glob": "**/*_Log_*.txt",
    "header_lines": 5,
    "bot_line": r"\]\s*:\s*(.+?)\s+(?:PROD\s+|UAT\s+|DEV\s+)?Bot triggered",
    "task_line": r"Task\s*:\s*(.+?)\s*;?\s*$",
    "version_line": r"Version\s*:\s*(?:Ver\.\s*)?([\w.\-]+)",
    "error_settle_seconds": 15,
}
FIELDS = {
    "log_glob": "Where a task run's log is written, relative to the bot's folder",
    "header_lines": "How many first lines hold the bot and task names",
    "bot_line": "The line naming the bot (one bracketed group = the name)",
    "task_line": "The line naming the task (one bracketed group = the name)",
    "version_line": "The line with the bot version (one bracketed group)",
    "error_settle_seconds": "After an [ERROR], seconds of quiet before the run counts as ended",
}


class ProfileError(ValueError):
    pass


def _check(field: str, value) -> str | int:
    if field == "header_lines":
        v = int(value)
        if not 1 <= v <= 20:
            raise ProfileError("header_lines: 1 to 20")
        return v
    if field == "error_settle_seconds":
        v = int(value)
        if not 5 <= v <= 300:
            raise ProfileError("error_settle_seconds: 5 to 300")
        return v
    v = str(value).strip()
    if not v or len(v) > 300:
        raise ProfileError(f"{field}: 1 to 300 characters")
    if field == "log_glob":
        if v.startswith(("/", "\\")) or ".." in v or ":" in v:
            raise ProfileError("log_glob: a pattern inside the bot's folder, e.g. **/*_Log_*.txt")
        return v
    try:
        rx = re.compile(v)
    except re.error as e:
        raise ProfileError(f"{field}: not a valid pattern ({e})") from e
    if rx.groups != 1:
        raise ProfileError(f"{field}: needs exactly one bracketed group – the part to keep")
    return v


def profiles() -> dict[str, dict]:
    """bot → only the fields L2 changed (the rest are DEFAULT)."""
    with session_scope() as s:
        row = s.get(ControlSetting, KEY)
        v = row.value if row and isinstance(row.value, dict) else {}
    return {str(b): dict(p) for b, p in v.items() if isinstance(p, dict)}


def save(bot: str, values: dict | None, actor: str) -> dict:
    """Set (values) or reset (None) one bot's profile; returns the full profile."""
    bot = bot.strip()[:80]
    if not bot:
        raise ProfileError("bot: required")
    cur = profiles()
    if values is None:
        cur.pop(bot, None)
    else:
        clean = {f: _check(f, values[f]) for f in FIELDS if f in values and values[f] not in (None, "")}
        clean = {k: v for k, v in clean.items() if v != DEFAULT[k]}
        if clean:
            cur[bot] = clean
        else:
            cur.pop(bot, None)
    with session_scope() as s:
        row = s.get(ControlSetting, KEY) or ControlSetting(key=KEY)
        row.value = cur
        s.merge(row)
        audit(s, actor, "bot_profile.reset" if values is None else "bot_profile.saved", "control", KEY, bot=bot,
              fields=sorted(cur.get(bot, {})))
    try:  # GenieGuard reads them from status/dependencies.json before it opens a bot
        from genie_ai.intake.processor import publish_dependencies

        publish_dependencies()
    except Exception as e:  # noqa: BLE001
        log.warning("dependencies.json not republished: %s", type(e).__name__)
    return {**DEFAULT, **cur.get(bot, {})}


def test(profile: dict, sample: str) -> dict:
    """What GenieGuard would read from these first lines – shown in the console before saving."""
    p = {**DEFAULT, **{f: _check(f, v) for f, v in profile.items() if f in FIELDS and v not in (None, "")}}
    head = sample.splitlines()[: int(p["header_lines"])]
    out = {}
    for f in ("bot_line", "task_line", "version_line"):
        rx = re.compile(p[f], re.I)
        out[f.removesuffix("_line")] = next((m.group(1).strip() for line in head if (m := rx.search(line))), "")
    return out
