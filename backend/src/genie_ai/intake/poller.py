"""Background pollers for the S3 mailbox.

* incoming: ``incidents/incoming/<run_id>/meta.json`` + ``log.txt`` written by GenieGuard.
  GenieGuard uploads log.txt FIRST and meta.json LAST, so meta.json marks a complete upload.
* log fallback (optional): end-of-run logs in the log bucket, ``BOT_LOG/<bot>/<task>/<year>/<month>/<file>``
  (GENIE_LOG_KEY_PATTERN), for machines without GenieGuard. These runs get an incident but no status file (nobody is waiting for an answer).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import UTC, datetime, timedelta

from genie_ai import bot_tasks, secrets
from genie_ai.config import get_settings
from genie_ai.connectors.storage import get_log_store, get_store
from genie_ai.contracts import ObjectStore
from genie_ai.db import IntakeObject, session_scope
from genie_ai.intake import lifecycle
from genie_ai.intake.followup import poll_outcomes, poll_submissions
from genie_ai.intake.log_keys import FolderCache, LogKeyPattern, default_bot, relative_key
from genie_ai.intake.log_outcome import classify
from genie_ai.intake.log_text import decode_log
from genie_ai.intake.processor import IntakeError, process_run, validate_run_id

log = logging.getLogger("genie_ai.intake")
INCOMING = "incidents/incoming/"
WATCH = "incidents/watch/"  # long runs: GenieGuard rewrites incidents/watch/<run_id>.json every few minutes
MAX_WATCH_BYTES = 64 * 1024
MAX_META_BYTES = 64 * 1024


def _seen(key: str, etag: str, max_attempts: int) -> bool:
    with session_scope() as s:
        o = s.get(IntakeObject, key)
        if o is None:
            return False
        if o.status in ("done", "skipped") and (not etag or o.etag == etag or o.kind not in ("log", "watch", "outcome")):
            return True
        return o.status == "failed" and o.attempts >= max_attempts


def _mark(key: str, kind: str, status: str, etag: str = "", run_id: str = "", error: str = "") -> None:
    with session_scope() as s:
        o = s.get(IntakeObject, key)
        if o is None:
            o = IntakeObject(key=key, kind=kind, attempts=0)
            s.add(o)
        o.status, o.etag, o.run_id, o.error = status, etag, run_id, error[:2000]
        o.attempts = (o.attempts or 0) + 1


def poll_incoming(store: ObjectStore) -> dict:
    settings = get_settings()
    objects = {o.key: o for o in store.list(INCOMING)}
    done = failed = 0
    for key, obj in objects.items():
        if not key.endswith("/meta.json"):
            continue
        run_id = key[len(INCOMING):-len("/meta.json")]
        marker = f"incoming/{run_id}"
        if _seen(marker, obj.etag, settings.intake_max_attempts):
            continue
        try:
            validate_run_id(run_id)
            meta = json.loads(store.get(key, MAX_META_BYTES))
            if not isinstance(meta, dict):
                raise IntakeError("meta.json is not an object")
            if meta.get("run_id") and meta["run_id"] != run_id:
                raise IntakeError("meta.json run_id does not match the folder")
            log_key = f"{INCOMING}{run_id}/log.txt"
            log_bytes = store.get(log_key, settings.intake_max_log_bytes) if log_key in objects else b""
            process_run(run_id, meta, log_bytes, origin="guard", source_key=key, store=store)
            _mark(marker, "incoming", "done", obj.etag, run_id)
            done += 1
        except Exception as e:  # noqa: BLE001 – one bad upload must not stop the poller
            log.warning("incoming %s failed: %s", run_id, type(e).__name__)
            _mark(marker, "incoming", "failed", obj.etag, run_id, f"{type(e).__name__}: {e}")
            failed += 1
    return {"processed": done, "failed": failed}


def poll_watch(store: ObjectStore) -> dict:
    """Long runs (busy, silent log): each rewrite of a watch file is one report – see genie_ai.long_runs."""
    from genie_ai import long_runs

    settings = get_settings()
    done = failed = 0
    for obj in store.list(WATCH):
        if not obj.key.endswith(".json"):
            continue
        run_id = obj.key[len(WATCH):-len(".json")]
        marker = f"watch/{run_id}"
        if _seen(marker, obj.etag, settings.intake_max_attempts):
            continue
        try:
            validate_run_id(run_id)
            doc = json.loads(store.get(obj.key, MAX_WATCH_BYTES))
            if not isinstance(doc, dict) or (doc.get("run_id") and doc["run_id"] != run_id):
                raise IntakeError("watch file does not match its run")
            long_runs.ingest(run_id, doc)
            _mark(marker, "watch", "done", obj.etag, run_id)
            done += 1
        except Exception as e:  # noqa: BLE001
            log.warning("watch %s failed: %s", run_id, type(e).__name__)
            _mark(marker, "watch", "failed", obj.etag, run_id, f"{type(e).__name__}: {e}")
            failed += 1
    return {"processed": done, "failed": failed}


_folders = FolderCache(600)


def poll_logs(store: ObjectStore) -> dict:
    """End-of-run logs in the log bucket: BOT_LOG/<bot>/<task>/<year>/<month>/<user>_Log_<time>.txt.

    Bots and tasks are discovered from the folders; only this month's folders are listed (see log_keys.py).
    """
    settings = get_settings()
    base = settings.intake_log_prefix
    pattern = LogKeyPattern(settings.log_key_pattern)
    _folders.ttl_s = settings.intake_folder_cache_s
    since = datetime.now(UTC) - timedelta(hours=settings.intake_log_lookback_h)
    done = skipped = failed = unmatched = disabled = 0
    prefixes = pattern.scan_prefixes(store, base, datetime.now(UTC), _folders)
    if not prefixes:  # no folder listing from this S3 endpoint – read the files under the prefix directly
        prefixes = [base]
    for prefix in prefixes:
        for obj in store.list(prefix):
            if obj.modified < since or not obj.key.lower().endswith((".log", ".txt")) or "_SIM/" in obj.key:
                continue  # the GenieGuard simulator's folder is read from Fetch logs only
            if _seen(obj.key, obj.etag, settings.intake_max_attempts):
                continue
            lk = pattern.parse(relative_key(obj.key, base))
            if lk is not None and not lk.bot:
                lk.bot = default_bot(base, settings.log_key_pattern)
            if lk is None:
                _mark(obj.key, "log", "skipped", obj.etag, "", "file name does not match GENIE_LOG_KEY_PATTERN")
                unmatched += 1
                continue
            if not bot_tasks.is_enabled(lk.bot, lk.task):
                disabled += 1  # not marked: switching the task back on picks the log up
                continue
            st = process_log(store, obj, lk)
            done += st == "done"
            skipped += st == "skipped"
            failed += st == "failed"
    return {"processed": done, "skipped": skipped, "failed": failed, "unmatched": unmatched,
            "disabled": disabled, "folders": len(prefixes)}


def log_run_id(key: str) -> str:
    return "log-" + hashlib.sha1(key.encode()).hexdigest()[:24]


def _read(store: ObjectStore, key: str, settings, base: str | None = None) -> bytes:
    """Read a listed log. If the connector listed keys relative to the folder, read them by their full key."""
    base = base or settings.intake_log_prefix
    full = base + relative_key(key, base)
    try:
        return store.get(key, settings.intake_max_log_bytes)
    except Exception:
        if full == key:
            raise
        return store.get(full, settings.intake_max_log_bytes)


def process_log(store: ObjectStore, obj, lk, base: str | None = None, simulated: bool = False) -> str:
    """Triage one bot-folder log. Returns done | skipped (no error in it) | failed. Marks it, never raises.
    `base`/`simulated`: logs from the GenieGuard simulator folder (BOT_LOG/IM_SIM/, DEV/UAT only)."""
    settings = get_settings()
    run_id = log_run_id(obj.key)
    try:
        data = _read(store, obj.key, settings, base)
        outcome = classify(decode_log(data), bot=lk.bot, task=lk.task)
        if not outcome.is_error:  # clean, or [WARN] only: the run worked – warnings become code findings for L2
            bot_tasks.touch(lk.bot, lk.task)  # a successful run still shows the task is alive
            if outcome.warnings or outcome.data_warnings:
                from genie_ai import code_findings

                code_findings.record(lk.bot, lk.task, lk.user_id, run_id, outcome.warnings)
                code_findings.record(lk.bot, lk.task, lk.user_id, run_id, outcome.data_warnings, kind="data")
            note = "; ".join(x for x in (
                f"completed with {len(outcome.data_warnings)} data warning(s)" if outcome.data_warnings else "",
                "expected error(s) treated as warnings: " + ", ".join(outcome.expected) if outcome.expected else "") if x)
            _mark(obj.key, "log", "skipped", obj.etag, run_id, note)
            lifecycle.settle_from_next_log(lk.bot, lk.task, lk.user_id, run_id, lk.started_at, None, obj.key)  # rerun worked
            lifecycle.supersede_older(lk.bot, lk.task, lk.user_id, run_id, lk.started_at, obj.key,
                                      why="a later run of the task worked")
            return "skipped"
        meta = {"bot": lk.bot, "task": lk.task, "user_id": lk.user_id, "started_at": lk.started_at, "mode": "unknown",
                "uploaded_at": obj.modified.isoformat() if getattr(obj, "modified", None) else "",
                "simulated": simulated}
        inc = process_run(run_id, meta, data, origin="log_fallback", source_key=obj.key, store=store)
        _mark(obj.key, "log", "done", obj.etag, run_id)
        lifecycle.settle_from_next_log(lk.bot, lk.task, lk.user_id, run_id, lk.started_at, getattr(inc, "signature", None)
                                       or "unknown", obj.key)
        lifecycle.supersede_older(lk.bot, lk.task, lk.user_id, run_id, lk.started_at, obj.key,
                                  why="the task ran again")
        return "done"
    except Exception as e:  # noqa: BLE001 – one bad log must not stop the others
        log.warning("log %s failed: %s", run_id, type(e).__name__)
        _mark(obj.key, "log", "failed", obj.etag, run_id, f"{type(e).__name__}: {e}")
        return "failed"


class IntakePoller:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.status: dict = {"running": False, "last_poll": None, "last_result": None, "last_error": None,
                             "polls": 0}

    def poll_once(self) -> dict:
        secrets.refresh()  # Genie Auth values past their cache time are fetched again
        settings = get_settings()
        with self._lock:  # never two polls at once (API "poll now" + background thread)
            result: dict = {}
            if settings.storage_backend != "s3" or settings.s3_bucket:
                store = get_store(settings)
                result.update(watch=poll_watch(store), incoming=poll_incoming(store), outcomes=poll_outcomes(store, _seen, _mark),
                              submitted=poll_submissions(store, _seen, _mark))
                if any((result[k] or {}).get("processed") for k in ("incoming", "outcomes", "submitted")):
                    try:  # FR-23: a new failure or a settled one – tell GenieGuard now, not at the next worker pass
                        from genie_ai.intake import user_open

                        result["user_open"] = user_open.publish(store)
                    except Exception as e:  # noqa: BLE001 – the worker retries
                        log.warning("open.json refresh failed: %s", type(e).__name__)
            else:  # no service bucket yet (no GenieGuard): only the bot log folders are read
                result["genieguard"] = "skipped – GENIE_S3_BUCKET is not set"
            if settings.auto_process_logs:  # DEV/UAT: logs are processed from Fetch logs in the console
                result["logs"] = poll_logs(get_log_store(settings))
                from genie_ai.intake import wrapper_logs

                result["wrapper_logs"] = wrapper_logs.poll(get_log_store(settings))
            self.status.update(last_poll=datetime.now(UTC).isoformat(), last_result=result, last_error=None)
            self.status["polls"] += 1
            return result

    def _loop(self) -> None:
        interval = get_settings().intake_poll_interval_s
        while not self._stop.is_set():
            from genie_ai import secrets

            if secrets.waiting_for_sign_in():  # no credentials before the first console sign-in: stay quiet
                self.status["last_error"] = None
                self.status["waiting"] = "waiting for the first console sign-in"
                self._stop.wait(5)
                continue
            if self.status.pop("waiting", None):  # first sign-in after start: what the start-up skipped
                try:
                    from genie_ai.intake.processor import publish_dependencies

                    publish_dependencies()
                except Exception:  # noqa: BLE001 – S3 down: the next status change publishes it
                    pass
            try:
                from genie_ai.kb.service import ensure_index_loaded

                ensure_index_loaded()  # a failed start-up load (e.g. bucket passkey not yet known) heals itself
            except Exception:  # noqa: BLE001 – never stop the poller for this
                pass
            try:
                self.poll_once()
            except Exception as e:  # noqa: BLE001 – e.g. S3 unreachable; retry next cycle
                self.status["last_error"] = f"{type(e).__name__}: {str(e)[:300]}"
                log.warning("intake poll failed: %s", self.status["last_error"])
            self._stop.wait(interval)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="intake-poller", daemon=True)
        self._thread.start()
        self.status["running"] = True

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)
        self.status["running"] = False


poller = IntakePoller()
