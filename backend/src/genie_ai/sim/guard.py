"""What GenieGuard does on the user's PC, played against the real Genie Pulse through S3.

GenieGuard mode (the future flow, docs/GENIEGUARD_REQUIREMENTS.md):
    incidents/incoming/<run>/log.txt, then meta.json  →  wait for incidents/status/<run>.json  →  window
    Rerun → outcome/<failed run>.json (and a new upload if it fails again) · Raise ticket → submitted/<run>.json
Bot log mode (today's flow): BOT_LOG/IM_SIM/<task>/<yyyy>/<Month>/<user>_Log_<ddMonyyyy hh.mm.ss_AM>.txt,
    then Log intake → Fetch logs → Simulator folder → Scan → Process in the console.

S3 is reached with the service's own settings and storage connector (.env + Genie Auth passkeys), so no new secrets.
Refuses to run when GENIE_ENV is prod.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from genie_ai.sim import scenarios as sc


class SimError(RuntimeError):
    pass


def say(text: str = "") -> None:
    print(text, flush=True)


class State:
    """What the simulator wrote (for 'sim rerun' and 'sim cleanup'). Kept in the data folder, never in Git."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            self.data = {"runs": []}

    def add(self, **run) -> dict:
        run.setdefault("at", datetime.now(UTC).isoformat())
        self.data["runs"].append(run)
        self.save()
        return run

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=1), "utf-8")

    def last_failed(self, user: str, task: str | None, mode: str) -> dict | None:
        for r in reversed(self.data["runs"]):
            if r["user"] == user and r["mode"] == mode and r.get("failed") and (not task or r["task"] == task):
                return r
        return None


class Guard:
    def __init__(self, *, interactive: bool = True, poll_here: bool | None = None, hang_s: int = 30,
                 speed: float = 0.25, wait_s: int = 120, ignore_shadow: bool = False):
        from genie_ai import secrets
        from genie_ai.config import get_settings
        from genie_ai.connectors.storage import get_log_store, get_store
        from genie_ai.intake import log_scan

        self.settings = s = get_settings()
        if s.env not in ("dev", "uat"):
            raise SimError(f"GENIE_ENV is '{s.env}' – the simulator only runs in DEV or UAT")
        secrets.restore_login_psid()  # Genie Auth (login_user mode): the newest console session's user
        secrets.refresh()
        self.store = get_store(s)  # service bucket: incidents/ and status/
        self.log_store = get_log_store(s)  # bot log bucket: BOT_LOG/IM_SIM/
        self.sim_base = log_scan.sim_prefix(s)
        self.interactive, self.hang_s, self.speed, self.wait_s = interactive, hang_s, speed, wait_s
        self.ignore_shadow = ignore_shadow
        self.poll_here = (not s.intake_enabled) if poll_here is None else poll_here
        self.work = Path(s.data_dir) / "genieguard_sim"
        self.state = State(self.work / "state.json")

    # ── the bot run on the PC ───────────────────────────────────────────────────────────────────
    def run_bot(self, lines: list[sc.Line], task: str, user: str, mode: str, end: str,
                on_line=None, on_hang=None, bot: str = sc.BOT, hang_s: int | None = None) -> dict:
        """Writes the log line by line into a local 'task folder', like the bot does; GenieGuard watches it."""
        run_id = uuid.uuid4().hex
        start = datetime.now().replace(microsecond=0)
        folder = self.work / "tasks" / run_id
        folder.mkdir(parents=True, exist_ok=True)
        log_path = folder / "log.txt"
        text = sc.render(sc.header(task, user, mode, bot) + lines, start)
        say(f"  ▶ {bot} · {task} · user {user} · run {run_id[:8]}")
        with log_path.open("w", encoding="utf-8") as f:
            for ln in text:
                f.write(ln + "\n")
                f.flush()
                if on_line:
                    on_line(ln)
                if self.speed and not ln.startswith("   "):
                    time.sleep(self.speed)
        failure_type, exit_code, limit = "", 0, hang_s or self.hang_s
        if end == "hang":  # the bot stops writing; GenieGuard notices the silence (FR-5)
            size = log_path.stat().st_size
            for left in range(limit, 0, -1):
                if on_hang:
                    on_hang(left)
                else:
                    print(f"\r  … no log activity – GenieGuard stops the bot in {left:2d} s ", end="", flush=True)
                time.sleep(1)
                if log_path.stat().st_size != size:
                    break
            say("\r  ■ GenieGuard stopped the bot: no log activity for "
                f"{limit} s (failure type HANG)          ")
            failure_type, exit_code = "HANG", -1
        elif end in ("long", "longfail"):  # FR-25/26: silent but busy – report it as a long run, never stop it
            failure_type, exit_code = self._long_run(run_id, log_path, start, bot, task, user, mode, limit, end,
                                                     on_hang)
        elif end in ("error", "partial"):
            failure_type, exit_code = "ERROR_EXIT", 2 if end == "partial" else 1
        return {"run_id": run_id, "log": log_path.read_bytes(), "bot": bot, "task": task, "user": user, "mode": mode,
                "failure_type": failure_type, "exit_code": exit_code, "last_step": sc.last_step(lines),
                "write_step": sc.write_step_reached(lines), "started_at": start.astimezone().isoformat(),
                "ended_at": datetime.now().astimezone().replace(microsecond=0).isoformat()}

    def _long_run(self, run_id: str, log_path, start: datetime, bot: str, task: str, user: str, mode: str,
                  busy_s: int, end: str, on_busy=None, every_s: int = 3) -> tuple[str, int]:
        """The bot works through a large input without logging (its UI thread is busy, so the window says
        Not Responding). GenieGuard sees the CPU busy, does not stop it, and rewrites incidents/watch/<run_id>.json."""
        key = f"incidents/watch/{run_id}.json"
        lines_now = len(log_path.read_text(encoding="utf-8").splitlines())
        say(f"  … busy, no new log line – GenieGuard reports a long run every {every_s} s (5 min in real life)")

        def report(phase: str, silent_s: float) -> None:
            doc = {"schema": 1, "run_id": run_id, "bot": bot, "task": task, "bot_version": sc.VERSION, "user_id": user,
                   "machine": "PC-SIM-01", "mode": mode, "started_at": start.astimezone().isoformat(),
                   "utc_offset": datetime.now().astimezone().strftime("%z"),
                   "updated_at": datetime.now().astimezone().replace(microsecond=0).isoformat(), "phase": phase,
                   "minutes_running": round((datetime.now() - start).total_seconds() / 60, 1),
                   "silent_minutes": round(silent_s / 60, 1), "busy": True, "cpu_seconds_recent": round(every_s * 0.9, 1),
                   "lines": lines_now, "last_step": "Creating ICON records",
                   "progress": "20000 / 20000" if phase == "completed" else "", "processes": [bot, "EXCEL"],
                   "simulated": True}
            self.store.put(key, json.dumps(doc, indent=1).encode())

        quiet_from = time.time()
        for left in range(busy_s, 0, -1):
            if on_busy:
                on_busy(left)
            else:
                print(f"\r  … busy (CPU in use), log silent – finishes in {left:3d} s ", end="", flush=True)
            if (busy_s - left) % every_s == 0:
                report("long_run", time.time() - quiet_from)
            time.sleep(1)
        tail = ([sc.Line("INFO", "Processed 20000 / 20000"), sc.Line("INFO", "Bot Run Completed")] if end == "long" else
                [sc.Line("ERROR", "System.TimeoutException: The ICON session expired while records were being created.",
                         [f"at Genie.{bot}.IconWriter.SaveBatch(IList`1 rows) in IconWriter.cs:line 311"])])
        with log_path.open("a", encoding="utf-8") as f:
            for ln in sc.render(tail, datetime.now().replace(microsecond=0)):
                f.write(ln + "\n")
        self.state.add(run_id=run_id, parent=None, scenario="long-run", user=user, task=task, bot=bot, mode="guard",
                       failed=False, keys=[key])  # the failure (long-fail) is added by upload()
        if end == "long":
            report("completed", 0)
            say(f"\r  ✔ finished after a long run – final report sent ({key[:30]}…)          ")
            return "", 0
        say("\r  ■ the long run ended in an error – uploaded with the same run ID          ")
        return "ERROR_EXIT", 1

    # ── GenieGuard → Genie Pulse ────────────────────────────────────────────────────────────────
    def upload(self, run: dict, parent: str | None, scenario: str) -> list[str]:
        rid = run["run_id"]
        meta = {"run_id": rid, "parent_run_id": parent, "bot": run.get("bot", sc.BOT), "task": run["task"],
                "bot_version": sc.VERSION, "user_id": run["user"], "machine": "PC-SIM-01", "mode": run["mode"],
                "failure_type": run["failure_type"], "exit_code": run["exit_code"], "last_step": run["last_step"],
                "write_step_reached": run["write_step"], "started_at": run["started_at"],
                "ended_at": run["ended_at"], "simulated": True,
                "utc_offset": datetime.now().astimezone().strftime("%z")}  # the PC's zone (FR-24)
        keys = [f"incidents/incoming/{rid}/log.txt", f"incidents/incoming/{rid}/meta.json"]
        self.store.put(keys[0], run["log"], "text/plain")  # log first …
        self.store.put(keys[1], json.dumps(meta, indent=1).encode())  # … meta.json last: "upload complete"
        say(f"  ⇧ uploaded the log and meta.json → incidents/incoming/{rid[:8]}…/")
        self.state.add(run_id=rid, parent=parent, scenario=scenario, user=run["user"], task=run["task"],
                       bot=run.get("bot", sc.BOT), mode="guard", failed=True, keys=[*keys, f"incidents/status/{rid}.json"])
        return keys

    def fetch_status(self, run_id: str) -> dict | None:
        if self.poll_here:  # Genie Pulse's background poller is off (GENIE_INTAKE_ENABLED=false): poll from here
            from genie_ai.intake.poller import poller
            from genie_ai.kb.service import ensure_index_loaded

            try:
                ensure_index_loaded()
            except Exception:  # noqa: BLE001 – the KB is optional for the demo
                pass
            poller.poll_once()
        key = f"incidents/status/{run_id}.json"
        if not self.store.exists(key):
            return None
        return json.loads(self.store.get(key))

    def open_on_server(self, user_id: str) -> list[dict]:
        """FR-23: the user's open incidents per task, as Genie Pulse publishes them (incidents/users/<id>/open.json)."""
        from genie_ai.intake.user_open import key_for

        try:
            if self.store.exists(key_for(user_id)):
                return list(json.loads(self.store.get(key_for(user_id))).get("tasks") or [])
        except Exception:  # noqa: BLE001 – no file / unreadable: nothing known on the server
            pass
        return []

    def wait_status(self, run_id: str) -> dict | None:
        say("  … waiting for Genie Pulse's answer" + (" (polling from the simulator)" if self.poll_here else ""))
        t0 = time.time()
        while time.time() - t0 < self.wait_s:
            doc = self.fetch_status(run_id)
            if doc is not None:
                say(f"  ✓ answer after {time.time() - t0:.0f} s")
                return doc
            time.sleep(3)
        say("  ✗ no answer – is Genie Pulse running with GENIE_INTAKE_ENABLED=true? Or click Poll now on "
            "Log intake → Fetch logs, or use --poll-here.")
        return None

    def put_json(self, key: str, doc: dict, run_id: str) -> None:
        self.store.put(key, json.dumps(doc, indent=1).encode())
        runs = [r for r in self.state.data["runs"] if r["run_id"] == run_id] or self.state.data["runs"][-1:]
        if runs:
            runs[-1].setdefault("keys", []).append(key)
            self.state.save()
        if self.poll_here:  # hand the file to Genie Pulse straight away, as its poller would
            from genie_ai.intake.poller import poller

            poller.poll_once()

    def submit_ticket(self, run: dict, comments: str = "", urgency: str = "normal") -> None:
        self.put_json(f"incidents/submitted/{run['run_id']}.json",
                      {"run_id": run["run_id"], "user_id": run["user"], "comments": comments, "urgency": urgency},
                      run["run_id"])
        say("  ⇧ ticket requested (submitted/…json)")

    def outcome(self, failed_run_id: str, result: str, rerun_id: str | None = None, exit_code: int = 0) -> None:
        self.put_json(f"incidents/outcome/{failed_run_id}.json",
                      {"run_id": failed_run_id, "result": result, "rerun_run_id": rerun_id, "trigger": "user",
                       "exit_code": exit_code}, failed_run_id)
        say(f"  ⇧ outcome '{result}' for run {failed_run_id[:8]}")

    # ── one user's run, start to finish ─────────────────────────────────────────────────────────
    def down_systems(self, task: str, bot: str = sc.BOT) -> list[dict]:
        """status/dependencies.json: the systems this bot task uses that are down right now (FR-14)."""
        try:
            doc = json.loads(self.store.get("status/dependencies.json"))
        except Exception:  # noqa: BLE001 – no file yet: nothing is down
            return []
        return [d for d in doc.get("dependencies", []) if d.get("status") in ("OPEN", "SUSPECTED")
                and (not d.get("used_by_bots") or bot in d["used_by_bots"] or f"{bot}/{task}" in d["used_by_bots"])]

    def preflight(self, task: str, bot: str = sc.BOT) -> bool:
        """FR-14: read status/dependencies.json before starting; don't start a bot whose system is down."""
        down = self.down_systems(task, bot)
        for d in down:
            say(f"  ⚠ pre-flight: {d['name']} is {d['status']} – {d.get('message') or 'not available'}")
        return not down

    def play(self, s: sc.Scenario, user: str, *, action: str | None = None, rerun: str | None = None,
             mode: str = "guard", popup: bool | None = None, check_systems: bool = True) -> None:
        task = s.task_for(user)
        if check_systems and mode == "guard" and not self.preflight(task):
            say("  ■ GenieGuard did not start the task (system down). Run it again once the outage is closed, "
                "or add --no-preflight.")
            return
        run = self.run_bot(s.lines, task, user, s.mode, s.end)
        if mode == "botlog":
            self.write_botlog(run, s)
            return
        if not s.guard_uploads:
            say("  ✓ the run worked – GenieGuard uploads nothing" +
                (" (its [WARN] lines reach Genie Pulse through the bot log: use --mode botlog)" if
                 any(ln.level == "WARNING" for ln in s.lines) else ""))
            return
        self.upload(run, None, s.key)
        self.after_upload(run, s, action=action, rerun=rerun, popup=popup)

    def after_upload(self, run: dict, s: sc.Scenario, *, action: str | None, rerun: str | None,
                     popup: bool | None) -> None:
        show = self.interactive if popup is None else popup
        if run["mode"] == "unattended":  # FR-16 / UX-9: no window; Genie Pulse requests the ticket itself
            doc = self.wait_status(run["run_id"])
            if doc:
                t = doc.get("ticket") or {}
                say(f"  ◦ unattended: no window. Answer: {doc.get('title', '')}"
                    + (" · ticket requested automatically" if t.get("auto_submit") else ""))
            return
        if show:
            from popup import show as show_window  # tools/genieguard_sim (command line only)

            doc_box: dict = {}

            def fetch() -> dict | None:
                d = self.fetch_status(run["run_id"])
                if d is not None:
                    doc_box["doc"] = d
                    if d.get("shadow") and not self.ignore_shadow:
                        return {"_shadow": True}  # UX-8: the user sees nothing in shadow mode – close the window
                return d

            choice = show_window(f"{sc.BOT} · {run['task']}", fetch, write_step=run["write_step"], wait_s=self.wait_s,
                                 sim_note="SIMULATOR")
            doc = doc_box.get("doc")
        else:
            doc = self.wait_status(run["run_id"])
            if doc is None:
                return
            choice = {"action": {"rerun-ok": "rerun", "rerun-fail": "rerun"}.get(action or s.action, action or s.action),
                      "comments": "Simulated – raised from the GenieGuard simulator", "urgency": "normal"}
        if doc is not None:
            say(f"  ◦ answer: {doc.get('title', '')}  [{doc.get('answered_by') or doc.get('source', '')}]")
            if doc.get("shadow") and not self.ignore_shadow:
                say("  ◦ shadow mode: the user sees nothing (Admin → Pilot control → Live to show the window)")
                return
        act = choice["action"]
        if act == "ticket":
            self.submit_ticket(run, choice.get("comments", ""), choice.get("urgency", "normal"))
        elif act == "rerun":
            result = rerun or ("fail" if (action or s.action) == "rerun-fail" else "ok")
            self.rerun(run, s, result, popup=popup)
        else:
            self.outcome(run["run_id"], "not_rerun")

    def rerun(self, failed: dict, s: sc.Scenario, result: str = "ok", popup: bool | None = None) -> None:
        say(f"  ↻ rerun of {failed['run_id'][:8]} ({'works' if result == 'ok' else 'fails again'})")
        lines = sc.clean_lines(failed["task"]) if result == "ok" else s.lines
        run = self.run_bot(lines, failed["task"], failed["user"], "attended", "clean" if result == "ok" else s.end)
        if result == "ok":  # a clean rerun is not uploaded; the outcome file says it worked
            self.outcome(failed["run_id"], "success", run["run_id"], 0)
            self.state.add(run_id=run["run_id"], parent=failed["run_id"], scenario=s.key, user=failed["user"],
                           task=failed["task"], mode="guard", failed=False, keys=[])
            return
        self.upload(run, failed["run_id"], s.key)
        self.outcome(failed["run_id"], "failed", run["run_id"], run["exit_code"])
        if self.interactive if popup is None else popup:
            self.after_upload(run, s, action="close", rerun=None, popup=popup)
        else:
            self.wait_status(run["run_id"])

    def check_fixes(self, users: list[str] | None = None, result: str = "ok", popup: bool | None = None) -> int:
        """What GenieGuard does when the wrapper starts: re-read the answer for this user's unresolved failed runs.
        When Genie Pulse says a fix is ready (Jira In Testing or Done) it shows that and offers the rerun."""
        rerun_of = {r.get("parent") for r in self.state.data["runs"] if r.get("parent")}
        latest: dict[tuple, dict] = {}
        for r in self.state.data["runs"]:
            if r["mode"] == "guard" and r.get("failed") and r["run_id"] not in rerun_of \
                    and (not users or r["user"] in users):
                latest[(r["user"], r["task"])] = r
        found = 0
        for (user, task), r in latest.items():
            if self.poll_here:
                self.fetch_status(r["run_id"])  # let Genie Pulse catch up first
            key = f"incidents/status/{r['run_id']}.json"
            try:
                doc = json.loads(self.store.get(key))
            except Exception:  # noqa: BLE001 – no answer for this run
                continue
            if doc.get("state") != "FIX_READY":
                continue
            found += 1
            s = sc.BY_KEY.get(r["scenario"]) or sc.SCENARIOS[1]
            say(f"  ✉ GenieGuard for user {user} · {task}: {doc.get('title', '')}")
            show = self.interactive if popup is None else popup
            if show:
                from popup import show as show_window  # tools/genieguard_sim (command line only)

                choice = show_window(f"{sc.BOT} · {task}", lambda d=doc: d, write_step=False, wait_s=self.wait_s,
                                     sim_note="SIMULATOR")
                if choice.get("action") != "rerun":
                    say("  ◦ the user did not rerun yet")
                    continue
            self.rerun({"run_id": r["run_id"], "task": task, "user": user, "write_step": False}, s, result,
                       popup=popup)
        if not found:
            say("  ◦ no fix ready yet – is the Jira ticket In Testing (or Done)? Click 'Check Jira now' on the "
                "known issue, or wait for the next Jira check.")
        return found

    def rerun_last(self, user: str, task: str | None, result: str, mode: str = "guard") -> None:
        last = self.state.last_failed(user, task, mode)
        if last is None:
            raise SimError(f"no failed {mode} run of user {user}{' in ' + task if task else ''} – run a scenario first")
        s = sc.BY_KEY.get(last["scenario"]) or sc.SCENARIOS[1]
        if mode == "botlog":
            lines = sc.clean_lines(last["task"]) if result == "ok" else s.lines
            run = self.run_bot(lines, last["task"], user, "attended", "clean" if result == "ok" else s.end)
            self.write_botlog(run, s)
            return
        self.rerun({"run_id": last["run_id"], "task": last["task"], "user": user, "write_step": False}, s, result)

    # ── bot log mode (today's flow) ─────────────────────────────────────────────────────────────
    def write_botlog(self, run: dict, s: sc.Scenario) -> str:
        t = datetime.fromisoformat(run["started_at"])
        name = f"{run['user']}_Log_{t:%d%b%Y %I.%M.%S_%p}.txt"
        key = f"{self.sim_base}{run['task']}/{t:%Y}/{t:%B}/{name}"
        self.log_store.put(key, run["log"], "text/plain")
        self.state.add(run_id=run["run_id"], scenario=s.key, user=run["user"], task=run["task"], mode="botlog",
                       failed=bool(run["failure_type"]), log_keys=[key])
        say(f"  ⇧ bot log written → {key}")
        say("    In the console: Log intake → Fetch logs → folder 'Simulator' → Scan → Process")
        return key

    # ── cleanup ─────────────────────────────────────────────────────────────────────────────────
    def cleanup(self) -> dict:
        done, left = 0, []
        for r in self.state.data["runs"]:
            for store, keys in ((self.store, r.get("keys", [])), (self.log_store, r.get("log_keys", []))):
                for k in keys:
                    if _delete(store, k):
                        done += 1
                    else:
                        left.append(k)
        self.state.data["runs"] = []
        self.state.save()
        return {"deleted": done, "not_deleted": left}


def _delete(store, key: str) -> bool:
    """The storage contract has no delete: use the connector's delete or its S3 client if it has one."""
    try:
        if hasattr(store, "delete"):
            store.delete(key)
            return True
        client, bucket = getattr(store, "s3", None) or getattr(store, "client", None), getattr(store, "bucket", None)
        if client is not None and bucket:
            client.delete_object(Bucket=bucket, Key=getattr(store, "prefix", "") + key)
            return True
        root = getattr(store, "root", None)  # local folder store (laptop)
        if root is not None:
            Path(root, key).unlink(missing_ok=True)
            return True
    except Exception:  # noqa: BLE001 – reported as not deleted
        return False
    return False
