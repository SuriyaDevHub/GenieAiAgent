"""Genie bot log keys: parse them with GENIE_LOG_KEY_PATTERN and find the folders worth scanning.

Example (below GENIE_INTAKE_LOG_PREFIX=BOT_LOG/):
    IM/DMDS Bond Set-up/2026/September/12345678_Log_16Sep2026 11.29.13_AM.txt
    {bot}/{task}/{year}/{month}/{user_id}_Log_{started:%d%b%Y %I.%M.%S_%p}.txt

Bots and tasks are not configured anywhere: they are the folder names. Only the folders for the current month (and,
in the first days of a month, the previous one) are listed, so years of old logs are never scanned.
"""

from __future__ import annotations

import calendar
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

PLACEHOLDER = re.compile(r"\{(\w+)(?::([^}]*))?\}")
DATE_FIELDS = {"year", "month", "month_num", "mon"}
PREVIOUS_MONTH_DAYS = 2  # logs uploaded just after midnight on the 1st still land in last month's folder


@dataclass
class LogKey:
    bot: str = ""
    task: str = ""
    user_id: str = ""
    started_at: str = ""  # ISO, from the file name when the pattern has {started:…}
    period: str = ""  # YYYY-MM from the year / month folders (lenient matching)


def _date_values(d: datetime) -> dict[str, str]:
    return {"year": f"{d.year:04d}", "month": calendar.month_name[d.month], "month_num": f"{d.month:02d}",
            "mon": calendar.month_abbr[d.month]}


def _segment_regex(seg: str) -> re.Pattern:
    out, pos = [], 0
    for m in PLACEHOLDER.finditer(seg):
        out.append(re.escape(seg[pos:m.start()]))
        name = m.group(1)
        group = "any" if name == "any" else name
        # bot / task may be empty ('BOT_LOG/IM//2026/…' from a connector that drops the task folder): the log still
        # loads – year, month, user and run time come from the rest of the key.
        out.append(f"(?P<{group}>[^/]*?)" if group in ("bot", "task") else f"(?P<{group}>[^/]+?)" if group != "any" else "[^/]+?")
        pos = m.end()
    out.append(re.escape(seg[pos:]))
    return re.compile("^" + "".join(out) + "$", re.IGNORECASE)


class LogKeyPattern:
    def __init__(self, pattern: str):
        self.pattern = pattern.strip("/")
        self.segments = self.pattern.split("/")
        self._formats = {m.group(1): m.group(2) for m in PLACEHOLDER.finditer(self.pattern) if m.group(2)}
        self._regex = re.compile("/".join(_segment_regex(s).pattern[1:-1] for s in self.segments) + "$", re.IGNORECASE)
        self._seg_regex = [_segment_regex(s) for s in self.segments]

    def parse(self, key: str) -> LogKey | None:
        m = self._regex.match(key)
        if not m:
            return None
        g = m.groupdict()
        started = ""
        if g.get("started") and self._formats.get("started"):
            try:
                started = datetime.strptime(g["started"], self._formats["started"]).isoformat()
            except ValueError:
                return None  # matches the shape but not the time format: not a Genie log
        return LogKey(bot=g.get("bot") or "", task=g.get("task") or "", user_id=g.get("user_id") or "",
                      started_at=started)

    def scan_prefixes(self, store, base: str, now: datetime, cache: FolderCache | None = None,
                      months: list[datetime] | None = None) -> list[str]:
        """Folders to list for new logs. Needs store.list_folders(); without it, the whole base is listed.

        `months` (one date per month) replaces the default "this month (+ last month on the 1st/2nd)"."""
        if not hasattr(store, "list_folders"):
            return [base]
        if months:
            dates = {(d.year, d.month): d for d in months}
        else:
            dates = {(now.year, now.month): now}
            if now.day <= PREVIOUS_MONTH_DAYS:
                prev = now.replace(day=1) - timedelta(days=1)
                dates[(prev.year, prev.month)] = prev
        current: list[tuple[str, datetime | None]] = [(base, None)]
        for seg, rx in zip(self.segments[:-1], self._seg_regex[:-1], strict=True):
            names = {m.group(1) for m in PLACEHOLDER.finditer(seg)}
            nxt: list[tuple[str, datetime | None]] = []
            for prefix, d in current:
                if names and names <= DATE_FIELDS:
                    for dd in ([d] if d else dates.values()):
                        nxt.append((prefix + seg.format(**_date_values(dd)) + "/", dd))
                elif not names:
                    nxt.append((prefix + seg + "/", d))
                else:
                    folders = cache.get(store, prefix) if cache else store.list_folders(prefix)
                    nxt.extend((prefix + f + "/", d) for f in folders if rx.match(f))
            current = nxt
        return sorted({p for p, _ in current})


_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_USER = re.compile(r"^_?(\d{4,})")


def parse_lenient(key: str, bot_in_prefix: bool = False) -> LogKey | None:
    """DEV/UAT: any .txt/.log under …/<year>/<month>/ counts – no run-time check on the file name.

    task = the folders before the year (may be empty), user = leading digits of the file name, period = year-month."""
    segs = key.strip().split("/")
    if len(segs) < 3 or not segs[-1].lower().endswith((".txt", ".log")):
        return None
    for i in range(len(segs) - 2, 0, -1) if len(segs) > 2 else []:
        year, month = segs[i - 1], segs[i]
        mnum = _MONTHS.get(month.lower()) or (int(month) if month.isdigit() and 1 <= int(month) <= 12 else 0)
        if len(year) == 4 and year.isdigit() and mnum:
            folders = segs[:i - 1]  # BOT_LOG/<bot>/<task>/… – the bot is the first folder unless it is in the prefix
            bot = "" if bot_in_prefix or len(folders) < 2 else folders.pop(0)
            m = _USER.match(segs[-1])
            return LogKey(bot=bot, task="/".join(x for x in folders if x), user_id=m.group(1) if m else "",
                          period=f"{year}-{mnum:02d}")
    return None


def relative_key(key: str, base: str) -> str:
    """Key below the log prefix. Accepts full keys ('BOT_LOG/IM/Task/…'), keys a connector already returned relative
    to the listed folder ('Task/…') and stray leading slashes ('/BOT_LOG/IM/Task/…')."""
    k = key.lstrip("/")
    if base and k.startswith(base):
        return k[len(base):]  # keep an empty first folder ('BOT_LOG/IM//2026/…' → '/2026/…')
    return k


def default_bot(prefix: str, pattern: str) -> str:
    """When the pattern has no {bot} (e.g. GENIE_INTAKE_LOG_PREFIX=BOT_LOG/IM/), the bot is the prefix's last folder."""
    if "{bot}" in pattern:
        return ""
    parts = [p for p in prefix.split("/") if p]
    return parts[-1] if len(parts) > 1 else ""


class FolderCache:
    """Discovered folders (bots, tasks) are re-listed every GENIE_INTAKE_FOLDER_CACHE_S seconds, not every poll."""

    def __init__(self, ttl_s: float):
        self.ttl_s = ttl_s
        self._d: dict[str, tuple[float, list[str]]] = {}
        self._lock = threading.Lock()

    def get(self, store, prefix: str) -> list[str]:
        with self._lock:
            hit = self._d.get(prefix)
            if hit and time.time() - hit[0] < self.ttl_s:
                return hit[1]
        folders = store.list_folders(prefix)
        with self._lock:
            self._d[prefix] = (time.time(), folders)
        return folders

    def clear(self) -> None:
        with self._lock:
            self._d.clear()
