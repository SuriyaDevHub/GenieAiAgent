"""The Genie wrapper's own logs in S3 (Wrapper_logs/<bot>/<year>/<month>/<file>) – FR-33."""

from datetime import UTC, datetime, timedelta

from genie_ai.connectors.storage import LocalStore


def _log(user: str, *lines: str) -> bytes:
    head = ["Genie Wrapper triggered", "Version : Ver. 2.3.0", f"Logged in user : {user}", "Environment : UAT",
            "Bot selected : IM"]
    return "".join(f"12/29/2026 10:00:0{i % 10} AM\t[{'ERROR' if 'Exception' in t else 'INFO'}] : {t};\n"
                   for i, t in enumerate(head + list(lines))).encode()


REFUSED = "Genie.Wrapper.BotAccessException: Bot download refused – user is not entitled to bot 'IM' (403 Forbidden)."


def test_wrapper_logs_by_last_updated_user_from_log_and_no_double_count(tmp_path, monkeypatch):
    from sqlalchemy import select

    from genie_ai.db import Incident, Run, session_scope
    from genie_ai.intake import log_scan, wrapper_logs
    from genie_ai.intake.poller import log_run_id
    from genie_ai.intake.processor import process_run

    store = LocalStore(tmp_path)
    monkeypatch.setattr(log_scan, "get_log_store", lambda s: store)
    today = datetime.now(UTC).date()
    # file names are not reliable: odd names, the user only inside the log
    store.put("Wrapper_logs/IM/2026/December/wrap-a.txt", _log("4520011", "Downloading bot IM", REFUSED), "text/plain")
    store.put("Wrapper_logs/IM/2026/December/wrap-b.txt", _log("4520012", "Downloading bot IM", "Starting bot IM"),
              "text/plain")
    store.put("BOT_LOG/IM/MF Task/2026/December/4520011_Log_x.txt", b"not a wrapper log", "text/plain")

    sc = log_scan.scan(today, today, source="wrapper")
    assert [(t["bot"], t["task"], t["found"], t["new"]) for t in sc["tasks"]] == [("IM", "", 2, 2)]
    found = log_scan.candidates(today, today, source="wrapper")[1]
    assert all(lk.task == "" and lk.bot == "IM" for _, lk in found)

    results = {o.key.rsplit("/", 1)[-1]: wrapper_logs.process(store, o, lk) for o, lk in found}
    assert results == {"wrap-a.txt": "done", "wrap-b.txt": "skipped"}  # only the [ERROR] log is an incident
    rid = log_run_id(next(o.key for o, _ in found if o.key.endswith("wrap-a.txt")))
    with session_scope() as s:
        r, i = s.get(Run, rid), s.scalar(select(Incident).where(Incident.run_id == rid))
        assert (r.origin, r.failure_type, r.user_id, r.task or "", r.bot_version) == ("wrapper_log", "WRAPPER", "4520011",
                                                                                      "", "2.3.0")
        assert i.rule_id == "GENIE_BOT_ACCESS" and i.category == "ACCESS"
    # the second scan finds nothing new
    assert log_scan.scan(today, today, source="wrapper")["totals"]["new"] == 0

    # GenieGuard already reported this launch: the uploaded log is not counted again
    process_run("guardwrap0001", {"bot": "IM", "task": "", "user_id": "4520013", "failure_type": "WRAPPER"},
                _log("4520013", REFUSED))
    store.put("Wrapper_logs/IM/2026/December/wrap-c.txt", _log("4520013", REFUSED), "text/plain")
    o, lk = next((o, lk) for o, lk in log_scan.candidates(today, today, source="wrapper")[1] if o.key.endswith("wrap-c.txt"))
    assert wrapper_logs.process(store, o, lk) == "skipped"
    with session_scope() as s:
        assert s.get(Run, log_run_id(o.key)) is None

    # uploaded again with more lines: only the new lines count (no new error → no new incident)
    store.put("Wrapper_logs/IM/2026/December/wrap-a.txt",
              _log("4520011", "Downloading bot IM", REFUSED) + b"12/29/2026 10:05:00 AM\t[INFO] : Genie Wrapper closed;\n",
              "text/plain")
    o, lk = next((o, lk) for o, lk in log_scan.candidates(today, today, source="wrapper")[1] if o.key.endswith("wrap-a.txt"))
    assert wrapper_logs.process(store, o, lk) == "skipped"


def test_wrapper_log_dates_use_last_modified_and_folder_setting(tmp_path, monkeypatch):
    import os

    from genie_ai.intake import log_scan, wrapper_logs

    store = LocalStore(tmp_path)
    monkeypatch.setattr(log_scan, "get_log_store", lambda s: store)
    store.put("Genie/Wrapper_Logs/OPS/old.txt", _log("4520021", REFUSED), "text/plain")
    old = (datetime.now() - timedelta(days=40)).timestamp()
    os.utime(tmp_path / "Genie/Wrapper_Logs/OPS/old.txt", (old, old))
    store.put("Genie/Wrapper_Logs/OPS/new.txt", _log("4520021", REFUSED), "text/plain")
    try:
        assert wrapper_logs.save_prefix("Genie/Wrapper_Logs", "tester") == "Genie/Wrapper_Logs/"
        today = datetime.now(UTC).date()
        names = [o.key.rsplit("/", 1)[-1] for o, _ in log_scan.candidates(today - timedelta(days=2), today,
                                                                           source="wrapper")[1]]
        assert names == ["new.txt"]
        try:
            wrapper_logs.save_prefix("../etc", "tester")
            raise AssertionError("a folder with .. must be refused")
        except ValueError:
            pass
    finally:
        wrapper_logs.save_prefix("Wrapper_logs", "tester")
