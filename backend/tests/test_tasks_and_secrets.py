"""Bot tasks from the log folders, two buckets, and secrets from Genie Auth passkeys."""

import json
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import create_engine, text

from genie_ai import bot_tasks, secrets
from genie_ai.config import get_settings
from genie_ai.connectors.http import set_test_transport
from genie_ai.connectors.storage import LocalStore
from genie_ai.db import BotTask, Incident, Run, _add_missing_columns, init_db, session_scope
from genie_ai.intake.log_keys import LogKeyPattern
from genie_ai.triage.engine import rank_by_task

PATTERN = "{bot}/{task}/{year}/{month}/{user_id}_Log_{started:%d%b%Y %I.%M.%S_%p}.txt"
ERROR_LOG = (b"9/16/2026 11:29:13 AM\t[INFO] : IM Bot triggered\n"
             b"9/16/2026 11:29:20 AM\t[ERROR] : Pricing API returned (503) Service Unavailable\n")


def test_log_key_pattern_reads_bot_task_user_and_time():
    p = LogKeyPattern(PATTERN)
    k = p.parse("IM/DMDS Bond Set-up/2026/September/12345678_Log_16Sep2026 11.29.13_AM.txt")
    assert (k.bot, k.task, k.user_id, k.started_at) == ("IM", "DMDS Bond Set-up", "12345678", "2026-09-16T11:29:13")
    assert p.parse("IM/DMDS Bond Set-up/2026/September/notes.txt") is None
    assert p.parse("IM/2026/September/12345678_Log_16Sep2026 11.29.13_AM.txt") is None


def test_scan_lists_only_this_month_of_every_discovered_task(tmp_path):
    store = LocalStore(tmp_path)
    for key in ["BOT_LOG/IM/DMDS Bond Set-up/2026/September/1_Log_16Sep2026 11.29.13_AM.txt",
                "BOT_LOG/IM/MF Task/2026/August/2_Log_02Aug2026 01.00.00_PM.txt",
                "BOT_LOG/FX/Rates Upload/2026/September/3_Log_01Sep2026 09.00.00_AM.txt"]:
        store.put(key, b"x")
    p = LogKeyPattern(PATTERN)
    assert p.scan_prefixes(store, "BOT_LOG/", datetime(2026, 9, 20, tzinfo=UTC)) == [
        "BOT_LOG/FX/Rates Upload/2026/September/", "BOT_LOG/IM/DMDS Bond Set-up/2026/September/",
        "BOT_LOG/IM/MF Task/2026/September/"]
    # first days of a month: last month's folder too
    assert "BOT_LOG/IM/MF Task/2026/August/" in p.scan_prefixes(store, "BOT_LOG/", datetime(2026, 9, 1, tzinfo=UTC))


def test_poller_triages_logs_per_task_and_skips_disabled_tasks(monkeypatch):
    from genie_ai.connectors.storage import get_store, reset_store
    from genie_ai.intake import poller

    get_settings.cache_clear()
    reset_store()
    init_db()
    store = get_store(get_settings())
    now = datetime.now(UTC)
    folder = f"BOT_LOG/TB/Bond Setup/{now.year}/{now.strftime('%B')}/"
    stamp = now.strftime("%d%b%Y %I.%M.%S_%p")
    store.put(f"{folder}11112222_Log_{stamp}.txt", ERROR_LOG, "text/plain")
    store.put(f"BOT_LOG/TB/Other Task/{now.year}/{now.strftime('%B')}/33334444_Log_{stamp}.txt", ERROR_LOG, "text/plain")
    store.put(f"{folder}readme.txt", ERROR_LOG, "text/plain")
    poller._folders.clear()
    bot_tasks.touch("TB", "Other Task", count_run=False)
    with session_scope() as s:
        s.query(BotTask).filter(BotTask.bot == "TB", BotTask.task == "Other Task").one().enabled = False

    r = poller.poll_logs(store)
    assert (r["processed"], r["disabled"], r["unmatched"]) == (1, 1, 1)
    with session_scope() as s:
        inc = s.query(Incident).filter(Incident.bot == "TB").one()
        run = s.get(Run, inc.run_id)
        assert (inc.task, run.task, run.user_id) == ("Bond Setup", "Bond Setup", "11112222")
        assert s.query(BotTask).filter(BotTask.bot == "TB", BotTask.task == "Bond Setup").one().runs == 1


def test_task_write_steps_override_the_global_list():
    init_db()
    bot_tasks.touch("WS", "Booking", count_run=False)
    s = get_settings()
    assert bot_tasks.markers_for(s, "WS", "Booking") == s.write_step_markers
    with session_scope() as db:
        db.query(BotTask).filter(BotTask.bot == "WS").one().write_step_markers = ["Booking trade"]
    assert bot_tasks.markers_for(s, "WS", "Booking") == ["Booking trade"]


def test_similar_tickets_naming_the_same_task_rank_first():
    hits = [{"jira_key": "A", "score": 0.80, "summary": "[Genie] FX: timeout"},
            {"jira_key": "B", "score": 0.78, "summary": "IM - DMDS Bond Set-up fails with timeout"},
            {"jira_key": "C", "score": 0.79, "summary": "IM MF Task timeout"}]
    ranked = rank_by_task(hits, "IM", "DMDS Bond Set-up", 0.05)
    assert [h["jira_key"] for h in ranked] == ["B", "C", "A"]
    assert ranked[0]["score"] == 0.78 and ranked[0]["match"] == "task" and ranked[1]["match"] == "bot"


def test_new_columns_are_added_to_existing_tables(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path}/old.db")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE runs (run_id VARCHAR(64) PRIMARY KEY, bot VARCHAR(100))"))
    _add_missing_columns(eng)
    with eng.begin() as c:
        cols = {r[1] for r in c.execute(text("PRAGMA table_info(runs)"))}
    assert {"task", "source_key", "user_id"} <= cols


# ── Genie Auth ─────────────────────────────────────────────────────────────────────────
CALLS: list[str] = []


def genie_auth_server(request: httpx.Request) -> httpx.Response:
    CALLS.append(request.url.path)
    if request.url.path.endswith("/GetToken"):
        assert request.url.params["UserPSID"] in ("SVC001", "12345678")
        return httpx.Response(200, json=f"tok-{request.url.params['UserPSID']}-{len(CALLS)}")
    if request.url.path.endswith("/PassValue"):
        if not request.headers.get("Authorization", "").startswith("Bearer tok-"):
            return httpx.Response(401)
        if request.url.params["PassKey"] == "MISSING":
            return httpx.Response(404)
        return httpx.Response(200, text=f"value-of-{request.url.params['PassKey']}",
                              headers={"Content-Type": "text/plain"})
    return httpx.Response(404)


@pytest.fixture
def genie_auth(monkeypatch):
    monkeypatch.setenv("GENIE_GENIE_AUTH_URL", "https://genie-auth.test/api")
    monkeypatch.setenv("GENIE_OPENAM_PASSKEY", "OPENAM_PWD")
    monkeypatch.setenv("GENIE_PASSKEYS", json.dumps({"ai_api_key": "AI_KEY"}))
    CALLS.clear()
    secrets.reset()
    set_test_transport(httpx.MockTransport(genie_auth_server))
    yield monkeypatch
    set_test_transport(None)
    secrets.reset()
    get_settings.cache_clear()


def test_service_psid_fills_secret_settings_without_exposing_them(genie_auth):
    genie_auth.setenv("GENIE_GENIE_AUTH_PSID", "SVC001")
    get_settings.cache_clear()
    s = get_settings()
    assert s.openam_password.get_secret_value() == "value-of-OPENAM_PWD"
    assert s.ai_api_key.get_secret_value() == "value-of-AI_KEY"
    assert CALLS.count("/api/UserAuthData/GetToken") == 1  # one token, reused for both passkeys
    st = secrets.status()
    assert st["source"] == "genie_auth" and {x["state"] for x in st["secrets"]} == {"ok"}
    assert "value-of" not in json.dumps(st)
    get_settings.cache_clear()
    get_settings()  # values come from the client cache: no new Genie Auth calls
    assert len(CALLS) == 3


def test_login_user_psid_waits_for_the_first_sign_in(genie_auth):
    genie_auth.setenv("GENIE_GENIE_AUTH_PSID_MODE", "login_user")
    get_settings.cache_clear()
    s = get_settings()
    assert s.openam_password is None and {x["state"] for x in secrets.status()["secrets"]} == {"waiting"}
    secrets.set_login_psid("12345678")
    assert s.openam_password.get_secret_value() == "value-of-OPENAM_PWD"


def test_failed_passkey_is_reported_and_prod_needs_a_service_psid(genie_auth):
    genie_auth.setenv("GENIE_GENIE_AUTH_PSID", "SVC001")
    genie_auth.setenv("GENIE_PASSKEYS", json.dumps({"ai_api_key": "MISSING"}))
    get_settings.cache_clear()
    s = get_settings()
    assert s.ai_api_key is None
    bad = next(x for x in secrets.status()["secrets"] if x["setting"] == "ai_api_key")
    assert bad["state"] == "error" and "HTTP 404" in bad["error"]
    s.env, s.auth_mode, s.genie_auth_psid_mode = "prod", "trusted_header", "login_user"
    with pytest.raises(RuntimeError, match="service"):
        s.safety_check()
    s.genie_auth_psid_mode, s.passkeys = "service", {"not_a_secret": "X"}
    with pytest.raises(RuntimeError, match="unknown settings"):
        s.safety_check()


def test_bots_api_lists_tasks_and_manager_can_edit():
    from fastapi.testclient import TestClient

    from genie_ai.api.main import create_app

    init_db()
    bot_tasks.touch("API", "Upload", count_run=False)
    with TestClient(create_app()) as c:
        c.headers["X-Requested-With"] = "genie"
        items = c.get("/api/v1/bots").json()["items"]
        bt = next(b for b in items if b["bot"] == "API")
        r = c.put(f"/api/v1/bots/{bt['id']}", json={"enabled": False, "write_step_markers": ["Uploading"]})
        assert r.status_code == 200 and r.json()["write_step_markers"] == ["Uploading"]
    assert not bot_tasks.is_enabled("API", "Upload")


def test_bucket_names_can_come_from_passkeys_and_are_hidden(genie_auth):
    from fastapi.testclient import TestClient

    from genie_ai.api.main import create_app

    genie_auth.setenv("GENIE_GENIE_AUTH_PSID", "SVC001")
    genie_auth.setenv("GENIE_PASSKEYS", json.dumps({"s3_bucket": "APP_BUCKET", "s3_log_bucket": "LOG_BUCKET"}))
    get_settings.cache_clear()
    s = get_settings()
    assert (s.s3_bucket, s.s3_log_bucket) == ("value-of-APP_BUCKET", "value-of-LOG_BUCKET")
    with TestClient(create_app()) as c:
        st = c.get("/api/v1/integrations/status").json()["storage"]
    assert st["bucket"] == st["log_bucket"] == "(from Genie Auth passkey)"
    assert "value-of" not in json.dumps(st)


def test_fetch_logs_scans_a_date_range_per_task_and_processes_on_click(monkeypatch):
    """DEV/UAT: test logs in old month folders are found by date range, counted per task, processed on click."""
    import time

    monkeypatch.setenv("GENIE_INTAKE_STRICT_FILE_NAMES", "true")
    from fastapi.testclient import TestClient

    from genie_ai.api.main import create_app
    from genie_ai.connectors.storage import get_store, reset_store
    from genie_ai.intake import log_scan, poller

    get_settings.cache_clear()
    reset_store()
    init_db()
    store = get_store(get_settings())
    store.put("BOT_LOG/FS/Set-up A/2025/March/90000001_Log_03Mar2025 10.00.00_AM.txt", ERROR_LOG, "text/plain")
    store.put("BOT_LOG/FS/Set-up A/2025/March/90000002_Log_04Mar2025 10.00.00_AM.txt", b"[INFO] : all good", "text/plain")
    store.put("BOT_LOG/FS/Set-up B/2025/April/90000003_Log_02Apr2025 01.00.00_PM.txt", ERROR_LOG, "text/plain")
    store.put("BOT_LOG/FS/Set-up B/2025/May/90000004_Log_02May2025 01.00.00_PM.txt", ERROR_LOG, "text/plain")  # outside
    store.put("BOT_LOG/FS/Set-up B/2025/April/notes.txt", b"x", "text/plain")
    poller._folders.clear()
    assert get_settings().scan_mode == "range" and get_settings().auto_process_logs is False
    with TestClient(create_app()) as c:
        body = {"date_from": "2025-03-01", "date_to": "2025-04-30"}
        sc = c.post("/api/v1/intake/fetch/scan", json=body).json()
        fs = [t for t in sc["tasks"] if t["bot"] == "FS"]
        assert [(t["task"], t["found"], t["new"]) for t in fs] == [("Set-up A", 2, 2), ("Set-up B", 1, 1)]
        assert sc["unmatched"] >= 1 and sc["estimate"]["new_logs"] >= 3
        assert c.post("/api/v1/intake/fetch/scan", json={"date_from": "2025-05-01", "date_to": "2025-03-01"}).status_code == 400
        job = c.post("/api/v1/intake/fetch/process", json={**body, "bot": "FS"}).json()
        assert job["state"] == "running" and job["total"] == 3
        for _ in range(100):
            job = c.get("/api/v1/intake/fetch/job").json()
            if job["state"] != "running":
                break
            time.sleep(0.05)
        assert job["state"] == "finished", job
        rows = {t["task"]: t for t in job["tasks"]}
        assert rows["Set-up A"]["processed"] == 1 and rows["Set-up A"]["no_error"] == 1
        assert rows["Set-up B"]["processed"] == 1 and sum(rows["Set-up B"]["categories"].values()) == 1
        again = [t for t in c.post("/api/v1/intake/fetch/scan", json=body).json()["tasks"] if t["bot"] == "FS"]
        assert [(t["new"], t["processed"], t["no_error"]) for t in again] == [(0, 1, 1), (0, 1, 0)]
    assert log_scan.job["state"] == "finished"


def test_fetch_logs_with_bot_folder_in_the_prefix(monkeypatch):
    """GENIE_INTAKE_LOG_PREFIX=BOT_LOG/IM (no slash) + pattern without {bot}: tasks are found, bot = IM."""
    from genie_ai.connectors.storage import get_store, reset_store
    from genie_ai.intake import log_scan, poller

    monkeypatch.setenv("GENIE_INTAKE_LOG_PREFIX", "BOT_LOG/ZQ")
    monkeypatch.setenv("GENIE_INTAKE_STRICT_FILE_NAMES", "true")
    monkeypatch.setenv("GENIE_LOG_KEY_PATTERN", "{task}/{year}/{month}/{user_id}_Log_{started:%d%b%Y %I.%M.%S_%p}.txt")
    get_settings.cache_clear()
    reset_store()
    init_db()
    assert get_settings().intake_log_prefix == "BOT_LOG/ZQ/"
    store = get_store(get_settings())
    store.put("BOT_LOG/ZQ/Bond Set-up/2024/September/90000011_Log_16Sep2024 11.29.13_AM.txt", ERROR_LOG, "text/plain")
    store.put("BOT_LOG/ZQ/Bond Set-up/2024/September/oops.txt", b"x", "text/plain")
    poller._folders.clear()
    from datetime import date
    sc = log_scan.scan(date(2024, 9, 1), date(2024, 9, 30))
    assert [(t["bot"], t["task"], t["found"]) for t in sc["tasks"]] == [("ZQ", "Bond Set-up", 1)]
    assert sc["diagnostics"]["unmatched_examples"] == ["Bond Set-up/####/September/oops.txt"]
    empty = log_scan.scan(date(2024, 10, 1), date(2024, 10, 31))
    assert empty["tasks"] == [] and empty["diagnostics"]["top_level_folders"] == ["Bond Set-up"]
    monkeypatch.undo()
    get_settings.cache_clear()
    reset_store()


def test_fetch_logs_when_the_endpoint_returns_no_folder_list(monkeypatch, tmp_path):
    """Some S3-compatible stores ignore Delimiter: the scan falls back to listing the files under the prefix."""
    from datetime import date

    from genie_ai.intake import log_scan, poller

    class NoFolders(LocalStore):
        def list_folders(self, prefix):
            return []

    store = NoFolders(tmp_path)
    store.put("BOT_LOG/IM/Bond Set-up/2024/September/90000012_Log_16Sep2024 11.29.13_AM.txt", ERROR_LOG, "text/plain")
    monkeypatch.setenv("GENIE_INTAKE_LOG_PREFIX", "BOT_LOG/IM/")
    monkeypatch.setenv("GENIE_LOG_KEY_PATTERN", "{task}/{year}/{month}/{user_id}_Log_{started:%d%b%Y %I.%M.%S_%p}.txt")
    get_settings.cache_clear()
    monkeypatch.setattr(log_scan, "get_log_store", lambda s: store)
    poller._folders.clear()
    sc = log_scan.scan(date(2024, 9, 1), date(2024, 9, 30))
    assert [(t["bot"], t["task"], t["found"]) for t in sc["tasks"]] == [("IM", "Bond Set-up", 1)]
    assert sc["diagnostics"]["flat_listing"] is True and sc["diagnostics"]["store"]["type"] == "NoFolders"
    assert sc["tasks"][0]["found"] == 1
    monkeypatch.undo()
    get_settings.cache_clear()


def test_object_info_accepts_boto3_style_names():
    """A site connector may build ObjectInfo(key=, last_modified=) – the scan must still work."""
    from genie_ai.contracts import ObjectInfo

    a = ObjectInfo(key="k", last_modified=datetime(2026, 9, 16, 11, 29), size=5, etag='"e"')
    assert a.modified.tzinfo is not None and a.etag == "e" and a.size == 5
    assert ObjectInfo("k", 1, datetime(2026, 9, 16, tzinfo=UTC)).modified.year == 2026
    assert ObjectInfo(key="k", LastModified="2026-09-16T10:00:00Z").modified.hour == 10


def test_fetch_logs_when_the_connector_lists_relative_keys(monkeypatch, tmp_path):
    """A site storage.py that returns keys without the listed prefix (or with a leading '/') still scans and reads."""
    from datetime import date

    from genie_ai.contracts import ObjectInfo
    from genie_ai.intake import log_scan, poller
    from genie_ai.intake.log_keys import relative_key

    assert relative_key("/BOT_LOG/IM/T/x.txt", "BOT_LOG/IM/") == "T/x.txt"
    assert relative_key("T/x.txt", "BOT_LOG/IM/") == "T/x.txt"

    class Relative(LocalStore):
        def list(self, prefix):
            return [ObjectInfo(key="/" + o.key[len(prefix):], last_modified=o.modified, size=o.size)
                    for o in super().list(prefix)]

        def list_folders(self, prefix):
            return []

    store = Relative(tmp_path)
    store.put("BOT_LOG/IM/Bond Set-up/2024/November/90000013_Log_05Nov2024 02.10.11_PM.txt", ERROR_LOG, "text/plain")
    monkeypatch.setenv("GENIE_INTAKE_LOG_PREFIX", "BOT_LOG/IM")
    monkeypatch.setenv("GENIE_LOG_KEY_PATTERN", "{task}/{year}/{month}/{user_id}_Log_{started:%d%b%Y %I.%M.%S_%p}.txt")
    get_settings.cache_clear()
    monkeypatch.setattr(log_scan, "get_log_store", lambda s: store)
    poller._folders.clear()
    sc = log_scan.scan(date(2024, 11, 1), date(2024, 11, 30))
    assert [(t["bot"], t["task"], t["found"]) for t in sc["tasks"]] == [("IM", "Bond Set-up", 1)]
    obj, lk = log_scan.candidates(date(2024, 11, 1), date(2024, 11, 30))[1][0]
    assert poller._read(store, obj.key, get_settings()) == ERROR_LOG
    monkeypatch.undo()
    get_settings.cache_clear()


def test_log_key_with_an_empty_task_folder_still_parses():
    from genie_ai.intake.log_keys import relative_key

    p = LogKeyPattern("{task}/{year}/{month}/{user_id}_Log_{started:%d%b%Y %I.%M.%S_%p}.txt")
    lk = p.parse(relative_key("BOT_LOG/IM//2026/November/90000001_Log_05Nov2026 02.10.11_PM.txt", "BOT_LOG/IM/"))
    assert (lk.task, lk.user_id, lk.started_at) == ("", "90000001", "2026-11-05T14:10:11")


def test_dev_scan_counts_logs_without_a_run_time_in_the_name(monkeypatch, tmp_path):
    """DEV/UAT: no run-time check – any .txt under <year>/<month>/ counts; PROD stays strict."""
    from datetime import date

    from genie_ai.contracts import ObjectInfo
    from genie_ai.intake import log_scan, poller

    class EmptyTaskFolder(LocalStore):  # S3 keys like BOT_LOG/IM//2024/… (a local folder cannot be empty)
        def list(self, prefix):
            return [ObjectInfo(key=o.key.replace("IM/_none_/", "IM//"), last_modified=o.modified)
                    for o in super().list(prefix)]

    store = EmptyTaskFolder(tmp_path)
    store.put("BOT_LOG/IM/_none_/2024/August/_90000014_Log File.txt", ERROR_LOG, "text/plain")
    store.put("BOT_LOG/IM/_none_/2024/November/90000015_Log_05Nov2024 02.10.11_PM.txt", ERROR_LOG, "text/plain")
    store.put("BOT_LOG/IM/Bond Set-up/2024/November/oddly named.txt", ERROR_LOG, "text/plain")
    monkeypatch.setenv("GENIE_INTAKE_LOG_PREFIX", "BOT_LOG/IM/")
    monkeypatch.setenv("GENIE_LOG_KEY_PATTERN", "{task}/{year}/{month}/{user_id}_Log_{started:%d%b%Y %I.%M.%S_%p}.txt")
    get_settings.cache_clear()
    monkeypatch.setattr(log_scan, "get_log_store", lambda s: store)
    poller._folders.clear()
    sc = log_scan.scan(date(2024, 8, 1), date(2024, 11, 30))
    assert sorted((t["task"], t["found"]) for t in sc["tasks"]) == [("", 2), ("Bond Set-up", 1)]
    assert sc["unmatched"] == 0
    assert [t["found"] for t in log_scan.scan(date(2024, 11, 1), date(2024, 11, 30))["tasks"]] == [1, 1]
    monkeypatch.setenv("GENIE_INTAKE_STRICT_FILE_NAMES", "true")
    get_settings.cache_clear()
    strict = log_scan.scan(date(2024, 8, 1), date(2024, 11, 30))
    assert [(t["task"], t["found"]) for t in strict["tasks"]] == [("", 1)] and strict["unmatched"] == 2
    monkeypatch.undo()
    get_settings.cache_clear()


def test_utf16_logs_are_read_and_bot_task_split_and_recheck(monkeypatch, tmp_path):
    """.NET bots often write UTF-16: errors must still be found. BOT_LOG/<bot>/<task>/… splits into bot + task."""
    import time
    from datetime import date

    from genie_ai.intake import log_scan, poller
    from genie_ai.intake.log_text import decode_log, has_error

    text = ERROR_LOG.decode()
    assert has_error(decode_log(text.encode("utf-16"))) and has_error(decode_log(text.encode("utf-16-le")[1:]))
    assert not has_error("[INFO] : Completed. 0 errors found")

    store = LocalStore(tmp_path)
    store.put("BOT_LOG/Acc_&_SSI/Exchange Account Creation/2024/November/90000016_Log_x.txt",
              text.encode("utf-16"), "text/plain")
    monkeypatch.setenv("GENIE_INTAKE_LOG_PREFIX", "BOT_LOG/")
    get_settings.cache_clear()
    monkeypatch.setattr(log_scan, "get_log_store", lambda s: store)
    poller._folders.clear()
    sc = log_scan.scan(date(2024, 11, 1), date(2024, 11, 30))
    assert [(t["bot"], t["task"], t["new"]) for t in sc["tasks"]] == [("Acc_&_SSI", "Exchange Account Creation", 1)]

    def run(recheck=False):
        log_scan.start(date(2024, 11, 1), date(2024, 11, 30), "Acc_&_SSI", None, 10, "tester", recheck)
        for _ in range(100):
            if log_scan.job["state"] != "running":
                break
            time.sleep(0.05)
        return log_scan.snapshot()["tasks"][0]

    assert run()["processed"] == 1
    from genie_ai.db import IntakeObject
    key = "BOT_LOG/Acc_&_SSI/Exchange Account Creation/2024/November/90000016_Log_x.txt"
    with session_scope() as s:  # as if an older version had marked it "no error"
        s.get(IntakeObject, key).status = "skipped"
    assert log_scan.scan(date(2024, 11, 1), date(2024, 11, 30))["tasks"][0]["no_error"] == 1
    assert run(recheck=True)["processed"] == 1
    monkeypatch.undo()
    get_settings.cache_clear()


def test_sso_client_credentials_before_the_first_sign_in(genie_auth):
    """login_user mode on a fresh start: the client id / secret are fetched with the PSID of the person signing in."""
    genie_auth.setenv("GENIE_GENIE_AUTH_PSID_MODE", "login_user")
    genie_auth.setenv("GENIE_PASSKEYS", json.dumps({"sso_client_id": "GENIE_CLIENT", "sso_client_secret": "GENIE_SECRET"}))
    get_settings.cache_clear()
    s = get_settings()
    assert s.sso_client_id == "" and s.sso_client_secret is None  # nobody signed in yet
    assert secrets.sso_client_credentials("12345678") == ("value-of-GENIE_CLIENT", "value-of-GENIE_SECRET")
