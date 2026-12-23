"""Background worker: create pending Jira tickets, send queued emails, sync Jira status."""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime

from genie_ai.config import get_settings
from genie_ai.integrations import jira
from genie_ai.notify import outbox

log = logging.getLogger(__name__)
TICK_S = 15


class IntegrationWorker:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_sync = 0.0
        self._last_purge = 0.0
        self.status: dict = {"running": False, "last_run": None, "last_result": None, "last_error": None,
                             "last_sync": None, "last_sync_result": None}

    def run_once(self, force_sync: bool = False) -> dict:
        s = get_settings()
        with self._lock:
            from genie_ai import l2_suggest

            try:  # before the Jira ticket is created, so the ticket carries the suggestion
                result: dict = {"l2_suggestions": l2_suggest.fill_pending()}
            except Exception as e:  # noqa: BLE001 – advice must never block tickets
                result = {"l2_suggestions": {"error": type(e).__name__}}
            result["jira"] = jira.process_pending()
            if s.jira_enabled and (force_sync or time.time() - self._last_sync >= s.jira_sync_interval_s):
                self._last_sync = time.time()
                result["sync"] = jira.sync()
                from genie_ai import known_issues

                result["known_issue_digest"] = known_issues.digest()
                self.status.update(last_sync=datetime.now(UTC).isoformat(), last_sync_result=result["sync"])
            from genie_ai import known_issues as _ki

            result["known_issue_fix_check"] = _ki.finalize()  # fix released + everyone reran → resolved
            try:  # pending incidents: expire after WAIT_DAYS, then tell GenieGuard each user's open tasks (FR-23)
                from genie_ai.intake import lifecycle as _lc
                from genie_ai.intake import user_open

                _lc.expire_waiting()
                from genie_ai import long_runs as _lr

                result["long_runs"] = _lr.check()  # runs that stopped reporting → LOST
                result["user_open"] = user_open.publish()
                from genie_ai.notify import events as _ev

                result["add_me_digest"] = _ev.add_me_digest()
            except Exception as e:  # noqa: BLE001 – never stop the worker for this
                result["user_open"] = {"error": type(e).__name__}
            try:  # knowledge base: Jira sources on their schedule (Knowledge → Sources), one sync at a time
                from genie_ai.kb import service as kb_service

                result["kb_sync"] = kb_service.start_due_syncs()
            except Exception as e:  # noqa: BLE001 – never stop the worker for this
                result["kb_sync"] = {"error": type(e).__name__}
            if s.jira_enabled:  # Users Affected / Log File Path(s) of our tickets, at most once a minute each
                try:
                    result["jira_descriptions"] = jira.refresh_descriptions()
                except Exception as e:  # noqa: BLE001 – never stop the worker for this
                    result["jira_descriptions"] = {"error": type(e).__name__}
            from genie_ai.api.routers.pilot import maybe_send_daily_report

            result["daily_report"] = maybe_send_daily_report()
            from genie_ai import ai_log, health

            try:  # cheap connection checks every 5 min; GPT/embeddings judged from real use only
                result["health"] = health.run_checks()
            except Exception as e:  # noqa: BLE001 – health checks must never stop the worker
                result["health"] = {"error": type(e).__name__}
            if time.time() - self._last_purge >= 86400:
                self._last_purge = time.time()
                result["ai_calls_purged"] = ai_log.purge()
            result["email"] = outbox.dispatch()  # last, so emails queued above go out in the same tick
            self.status.update(last_run=datetime.now(UTC).isoformat(), last_result=result, last_error=None)
            return result

    def _loop(self) -> None:
        while not self._stop.is_set():
            from genie_ai import secrets

            if secrets.waiting_for_sign_in():  # no credentials before the first console sign-in: stay quiet
                self.status["waiting"] = "waiting for the first console sign-in"
                self._stop.wait(5)
                continue
            self.status.pop("waiting", None)
            try:
                self.run_once()
            except Exception as e:  # noqa: BLE001 – Jira / Exchange down: retry next tick
                self.status["last_error"] = f"{type(e).__name__}: {str(e)[:300]}"
                log.warning("integration worker: %s", self.status["last_error"])
            self._stop.wait(TICK_S)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="integrations", daemon=True)
        self._thread.start()
        self.status["running"] = True

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)
        self.status["running"] = False


worker = IntegrationWorker()
