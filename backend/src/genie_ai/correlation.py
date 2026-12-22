"""Incidents → Correlation: how failures relate across bots and tasks (existing data only, no AI calls).

A known issue (and its one Jira ticket) is for one bot. When the same problem shows up in several bots, this page
shows it so L2 can decide; L2's "related / not related" decisions are console notes only – nothing goes to Jira.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select

from genie_ai.db import ControlSetting, Incident, KnownIssue, Run, audit, session_scope, utcnow
from genie_ai.known_issues import SHARED_CODE_DEFAULT, _frames, grouping_settings, shared_frame

LINKS_KEY = "ki_correlation_links"
_NUM = re.compile(r"\b[\dA-Fa-f]{3,}\b|\d+")
_WS = re.compile(r"\s+")
BURST_MIN = 30


def signature(exception_type: str, message: str, rule_id: str = "") -> str:
    """Bot-independent signature: rule, else exception type + message with numbers/ids blanked."""
    if rule_id:
        return f"rule:{rule_id}"
    msg = _WS.sub(" ", _NUM.sub("#", (message or "").lower())).strip()[:160]
    return f"{exception_type or '?'}|{msg}"


def _label(inc: Incident) -> str:
    title = (inc.decision or {}).get("title", "")
    return (f"{inc.exception_type}: {inc.error_message}".strip(": ")[:160]) or title or inc.rule_id or "unknown error"


def links() -> dict[str, dict]:
    with session_scope() as db:
        row = db.get(ControlSetting, LINKS_KEY)
        return dict((row.value or {}) if row else {})


def _pair(a: int, b: int) -> str:
    return f"{min(a, b)}-{max(a, b)}"


def decide(a: int, b: int, state: str, actor: str, note: str = "") -> dict:
    """L2: two known issues of different bots are the same root cause ('related') or not ('unrelated')."""
    if state not in ("related", "unrelated", "clear") or a == b:
        raise ValueError("state must be related, unrelated or clear")
    key = _pair(a, b)
    with session_scope() as db:
        if db.get(KnownIssue, a) is None or db.get(KnownIssue, b) is None:
            raise KeyError("known issue not found")
        row = db.get(ControlSetting, LINKS_KEY)
        if row is None:
            row = ControlSetting(key=LINKS_KEY, value={}, updated_by=actor)
            db.add(row)
        v = dict(row.value or {})
        if state == "clear":
            v.pop(key, None)
        else:
            v[key] = {"state": state, "by": actor, "at": utcnow().isoformat(), "note": note[:300]}
        row.value, row.updated_by = v, actor
        audit(db, actor, f"correlation.{state}", "known_issue", a, other=b, note=note[:300])
    return {"pair": key, "state": state}


def related_for(ki_id: int) -> list[dict]:
    """Known issues of other bots that L2 marked as the same root cause (shown on the known issue page)."""
    out = []
    for key, d in links().items():
        if d.get("state") != "related":
            continue
        a, b = (int(x) for x in key.split("-"))
        if ki_id in (a, b):
            out.append({"id": b if a == ki_id else a, "by": d.get("by"), "at": d.get("at"), "note": d.get("note", "")})
    if out:
        with session_scope() as db:
            for r in out:
                k = db.get(KnownIssue, r["id"])
                r.update(bot=k.bot if k else "", title=k.title if k else "", jira_key=k.jira_key if k else "",
                         status=k.status if k else "")
    return out


def build(days: int = 30, bot: str = "", category: str = "", include_simulated: bool = False) -> dict:
    days = max(1, min(int(days or 30), 180))
    since = utcnow() - timedelta(days=days)
    prefixes = grouping_settings().get("shared_code") or SHARED_CODE_DEFAULT
    with session_scope() as db:
        q = (select(Incident, Run.user_id).join(Run, Run.run_id == Incident.run_id)
             .where(Incident.created_at >= since, Run.origin != "replay").order_by(Incident.created_at))
        if category:
            q = q.where(Incident.category == category)
        rows = db.execute(q).all()
        kis = {k.id: k for k in db.scalars(select(KnownIssue))}
        for i, _ in rows:
            db.expunge(i)
        for k in kis.values():
            db.expunge(k)
    if not include_simulated:
        rows = [(i, u) for i, u in rows if not (i.evidence or {}).get("simulated")]
    all_rows = rows
    if bot:  # a bot filter still shows that bot's errors seen elsewhere
        sigs = {signature(i.exception_type, i.error_message, i.rule_id) for i, _ in rows if i.bot == bot}
        rows = [(i, u) for i, u in rows if i.bot == bot or signature(i.exception_type, i.error_message, i.rule_id) in sigs]

    # 1. the same error in many places
    groups: dict[str, dict] = {}
    for i, u in rows:
        sig = signature(i.exception_type, i.error_message, i.rule_id)
        g = groups.setdefault(sig, {"signature": sig, "label": _label(i), "category": i.category, "bots": defaultdict(set),
                                    "tasks": set(), "users": set(), "runs": 0, "first": i.created_at,
                                    "last": i.created_at, "known_issues": set(), "outage_runs": 0, "incidents": []})
        g["bots"][i.bot or "–"].add(i.task or "–")
        g["tasks"].add((i.bot, i.task or "–"))
        if u:
            g["users"].add(u)
        g["runs"] += 1
        g["last"] = i.created_at
        if i.known_issue_id:
            g["known_issues"].add(i.known_issue_id)
        if i.dependency_incident_id:
            g["outage_runs"] += 1
        g["incidents"].append(i.id)
    errors = []
    for g in groups.values():
        if len(g["bots"]) < 2 and len(g["tasks"]) < 2:
            continue
        errors.append({
            "signature": g["signature"], "label": g["label"], "category": g["category"],
            "bots": [{"bot": b, "tasks": sorted(t)} for b, t in sorted(g["bots"].items())],
            "bot_count": len(g["bots"]), "task_count": len(g["tasks"]), "users": len(g["users"]), "runs": g["runs"],
            "first": g["first"].isoformat(), "last": g["last"].isoformat(), "outage_runs": g["outage_runs"],
            "known_issues": [_ki(kis.get(k)) for k in sorted(g["known_issues"]) if kis.get(k)],
            "incidents": g["incidents"][-20:]})
    errors.sort(key=lambda e: (-e["bot_count"], -e["task_count"], -e["runs"]))

    # 2. bot × task heat map
    cells: dict[tuple[str, str], dict] = {}
    for i, u in all_rows if not bot else [(i, u) for i, u in all_rows if i.bot == bot]:
        c = cells.setdefault((i.bot or "–", i.task or "–"), {"runs": 0, "users": set(), "kis": set()})
        c["runs"] += 1
        if u:
            c["users"].add(u)
        if i.known_issue_id:
            c["kis"].add(i.known_issue_id)
    heat = [{"bot": b, "task": t, "runs": c["runs"], "users": len(c["users"]), "known_issues": len(c["kis"])}
            for (b, t), c in sorted(cells.items())]

    # 3. shared code: one code fix for several bots
    shared: dict[str, dict] = {}
    for i, u in rows:
        sf = shared_frame(_frames(i), prefixes)
        if not sf:
            continue
        s = shared.setdefault(sf, {"frame": sf, "bots": set(), "tasks": set(), "runs": 0, "users": set(),
                                   "errors": set(), "known_issues": set()})
        s["bots"].add(i.bot)
        s["tasks"].add((i.bot, i.task or "–"))
        s["runs"] += 1
        s["errors"].add(i.exception_type or "?")
        if u:
            s["users"].add(u)
        if i.known_issue_id:
            s["known_issues"].add(i.known_issue_id)
    shared_code = sorted(({"frame": s["frame"], "bots": sorted(s["bots"]), "task_count": len(s["tasks"]),
                           "runs": s["runs"], "users": len(s["users"]), "errors": sorted(s["errors"]),
                           "known_issues": [_ki(kis.get(k)) for k in sorted(s["known_issues"]) if kis.get(k)]}
                          for s in shared.values() if len(s["bots"]) >= 2 or len(s["tasks"]) >= 2),
                         key=lambda s: (-len(s["bots"]), -s["runs"]))

    # 4. same time, same system – external failures of several bots close together, not in a declared outage
    bursts = []
    ext = [(i, u) for i, u in rows if i.category == "EXTERNAL_DEPENDENCY" and not i.dependency_incident_id]
    by_sig: dict[str, list] = defaultdict(list)
    for i, u in ext:
        by_sig[signature(i.exception_type, i.error_message, i.rule_id)].append((i, u))
    for sig, items in by_sig.items():
        start = 0
        for end in range(len(items)):
            while items[end][0].created_at - items[start][0].created_at > timedelta(minutes=BURST_MIN):
                start += 1
            win = items[start:end + 1]
            bots_w = {i.bot for i, _ in win}
            users_w = {u for _, u in win if u}
            if len(bots_w) >= 2 or len(users_w) >= 3:
                b = {"signature": sig, "label": _label(win[0][0]), "bots": sorted(bots_w), "users": len(users_w),
                     "runs": len(win), "from": win[0][0].created_at.isoformat(), "to": win[-1][0].created_at.isoformat(),
                     "rule_id": win[0][0].rule_id, "incidents": [i.id for i, _ in win][-20:]}
                if bursts and bursts[-1]["signature"] == sig and bursts[-1]["from"] == b["from"]:
                    bursts[-1] = b  # the same window grew
                else:
                    bursts.append(b)
    bursts.sort(key=lambda b: b["to"], reverse=True)

    # 5./6. related known issues across bots: suggested pairs + L2's decisions
    decided = links()
    ki_sigs: dict[int, set[str]] = defaultdict(set)
    ki_frames: dict[int, set[str]] = defaultdict(set)
    for i, _ in all_rows:
        if i.known_issue_id:
            ki_sigs[i.known_issue_id].add(signature(i.exception_type, i.error_message, i.rule_id))
            sf = shared_frame(_frames(i), prefixes)
            if sf:
                ki_frames[i.known_issue_id].add(sf)
    suggestions = []
    ids = sorted(k for k in ki_sigs if kis.get(k) and kis[k].status != "dismissed")
    for n, a in enumerate(ids):
        for b in ids[n + 1:]:
            ka, kb = kis[a], kis[b]
            if ka.bot == kb.bot or (bot and bot not in (ka.bot, kb.bot)):
                continue
            same_err = ki_sigs[a] & ki_sigs[b]
            same_code = ki_frames[a] & ki_frames[b]
            if not same_err and not same_code:
                continue
            why = ("same error and the same shared code" if same_err and same_code else
                   "same shared code " + sorted(same_code)[0] if same_code else "same error text")
            d = decided.get(_pair(a, b)) or {}
            suggestions.append({"a": _ki(ka), "b": _ki(kb), "why": why, "strength": "high" if same_code else "medium",
                                "decision": d.get("state", ""), "decided_by": d.get("by", ""), "note": d.get("note", "")})
    suggestions.sort(key=lambda s: (s["decision"] != "", s["strength"] != "high"))

    cross_bot_kis = [_ki(k) for k in kis.values() if k.other_bots and k.status != "dismissed"]
    timeline = sorted({k["id"]: k for e in errors for k in e["known_issues"]}.values(), key=lambda k: k["created"] or "")
    return {"days": days, "since": since.isoformat(), "runs": len(rows), "errors": errors[:100], "heat": heat,
            "shared_code": shared_code[:50], "bursts": bursts[:30], "suggestions": suggestions[:50],
            "timeline": timeline[:60], "legacy_cross_bot": cross_bot_kis,
            "bots": sorted({i.bot for i, _ in all_rows if i.bot})}


def _ki(k: KnownIssue | None) -> dict:
    if k is None:
        return {}
    return {"id": k.id, "bot": k.bot, "title": k.title, "status": k.status, "jira_key": k.jira_key or "",
            "other_bots": list(k.other_bots or []),
            "created": k.first_seen.isoformat() if k.first_seen else None,
            "resolved": k.resolved_at.isoformat() if getattr(k, "resolved_at", None) else None}
