"""Time zones. Everything is stored in UTC; people see it in a zone:

- the console: each person picks a zone in the top bar (Auto = their PC's zone) – done in the browser;
- the Genie team (Jira tickets, team e-mails, SLA business days): the team zone, India by default;
- the bot user: their PC's own zone for each run – sent by GenieGuard, estimated from the S3 upload time, or the
  bot's default zone (Bots & tasks).

Settings live in the database (Admin → Platform), never in .env.
"""

from __future__ import annotations

import re
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

KEY = "time_zones"
TEAM_DEFAULT = "Asia/Kolkata"
CHOICES = {
    "Asia/Kolkata": "India (IST)",
    "Europe/London": "UK (London)",
    "America/New_York": "US Eastern (New York)",
    "America/Chicago": "US Central (Chicago)",
    "Asia/Hong_Kong": "Hong Kong",
    "Asia/Singapore": "Singapore",
    "UTC": "UTC",
}
_FIXED = {"Asia/Kolkata": timezone(timedelta(hours=5, minutes=30), "IST"), "UTC": UTC,
          "Asia/Hong_Kong": timezone(timedelta(hours=8), "HKT"), "Asia/Singapore": timezone(timedelta(hours=8), "SGT")}
_REAL_OFFSETS = {h * 60 for h in range(-12, 15)} | {-570, -210, -150, 210, 270, 330, 345, 390, 525, 570, 630, 765, 825}
_OFFSET = re.compile(r"^(?:UTC|GMT)?\s*([+-])(\d{1,2}):?(\d{2})?$")


def zone(name: str | None) -> tzinfo:
    """A zone by IANA name; fixed offsets when the tz database is missing (zones without summer time only)."""
    name = (name or "").strip() or TEAM_DEFAULT
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return _FIXED.get(name, _FIXED[TEAM_DEFAULT])


def settings() -> dict:
    from genie_ai.db import ControlSetting, session_scope

    d = {"team": TEAM_DEFAULT, "bots": {}}
    with session_scope() as db:
        row = db.get(ControlSetting, KEY)
        if row is not None and isinstance(row.value, dict):
            d.update({k: v for k, v in row.value.items() if k in d})
    return d


def save(values: dict, actor: str) -> dict:
    from genie_ai.db import ControlSetting, audit, session_scope

    new = settings()
    if "team" in values:
        if values["team"] not in CHOICES:
            raise ValueError("unknown team time zone")
        new["team"] = values["team"]
    if "bots" in values:
        bots = {str(b)[:100]: z for b, z in (values["bots"] or {}).items() if z}
        if any(z not in CHOICES for z in bots.values()):
            raise ValueError("unknown bot time zone")
        new["bots"] = bots
    with session_scope() as db:
        row = db.get(ControlSetting, KEY)
        old = dict(row.value or {}) if row else {}
        if row is None:
            db.add(ControlSetting(key=KEY, value=new, updated_by=actor))
        else:
            row.value, row.updated_by = new, actor
        audit(db, actor, "time_zones.changed", "control", KEY, old=old, new=new)
    return new


def team_zone() -> tzinfo:
    return zone(settings()["team"])


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def in_team(dt: datetime) -> datetime:
    return _aware(dt).astimezone(team_zone())


def abbrev(dt: datetime) -> str:
    """IST / BST / EST …; '+0530'-style when the zone has no short name."""
    name = dt.tzname() or ""
    return name if name and not name.startswith(("+", "-", "UTC+", "UTC-")) else dt.strftime("UTC%z")


def team_time(dt: datetime | None, with_utc: bool = True, date_only: bool = False) -> str:
    """'22 Dec 2026 15:05 IST (09:35 UTC)' – for Jira tickets and team e-mails."""
    if dt is None:
        return "–"
    local = in_team(dt)
    if date_only:
        return f"{local:%d %b %Y}"
    out = f"{local:%d %b %Y %H:%M} {abbrev(local)}"
    if with_utc and abbrev(local) != "UTC":
        out += f" ({_aware(dt).astimezone(UTC):%H:%M} UTC)"
    return out


def team_day(dt: datetime | None) -> str:
    return f"{in_team(dt):%d %b}" if dt else "–"


# ── the bot user's own PC zone ─────────────────────────────────────────────────────────────────
def offset_minutes(value: str | None) -> int | None:
    """'+05:30', 'UTC+1', '-0400', 'Europe/London' (now) → minutes east of UTC; None when unreadable."""
    v = (value or "").strip()
    if not v:
        return None
    m = _OFFSET.match(v.replace(" ", ""))
    if m:
        sign, hh, mm = m.group(1), int(m.group(2)), int(m.group(3) or 0)
        if hh <= 14 and mm < 60:
            return (1 if sign == "+" else -1) * (hh * 60 + mm)
        return None
    try:
        off = datetime.now(ZoneInfo(v)).utcoffset()
    except (ZoneInfoNotFoundError, ValueError):
        return None
    return int(off.total_seconds() // 60) if off is not None else None


def estimate_offset(log_time: datetime | None, uploaded_utc: datetime | None) -> int | None:
    """The PC's offset from the last log line (PC clock, no zone) and the upload time (UTC), to 15 minutes.
    None when they are too far apart to be the same moment (log written long before the upload)."""
    if log_time is None or uploaded_utc is None:
        return None
    diff = (log_time.replace(tzinfo=None) - _aware(uploaded_utc).astimezone(UTC).replace(tzinfo=None))
    minutes = diff.total_seconds() / 60
    rounded = int(round(minutes / 15.0) * 15)
    # the last line is written just before the upload: allow 5 minutes, and only offsets real zones use
    if abs(minutes - rounded) > 5 or rounded not in _REAL_OFFSETS:
        return None
    return rounded


def bot_offset(bot: str, at: datetime | None = None) -> int | None:
    name = settings()["bots"].get(bot or "")
    if not name:
        return None
    off = (at and _aware(at) or datetime.now(UTC)).astimezone(zone(name)).utcoffset()
    return int(off.total_seconds() // 60) if off is not None else None


def label_offset(minutes: int | None) -> str:
    if minutes is None:
        return ""
    sign = "+" if minutes >= 0 else "-"
    return f"UTC{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


# ── the console viewer's zone (top-bar switch), for "per day" charts ───────────────────────────
_viewer: ContextVar[str] = ContextVar("genie_viewer_tz", default="")


def set_viewer(name: str | None) -> None:
    """From the X-Genie-TZ header. Any valid IANA name (Auto sends the browser's own zone); else UTC."""
    name = (name or "").strip()[:64]
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        name = ""
    _viewer.set(name)


def viewer_zone() -> tzinfo:
    name = _viewer.get()
    return zone(name) if name else UTC


def day(dt: datetime):
    """The calendar day of a time in the viewer's zone (charts 'per day')."""
    return _aware(dt).astimezone(viewer_zone()).date()


def today():
    return datetime.now(viewer_zone()).date()
