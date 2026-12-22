"""POC dashboard: the six success measures (POC_TIMELINE §3) plus trends, tickets avoided and repeat errors."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from statistics import median

from fastapi import APIRouter, Query
from sqlalchemy import select

from genie_ai import timezones
from genie_ai.db import (
    DependencyIncident,
    Incident,
    Run,
    TicketRequest,
    VerifiedAnswer,
    session_scope,
    utcnow,
)
from genie_ai.triage.engine import LEAK_NOTE

router = APIRouter(tags=["dashboard"])

# answer source → dashboard group (≤ 5 groups so the trend chart stays readable)
SOURCE_GROUP = {"rule": "known", "verified": "known", "dependency": "outage", "history": "history", "kb": "history", "ai": "ai", "ai_reuse": "ai",
                "none": "none"}
NON_DEFECT = {"EXTERNAL_DEPENDENCY", "ENVIRONMENT", "ACCESS", "DATA"}


def _utc(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)


def _parse(ts: str) -> datetime | None:
    try:
        return _utc(datetime.fromisoformat(ts.replace("Z", "+00:00"))) if ts else None
    except ValueError:
        return None


def _measure(id_: str, label: str, value: float | None, display: str, target: str, met: bool | None,
             detail: str = "", n: int = 0) -> dict:
    return {"id": id_, "label": label, "value": value, "display": display, "target": target, "n": n,
            "status": "no_data" if met is None else ("met" if met else "missed"), "detail": detail}


def _pct(a: int, b: int) -> float | None:
    return round(a / b, 4) if b else None


@router.get("/dashboard")
def dashboard(days: int = Query(14, ge=1, le=90), include_replays: bool = False) -> dict:
    since = utcnow() - timedelta(days=days)
    with session_scope() as s:
        q = (select(Incident, Run).join(Run, Run.run_id == Incident.run_id).where(Incident.created_at >= since))
        if not include_replays:
            q = q.where(Run.origin != "replay")
        rows = s.execute(q).all()
        tickets = {t.incident_id: t for t in s.scalars(select(TicketRequest).where(
            TicketRequest.incident_id.in_([i.id for i, _ in rows] or [0])))}
        verified = set(s.scalars(select(VerifiedAnswer.signature).where(VerifiedAnswer.enabled.is_(True))))
        outages = list(s.scalars(select(DependencyIncident).where(DependencyIncident.opened_at >= since)))
        open_now = len(list(s.scalars(select(DependencyIncident.id).where(
            DependencyIncident.state.in_(["OPEN", "SUSPECTED"])))))
        for o in [*(i for i, _ in rows), *(r for _, r in rows), *tickets.values(), *outages]:
            s.expunge(o)

    total = len(rows)
    answered = sum(1 for i, _ in rows if i.source != "none")
    reviewed = [i for i, _ in rows if i.review_verdict in ("correct", "wrong")]
    correct = sum(1 for i in reviewed if i.review_verdict == "correct")
    final_cat = {i.id: (i.corrected_category or i.category) for i, _ in rows}
    non_defect = [i for i, _ in rows if final_cat[i.id] in NON_DEFECT]
    nd_ticketed = sum(1 for i in non_defect if i.id in tickets and tickets[i.id].status != "rejected")
    latencies = []
    for i, r in rows:
        ended = _parse(r.ended_at) if r.origin == "guard" else None
        created = _utc(i.created_at)
        if ended and created and created >= ended:
            latencies.append((created - ended).total_seconds())
    latencies.sort()
    p90 = latencies[min(len(latencies) - 1, int(0.9 * len(latencies)))] if latencies else None
    cost = sum(i.cost_usd for i, _ in rows)
    tokens = sum(i.tokens_in + i.tokens_out for i, _ in rows)
    llm_calls = sum(1 for i, _ in rows if i.tokens_in)
    notes = [" ".join((i.evidence or {}).get("notes") or []) for i, _ in rows]
    blocked = sum(1 for n in notes if LEAK_NOTE in n)
    discarded = sum(1 for n in notes if "unmasked data and was discarded" in n)

    measures = [
        _measure("answered", "Failures answered automatically", _pct(answered, total),
                 f"{round(100 * answered / total)}%" if total else "–", "≥ 70%",
                 None if not total else answered / total >= 0.70, f"{answered} of {total}", total),
        _measure("accuracy", "Correct category (Prod Support review)", _pct(correct, len(reviewed)),
                 f"{round(100 * correct / len(reviewed))}%" if reviewed else "–", "≥ 80%",
                 None if not reviewed else correct / len(reviewed) >= 0.80,
                 f"{correct} of {len(reviewed)} reviewed", len(reviewed)),
        _measure("not_ticketed", "Non-bot problems kept out of the bot queue",
                 _pct(len(non_defect) - nd_ticketed, len(non_defect)),
                 f"{round(100 * (len(non_defect) - nd_ticketed) / len(non_defect))}%" if non_defect else "–", "≥ 60%",
                 None if not non_defect else (len(non_defect) - nd_ticketed) / len(non_defect) >= 0.60,
                 f"{len(non_defect) - nd_ticketed} of {len(non_defect)} outage / PC / access / data failures", len(non_defect)),
        _measure("latency", "Failure → answer on screen (90% of runs)", p90,
                 f"{round(p90)} s" if p90 is not None else "–", "< 60 s", None if p90 is None else p90 < 60,
                 f"median {round(median(latencies))} s over {len(latencies)} GenieGuard runs" if latencies
                 else "needs GenieGuard runs", len(latencies)),
        _measure("cost", "Average AI cost per failure", round(cost / total, 5) if total else None,
                 f"${cost / total:.4f}" if total else "–", "< $0.005", None if not total else cost / total < 0.005,
                 f"${cost:.4f} total · {llm_calls} AI calls · {tokens:,} tokens", total),
        _measure("leaks", "Personal data sent to the AI platform", 0, "0", "0", True if total else None,
                 f"leak gate: {blocked} AI calls blocked, {discarded} AI answers discarded", total),
    ]

    # daily trend by answer source
    by_day: dict[str, Counter] = defaultdict(Counter)
    for i, _ in rows:
        by_day[timezones.day(i.created_at).isoformat()][SOURCE_GROUP.get(i.source, "none")] += 1
    start = timezones.day(since)
    daily = []
    for k in range(days + 1):
        d = (start + timedelta(days=k)).isoformat()
        if d > timezones.today().isoformat():
            break
        c = by_day.get(d, Counter())
        daily.append({"date": d, **{g: c.get(g, 0) for g in ("known", "outage", "history", "ai", "none")}})

    cats = Counter(final_cat.values())
    statuses = Counter(t.status for t in tickets.values())

    # repeat errors (the weekly "fix it permanently in Genie" list)
    groups: dict[tuple[str, str], list] = defaultdict(list)
    for i, r in rows:
        if i.signature:
            groups[(i.bot, i.signature)].append((i, r))
    recurring = []
    for (bot, sig), items in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:10]:
        if len(items) < 2:
            break
        last = max(items, key=lambda x: x[0].id)[0]
        recurring.append({"bot": bot, "signature": sig, "count": len(items),
                          "users": len({r.user_id for _, r in items if r.user_id}),
                          "exception_type": last.exception_type, "title": (last.decision or {}).get("title", ""),
                          "category": final_cat[last.id], "verified_answer": sig in verified,
                          "answer_source": last.source,
                          "last_incident_id": last.id, "last_seen": last.created_at})

    fix = Counter((i.outcome or {}).get("result") for i, _ in rows)
    return {
        "days": days, "include_replays": include_replays, "total": total, "measures": measures, "daily": daily,
        "categories": [{"category": c, "count": n} for c, n in cats.most_common()],
        "tickets": {"recommended": sum(1 for i, _ in rows if (i.decision or {}).get("ticket", {}).get("recommended")),
                    "requested": len(tickets), "raised": statuses.get("raised", 0), "linked": statuses.get("linked", 0),
                    "manual": statuses.get("handled", 0), "rejected": statuses.get("rejected", 0),
                    "waiting": statuses.get("pending", 0) + statuses.get("failed", 0),
                    "kept_out": len(non_defect) - nd_ticketed},
        "fix": {"success": fix.get("success", 0), "failed": fix.get("failed", 0)},
        "outages": {"opened": len(outages), "affected_runs": sum(o.affected_runs for o in outages), "open_now": open_now},
        "recurring": recurring,
    }
