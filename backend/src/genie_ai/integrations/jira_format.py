"""The standard Genie AI Jira ticket (agreed with the Genie team, Dec 2026).

    Summary:  <Bot> - <Task> - <one-line issue>
    Labels:   GENIE-AI-Support (+ KI-<n> when the ticket belongs to a known issue)
    Description, in this order:
        Problem statement / L1 Resolution Provided / Users Affected / Log File Path(s) / L2 RCA / L2 Resolution
        ----
        Genie reference: KI-12 | R-<run>      (lets the service find its own ticket again without extra labels)

No log lines and no AI analysis go to Jira (the AI-RCA section was dropped in Dec 2026; tickets created with it keep
updating – that old section is left exactly as it is). The service owns the first four sections. L2 owns "L2 RCA" and "L2 Resolution" – the service never writes them after
creation. When more incidents join a ticket, merge() rewrites only Users Affected and Log File Path(s) (and the first
two while they are still empty) and keeps every other character of the description as it is in Jira.

Users Affected lists the employee numbers per task (no names or e-mail addresses); log paths are console links, so
no S3 file name is written into Jira.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from genie_ai.config import get_settings
from genie_ai.timezones import team_time

LAYOUT = "v2"
DEFAULT_LABEL = "GENIE-AI-Support"
L2_PLACEHOLDER = "To be filled by L2"
L2_NOT_REQUIRED = "Not required – resolved by L1 resolution (every affected user reran the task successfully)."
MAX_LOG_LINES = 50

SECTIONS: list[tuple[str, str]] = [
    ("problem", "Problem statement"),
    ("l1", "L1 Resolution Provided"),
    ("users", "Users Affected"),
    ("logs", "Log File Path(s)"),
    ("l2_rca", "L2 RCA"),
    ("l2_fix", "L2 Resolution"),
]
ALWAYS = {"users", "logs"}  # rewritten on every update
IF_EMPTY = {"problem", "l1"}  # filled only while still empty
L2_OWNED = {"l2_rca", "l2_fix"}  # never written after creation
LEGACY = {"ai_rca": "AI-RCA"}  # older tickets: recognised and kept, never written
_HEAD = re.compile(r"(?im)^h3\.\s*(" + "|".join(re.escape(t) for _, t in [*SECTIONS, *LEGACY.items()]) + r")\s*:\s*$")
_TITLE_TO_ID = {t.lower(): i for i, t in [*SECTIONS, *LEGACY.items()]}
_TITLES = dict([*SECTIONS, *LEGACY.items()])
FOOTER_RE = re.compile(r"\n-{4,}\s*\nGenie reference:[^\n]*\s*$")


def _one_line(text: str, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def summary(bot: str, task: str, issue: str, suffix: str = "") -> str:
    parts = [p for p in (_one_line(bot, 80) or "unknown bot", _one_line(task, 100), _one_line(issue, 200)) if p]
    return (" - ".join(parts) + (f" {suffix}" if suffix else ""))[:255]


def ticket_tasks(members: list[Member]) -> list[str]:
    """The tasks a ticket is about: those of users on it (Raise ticket / Add me / overnight), oldest first."""
    on, _ = listed(members)
    seen: dict[str, object] = {}
    for m in sorted(on or members, key=lambda m: m.created_at):
        if m.task and m.task not in seen:
            seen[m.task] = m.created_at
    return list(seen)


def labels(ki_id: int | None = None) -> list[str]:
    base = [x for x in (get_settings().jira_labels or [DEFAULT_LABEL]) if x]
    return base + ([f"KI-{ki_id}"] if ki_id else [])


def reference(ki_id: int | None = None, run_id: str = "") -> str:
    return f"KI-{ki_id}" if ki_id else f"R-{run_id[:24]}"


def render(sections: dict[str, str], ref: str) -> str:
    out = []
    for sid, title in SECTIONS:
        body = (sections.get(sid) or "").strip() or (L2_PLACEHOLDER if sid in L2_OWNED else "–")
        out += [f"h3. {title}:", body, ""]
    out += ["----", f"Genie reference: {ref} · created by Genie Pulse (AI L1 Production Support)"]
    return "\n".join(out)


def parse(description: str) -> dict[str, str] | None:
    """Section bodies of a v2 description; None when L2 changed the layout (then the service only comments)."""
    text = description or ""
    heads = list(_HEAD.finditer(text))
    found = [_TITLE_TO_ID[m.group(1).lower()] for m in heads]
    current = [f for f in found if f not in LEGACY]
    if current != [s for s, _ in SECTIONS] or len(set(found)) != len(found):
        return None
    if "ai_rca" in found and found.index("ai_rca") != 1:  # the old layout had it right after the problem
        return None
    bodies: dict[str, str] = {"_lead": text[: heads[0].start()], "_order": found}  # type: ignore[dict-item]
    for n, m in enumerate(heads):
        stop = heads[n + 1].start() if n + 1 < len(heads) else len(text)
        bodies[_TITLE_TO_ID[m.group(1).lower()]] = text[m.end():stop]
    return bodies


def _empty(body: str) -> bool:
    b = FOOTER_RE.sub("", body or "").strip()
    return not b or b in ("–", "-", L2_PLACEHOLDER)


def merge(current: str, new: dict[str, str]) -> str | None:
    """New description = the current one with only the service's sections replaced. None = do not touch it."""
    bodies = parse(current)
    if bodies is None:
        return None
    out = [bodies["_lead"]]
    for sid in bodies["_order"]:
        title, body = _TITLES[sid], bodies[sid]
        footer = FOOTER_RE.search(body)
        tail = footer.group(0) if footer else ""
        core = body[: footer.start()] if footer else body
        if sid not in LEGACY and (sid in ALWAYS or (sid in IF_EMPTY and _empty(core))):
            if new.get(sid):
                core = "\n" + new[sid].strip() + "\n\n"
        out.append(f"h3. {title}:" + core + tail)
    merged = "".join(out)
    return merged if merged != current else current


@dataclass
class Member:
    """One incident on a ticket (for the Users Affected / Log File Path(s) sections)."""

    incident_id: int
    created_at: datetime
    user_id: str
    task: str
    bot: str = ""
    asked: bool = False  # the user clicked Raise ticket / Add me in GenieGuard: they get the e-mails
    recovered: bool = False  # the user's run worked on rerun while the ticket was open (no fix released)
    auto: bool = False  # an overnight run: nobody could click Add me, so the user is added automatically


def listed(members: list[Member]) -> tuple[list[Member], list[Member]]:
    """Users Affected lists only users who asked (Raise ticket / Add me) or ran overnight; the rest are counted."""
    on = {m.user_id for m in members if m.user_id and (m.asked or m.auto)}
    return [m for m in members if m.user_id in on], [m for m in members if m.user_id not in on]


def _recovered(ms: list[Member]) -> set[str]:
    """Users whose latest failure in these runs was followed by a successful run (still listed, marked)."""
    last: dict[str, Member] = {}
    for m in ms:
        if m.user_id and (m.user_id not in last or m.created_at >= last[m.user_id].created_at):
            last[m.user_id] = m
    return {u for u, m in last.items() if m.recovered}


def by_task(members: list[Member]) -> list[dict]:
    """Users and failed runs per bot and task, busiest first, with the employee numbers."""
    groups: dict[tuple[str, str], list[Member]] = {}
    for m in members:
        groups.setdefault((m.bot or "", m.task or ""), []).append(m)
    rows = [{"bot": b, "task": t, "users": len({m.user_id for m in ms if m.user_id}), "runs": len(ms),
             "ids": sorted({m.user_id for m in ms if m.user_id}),
             "asked": sorted({m.user_id for m in ms if m.user_id and m.asked}),
             "auto": sorted({m.user_id for m in ms if m.user_id and m.auto and not m.asked}),
             "recovered": sorted(_recovered(ms)),
             "first": min(m.created_at for m in ms), "last": max(m.created_at for m in ms)}
            for (b, t), ms in groups.items()]
    return sorted(rows, key=lambda r: (-r["runs"], -r["users"], r["bot"], r["task"]))


def users_section(members: list[Member], ki_ref: str = "") -> str:
    if not members:
        return "–"
    on, others = listed(members)
    link = get_settings().console_base_url.rstrip("/")
    lines: list[str] = []
    if on:
        users = {m.user_id for m in on if m.user_id}
        first, last = min(m.created_at for m in on), max(m.created_at for m in on)
        rows = by_task(on)
        lines.append("||Bot||Task||Users||Employee numbers||Failed runs||First seen||Last seen||")
        lines += [f"|{r['bot'] or '–'}|{r['task'] or '–'}|{r['users']}|"
                  f"{_ids(r['ids'], recovered=r.get('recovered'), auto=r.get('auto'))}|{r['runs']}|"
                  f"{team_time(r['first'])}|{team_time(r['last'])}|" for r in rows]
        n_tasks = len({(r["bot"], r["task"]) for r in rows})
        lines.append(f"|*Total*|*{n_tasks} task{'s' if n_tasks != 1 else ''}*|*{len(users)}*| |*{len(on)}*|"
                     f"{team_time(first)}|{team_time(last)}|")
        lines.append("_Listed = the user clicked Raise ticket or Add me in GenieGuard, or the run was overnight. "
                     "Listed users get the e-mails about this ticket._")
        rec = _recovered(on)
        if rec:
            lines.append(f"_{len(rec)} of {len(users)} listed user(s) recovered = their task ran successfully again "
                         "while this ticket was open, without a fix. They stay listed._")
        if sum(r["users"] for r in rows) > len(users):
            lines.append("_A user who failed in more than one task is counted in each task row but once in the total._")
    else:
        lines.append("_No user has asked to be added yet (Raise ticket / Add me in GenieGuard)._")
    if others:
        ou = len({m.user_id for m in others if m.user_id})
        lines.append(f"Also hit this problem without asking to be added: *{ou} user(s), {len(others)} run(s)*"
                     + (f" – see {ki_ref} in Genie Pulse" if ki_ref else " – see Genie Pulse") + ".")
    lines.append("_Employee numbers only – names and e-mail addresses stay in the Genie Pulse console"
                 + (f": {link}/incidents" if link else "") + "._")
    return "\n".join(lines)


MAX_IDS = 40


def _ids(ids: list[str], asked: list[str] | None = None, recovered: list[str] | None = None,
         auto: list[str] | None = None) -> str:
    """Employee numbers of one row (digits and letters only – never names or e-mail addresses)."""
    marked, rec, night = set(asked or []), set(recovered or []), set(auto or [])
    clean = [i + (" (asked to be updated)" if x in marked else "") + (" (overnight run)" if x in night else "")
             + (" (recovered)" if x in rec else "")
             for x, i in ((x, re.sub(r"[^A-Za-z0-9]", "", x)[:20]) for x in ids) if i]
    shown = ", ".join(clean[:MAX_IDS])
    return (shown + (f" … +{len(clean) - MAX_IDS} more" if len(clean) > MAX_IDS else "")) or "–"


def logs_section(members: list[Member]) -> str:
    if not members:
        return "–"
    link = get_settings().console_base_url.rstrip("/")
    on, others = listed(members)  # like Users Affected: only runs of users who raised the ticket / clicked Add me
    if not on:
        return f"_{len(others)} failed run(s) – none added to this ticket yet (users join with Raise ticket / Add me)._"
    latest = sorted(on, key=lambda m: m.created_at, reverse=True)
    lines = ["||Incident||Date / time||Task||Log||"]
    lines += [f"|INC-{m.incident_id}|{team_time(m.created_at)}|{m.task or '–'}|"
              + (f"[Open in console|{link}/incidents/{m.incident_id}]" if link else "Console – incident page") + "|"
              for m in latest[:MAX_LOG_LINES]]
    if len(latest) > MAX_LOG_LINES:
        lines.append(f"_… and {len(latest) - MAX_LOG_LINES} more incident(s) – see the console._")
    if others:
        lines.append(f"_{len(others)} more failed run(s) of users who have not added themselves – counted only._")
    lines.append("_L2 can download the original log file from each incident page in the console._")
    return "\n".join(lines)


# ── free text typed by L2 (or written by the AI) going into a ticket ──────────────────────────────────────────────
_SPECIAL = re.compile(r"([{}\[\]|*_^+?~!#-])")
_STRONG_CODE = re.compile(
    r"^\s*@@|^(\+\+\+|---)\s|[;{}]\s*$|=>|^\s*(public|private|protected|internal|static|var|using|namespace|return|if|"
    r"else|foreach|for|while|try|catch|finally|throw|new)\b.*[;({]|^(\t| {4,})\S")
_DIFF_LINE = re.compile(r"^[+-](?![+-])")
CODE_NOTE = "(code omitted – see the code finding in Genie Pulse)"


def _blocks(text: str) -> list[list[str]]:
    out: list[list[str]] = [[]]
    for ln in str(text or "").replace("\r\n", "\n").split("\n"):
        if ln.strip():
            out[-1].append(ln)
        elif out[-1]:
            out.append([])
    return [b for b in out if b]


def is_code_block(lines: list[str]) -> bool:
    """A paragraph that is code or a diff: a strong code signal, or two or more +/- diff lines."""
    if any(_STRONG_CODE.search(x) for x in lines):
        return True
    return sum(bool(_DIFF_LINE.match(x)) for x in lines) >= 2 and any(x.startswith("+") for x in lines)


def looks_like_code(text: str) -> bool:
    return any(is_code_block(b) for b in _blocks(text))


def _escape_line(line: str) -> str:
    """Show a line exactly as typed. A '- ' or '* ' at the start stays a Jira bullet; everything else is escaped."""
    m = re.match(r"^(\s*[-*]\s+)(.*)$", line)
    head, rest = (("* ", m.group(2)) if m else ("", line))
    return head + _SPECIAL.sub(r"\\\1", rest.strip())


def text_block(text: str, limit: int = 4000) -> str:
    """Free text for a Jira description: prose is escaped so Jira shows it as typed; code/diff paragraphs are left out
    (code never goes to Jira – it stays on the code finding in Genie Pulse)."""
    out, dropped = [], False
    for b in _blocks(str(text or "")[:limit]):
        if is_code_block(b):
            dropped = True
            continue
        out.append("\n".join(_escape_line(x) for x in b))
    if dropped:
        out.append(f"_{CODE_NOTE}_")
    return "\n\n".join(out)


def strip_code(text: str) -> str:
    """The same text without code/diff paragraphs – for the knowledge base."""
    return "\n\n".join("\n".join(b) for b in _blocks(text) if not is_code_block(b)).strip()


def confidence_label(c: float) -> str:
    c = max(0.0, min(1.0, float(c or 0)))
    word = "High" if c >= 0.75 else "Medium" if c >= 0.5 else "Low"
    return f"{word} ({round(c * 100)}%)"
