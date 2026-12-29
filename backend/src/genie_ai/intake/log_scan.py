"""Fetch logs (console): scan the bot log folders for a date range, then process them task by task.

DEV/UAT: the Genie team creates error scenarios and their logs sit in older month folders, so the console picks a
date range and processing happens only on click. Pilot/PROD: the last GENIE_INTAKE_SCAN_DAYS days.
Scanning reads only file names (no log content, no AI). Processing runs as one background job at a time.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select

from genie_ai import bot_tasks, secrets
from genie_ai.config import get_settings
from genie_ai.connectors.storage import get_log_store
from genie_ai.db import Incident, IntakeObject, session_scope
from genie_ai.intake.log_keys import LogKeyPattern, default_bot, parse_lenient, relative_key
from genie_ai.intake.poller import _folders, log_run_id, poller, process_log

log = logging.getLogger("genie_ai.intake")
MAX_RANGE_DAYS = 400


def default_range(today: date | None = None) -> tuple[date, date]:
    s = get_settings()
    today = today or datetime.now(UTC).date()
    if s.scan_mode == "recent":
        return today - timedelta(days=max(s.intake_scan_days - 1, 0)), today
    try:
        start = date.fromisoformat(s.intake_scan_from) if s.intake_scan_from else today.replace(day=1)
    except ValueError:
        start = today.replace(day=1)
    return min(start, today), today


def resolve_range(d_from: date | None, d_to: date | None) -> tuple[date, date]:
    """Recent mode always uses the last N days; range mode takes what the console sent (checked)."""
    s = get_settings()
    dflt = default_range()
    if s.scan_mode == "recent":
        return dflt
    d_from, d_to = d_from or dflt[0], d_to or dflt[1]
    if d_from > d_to:
        raise ValueError("'From' is after 'To'")
    if (d_to - d_from).days > MAX_RANGE_DAYS:
        raise ValueError(f"pick at most {MAX_RANGE_DAYS} days")
    return d_from, d_to


def _months(d_from: date, d_to: date) -> list[datetime]:
    out, y, m = [], d_from.year, d_from.month
    while (y, m) <= (d_to.year, d_to.month):
        out.append(datetime(y, m, 1, tzinfo=UTC))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _same(a: str, b: str | None) -> bool:
    return not b or a.strip().lower() == b.strip().lower()


SIM_BOT = "IM"  # the bot the GenieGuard simulator plays


def sim_prefix(s=None) -> str:
    """The GenieGuard simulator's folder: BOT_LOG/IM_SIM/ (prefix BOT_LOG/IM/ or BOT_LOG/ with {bot} in the pattern)."""
    s = s or get_settings()
    if default_bot(s.intake_log_prefix, s.log_key_pattern):
        return s.intake_log_prefix.rstrip("/") + "_SIM/"
    return s.intake_log_prefix + f"{SIM_BOT}_SIM/"


def sim_bot(s=None) -> str:
    return sim_prefix(s).rstrip("/").rsplit("/", 1)[-1][: -len("_SIM")]


def is_sim_key(key: str) -> bool:
    """Simulator logs never count as real logs."""
    return "_SIM/" in key


def sim_allowed(s=None) -> bool:
    return (s or get_settings()).env in ("dev", "uat")


def base_for(source: str, s=None) -> str:
    s = s or get_settings()
    if source in ("wrapper", "wrapper_sim"):
        if source == "wrapper_sim" and not sim_allowed(s):
            raise ValueError("the simulator folder is only read in DEV and UAT")
        from genie_ai.intake import wrapper_logs

        return wrapper_logs.base_for(source)
    if source == "sim":
        if not sim_allowed(s):
            raise ValueError("the simulator folder is only read in DEV and UAT")
        return sim_prefix(s)
    return s.intake_log_prefix


def candidates(d_from: date, d_to: date, bot: str | None = None, task: str | None = None, diag: dict | None = None,
               source: str = "real"):
    """Log files in the range: ([(obj, LogKey)], unmatched_count, folders_listed). File names only.

    `diag` (optional) collects what was looked at, so an empty result can be explained on the page.
    `source="sim"`: the GenieGuard simulator folder (DEV/UAT) – its logs count as the real bot (IM), marked simulated."""
    s = get_settings()
    store = get_log_store(s)
    base = base_for(source, s)
    if source in ("wrapper", "wrapper_sim"):  # Wrapper_logs/<bot>/…: picked by last-modified time, no task
        from genie_ai.intake import wrapper_logs

        found = wrapper_logs.candidates(store, d_from, d_to, bot, source, diag)
        if diag is not None:
            diag.update(store=_describe(store, s))
        return store, found, 0, 1
    if source == "sim":  # <task>/<year>/<month>/<file> under BOT_LOG/IM_SIM/ – the bot is IM
        pattern, fallback_bot = LogKeyPattern(s.log_key_pattern.replace("{bot}/", "")), sim_bot(s)
    else:
        pattern, fallback_bot = LogKeyPattern(s.log_key_pattern), default_bot(s.intake_log_prefix, s.log_key_pattern)
    _folders.ttl_s = s.intake_folder_cache_s
    if not s.strict_file_names:  # DEV/UAT: every file under the folder, whatever the folder layout
        prefixes, flat = [base], True
    else:
        prefixes, flat = pattern.scan_prefixes(store, base, datetime.now(UTC), _folders, months=_months(d_from, d_to)), False
    if not prefixes:  # some S3-compatible stores return no folder list (Delimiter) – read the files directly
        prefixes, flat = [base], True
    found, unmatched, listed, outside = [], 0, 0, 0
    examples: list[str] = []
    raw: list[str] = []  # keys exactly as the connector returned them (digits masked)
    for prefix in prefixes:
        for obj in store.list(prefix):
            if not obj.key.lower().endswith((".log", ".txt")) or (source != "sim" and is_sim_key(obj.key)):
                continue
            listed += 1
            if len(raw) < 2:
                raw.append(re.sub(r"\d", "#", obj.key))
            rel = relative_key(obj.key, base)
            lk = pattern.parse(rel) or (None if s.strict_file_names else parse_lenient(rel, bool(fallback_bot)))
            if lk is None:
                unmatched += 1
                if len(examples) < 3:
                    examples.append(re.sub(r"\d", "#", relative_key(obj.key, base)))  # shape only – no employee ids
                continue
            lk.bot = lk.bot or fallback_bot
            if lk.started_at:
                inside = d_from <= date.fromisoformat(lk.started_at[:10]) <= d_to
            elif lk.period:  # month folder overlaps the range
                inside = f"{d_from:%Y-%m}" <= lk.period <= f"{d_to:%Y-%m}"
            else:
                inside = d_from <= obj.modified.date() <= d_to
            if not inside:
                outside += 1
            elif _same(lk.bot, bot) and _same(lk.task, task):
                found.append((obj, lk))
    if diag is not None:
        top = store.list_folders(base) if hasattr(store, "list_folders") else []
        diag.update(prefix=base, folders_checked=[] if flat else prefixes[:12], folders_total=0 if flat else len(prefixes),
                    files_listed=listed, outside_dates=outside, unmatched_examples=examples, top_level_folders=top[:20],
                    flat_listing=flat, store=_describe(store, s), raw_key_examples=raw)
    return store, found, unmatched, len(prefixes)


def _describe(store, s) -> dict:
    """Where the listing really went (bucket names that came from a passkey stay hidden)."""
    from genie_ai.secrets import from_passkey

    bucket = getattr(store, "bucket", None)
    hidden = from_passkey("s3_log_bucket") or (not s.s3_log_bucket and from_passkey("s3_bucket"))
    return {"type": type(store).__name__, "bucket": "(from passkey)" if hidden and bucket else (bucket or ""),
            "key_prefix": getattr(store, "prefix", ""), "endpoint": s.s3_endpoint_url or ""}


def _states(keys: list[str]) -> dict[str, IntakeObject]:
    out: dict[str, IntakeObject] = {}
    with session_scope() as db:
        for i in range(0, len(keys), 500):
            for o in db.scalars(select(IntakeObject).where(IntakeObject.key.in_(keys[i:i + 500]))):
                db.expunge(o)
                out[o.key] = o
    return out


def _is_new(o: IntakeObject | None, etag: str, max_attempts: int, recheck: bool = False) -> bool:
    if o is None:
        return True
    if recheck and o.status == "skipped":  # "no error in the log" – look again (e.g. after a decoding fix)
        return True
    if o.status in ("done", "skipped"):
        return bool(etag and o.etag and o.etag != etag)  # the file was replaced
    return o.status == "failed" and o.attempts < max_attempts


def scan(d_from: date, d_to: date, bot: str | None = None, task: str | None = None, source: str = "real") -> dict:
    secrets.refresh()
    s = get_settings()
    diag: dict = {}
    _, found, unmatched, folders = candidates(d_from, d_to, bot, task, diag, source)
    states = _states([o.key for o, _ in found])
    rows: dict[tuple[str, str], dict] = {}
    for obj, lk in found:
        r = rows.setdefault((lk.bot, lk.task), {"bot": lk.bot, "task": lk.task, "found": 0, "new": 0, "processed": 0,
                                                 "no_error": 0, "data_warnings": 0, "failed": 0,
                                                 "enabled": bot_tasks.is_enabled(lk.bot, lk.task)})
        r["found"] += 1
        st = states.get(obj.key)
        if _is_new(st, obj.etag, s.intake_max_attempts):
            r["new"] += 1
        elif st.status == "done":
            r["processed"] += 1
        elif st.status == "skipped":
            r["no_error"] += 1
            if (st.error or "").startswith("completed with"):
                r["data_warnings"] += 1  # finished, but the input had problems (shown under Data warnings)
        else:
            r["failed"] += 1
    tasks = sorted(rows.values(), key=lambda r: (r["bot"].lower(), r["task"].lower()))
    new = sum(r["new"] for r in tasks if r["enabled"])
    tokens = new * s.llm_est_tokens_per_call
    cost = tokens * 0.8 / 1e6 * s.llm_price_in_per_1m + tokens * 0.2 / 1e6 * s.llm_price_out_per_1m
    return {"date_from": d_from.isoformat(), "date_to": d_to.isoformat(), "mode": s.scan_mode, "source": source,
            "folders": folders, "unmatched": unmatched, "tasks": tasks, "diagnostics": diag,
            "totals": {k: sum(r[k] for r in tasks) for k in ("found", "new", "processed", "no_error", "data_warnings",
                                                                  "failed")},
            "estimate": {"new_logs": new, "max_ai_calls": new, "max_tokens": tokens, "max_cost_usd": round(cost, 4),
                         "note": "upper bound – logs matched by rules, outages or past answers use no tokens"},
            "limit": s.intake_process_limit}


# ── processing job ──────────────────────────────────────────────────────────────────────────────────────────────
_job_lock = threading.Lock()
job: dict = {"state": "idle"}


def _task_row(rows: dict, bot: str, task: str) -> dict:
    return rows.setdefault(f"{bot}\x00{task}", {"bot": bot, "task": task, "queued": 0, "processed": 0, "no_error": 0,
                                                "failed": 0, "categories": {}, "sources": {}, "tokens": 0,
                                                "cost_usd": 0.0, "incident_ids": []})


def start(d_from: date, d_to: date, bot: str | None, task: str | None, limit: int, actor: str,
          recheck: bool = False, source: str = "real") -> dict:
    with _job_lock:
        if job.get("state") == "running":
            raise RuntimeError("a fetch is already running – wait for it to finish")
        s = get_settings()
        limit = max(1, min(limit or s.intake_process_limit, s.intake_process_limit))
        secrets.refresh()
        store, found, _, _ = candidates(d_from, d_to, bot, task, source=source)
        states = _states([o.key for o, _ in found])
        todo = [(o, lk) for o, lk in sorted(found, key=lambda x: x[1].started_at or x[0].key)
                if _is_new(states.get(o.key), o.etag, s.intake_max_attempts, recheck) and bot_tasks.is_enabled(lk.bot, lk.task)]
        rows: dict = {}
        for _, lk in todo[:limit]:
            _task_row(rows, lk.bot, lk.task)["queued"] += 1
        job.clear()
        job.update(state="running", started_at=datetime.now(UTC).isoformat(), finished_at=None, actor=actor,
                   date_from=d_from.isoformat(), date_to=d_to.isoformat(), bot=bot or "", task=task or "", source=source,
                   total=min(len(todo), limit), done=0, remaining_after=max(len(todo) - limit, 0), error=None,
                   tasks=rows)
        threading.Thread(target=_run, args=(store, todo[:limit], base_for(source, s), source in ("sim", "wrapper_sim"),
                                            source.startswith("wrapper")), name="fetch-logs", daemon=True).start()
        return snapshot()


def _run(store, todo, base: str | None = None, simulated: bool = False, wrapper: bool = False) -> None:
    from genie_ai.intake import wrapper_logs

    try:
        with poller._lock:  # never at the same time as the background poller
            for obj, lk in todo:
                row = _task_row(job["tasks"], lk.bot, lk.task)
                st = (wrapper_logs.process if wrapper else process_log)(store, obj, lk, base, simulated)
                row[{"done": "processed", "skipped": "no_error"}.get(st, "failed")] += 1
                if st == "done":
                    with session_scope() as db:
                        inc = db.scalar(select(Incident).where(Incident.run_id == log_run_id(obj.key)))
                        if inc is not None:
                            row["categories"][inc.category] = row["categories"].get(inc.category, 0) + 1
                            row["sources"][inc.source] = row["sources"].get(inc.source, 0) + 1
                            row["tokens"] += (inc.tokens_in or 0) + (inc.tokens_out or 0)
                            row["cost_usd"] = round(row["cost_usd"] + (inc.cost_usd or 0.0), 5)
                            row["incident_ids"].append(inc.id)
                job["done"] += 1
        job["state"] = "finished"
    except Exception as e:  # noqa: BLE001 – e.g. S3 unreachable mid-way; what was done stays done
        log.warning("fetch logs failed: %s", type(e).__name__)
        job.update(state="failed", error=f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        job["finished_at"] = datetime.now(UTC).isoformat()


def snapshot() -> dict:
    out = {k: v for k, v in job.items() if k != "tasks"}
    tasks = sorted((job.get("tasks") or {}).values(), key=lambda r: (r["bot"].lower(), r["task"].lower()))
    out["tasks"] = [{**r, "incident_ids": r["incident_ids"][-200:]} for r in tasks]
    agg: dict = defaultdict(int)
    for r in tasks:
        for k in ("processed", "no_error", "failed", "tokens"):
            agg[k] += r[k]
    out["totals"] = {**agg, "cost_usd": round(sum(r["cost_usd"] for r in tasks), 4)}
    return out
