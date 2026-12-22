"""Times leave the API in UTC with their zone; team zone India for Jira/SLA; the user's PC zone per run."""

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from genie_ai import sla, timezones
from genie_ai.db import ControlSetting, Run, session_scope
from genie_ai.intake.processor import process_run
from tests.test_triage import log, rid


def test_times_come_back_from_the_database_in_utc():
    with session_scope() as s:
        s.merge(ControlSetting(key="tz_probe", value={}, updated_by="t"))
    with session_scope() as s:
        at = s.get(ControlSetting, "tz_probe").updated_at
        assert at.tzinfo is not None and at.utcoffset().total_seconds() == 0
        assert at.isoformat().endswith("+00:00")


def test_team_time_is_india_with_utc():
    dt = datetime(2026, 12, 22, 9, 35, tzinfo=UTC)
    assert timezones.team_time(dt) == "22 Dec 2026 15:05 IST (09:35 UTC)"


def test_sla_business_days_follow_india():
    fri_evening_ist = datetime(2026, 12, 18, 13, 0, tzinfo=UTC)  # Fri 18:30 IST
    due = sla.add_business_days(fri_evening_ist, 1)
    assert due.astimezone(timezones.team_zone()).strftime("%a %H:%M") == "Mon 18:30"
    sat_ist = datetime(2026, 12, 18, 19, 0, tzinfo=UTC)  # Sat 00:30 IST (still Friday in UTC)
    assert sla.add_business_days(sat_ist, 1).astimezone(timezones.team_zone()).strftime("%a %H:%M") == "Tue 00:00"


def test_offsets_and_estimate():
    assert timezones.offset_minutes("+05:30") == 330 and timezones.offset_minutes("UTC-4") == -240
    assert timezones.offset_minutes("Asia/Hong_Kong") == 480 and timezones.offset_minutes("rubbish") is None
    up = datetime(2026, 12, 22, 9, 36, 10, tzinfo=UTC)
    assert timezones.estimate_offset(datetime(2026, 12, 22, 9, 35, 0), up) == 0  # UK in winter
    assert timezones.estimate_offset(datetime(2026, 12, 22, 17, 35, 0), up) == 480  # Hong Kong
    assert timezones.estimate_offset(datetime(2026, 12, 22, 4, 0, 0), up) is None  # written long before upload


def test_each_run_keeps_the_users_pc_zone():
    a, b = rid(), rid()
    process_run(a, {"bot": "TZ_BOT", "user_id": "u1", "tz": "Asia/Hong_Kong"},
                log("[ERROR] : System.Exception: boom;"))
    now = datetime.now(UTC)
    line = f"{now:%m/%d/%Y %I:%M:%S %p}\t[ERROR] : System.Exception: boom;"
    process_run(b, {"bot": "TZ_BOT", "user_id": "u2", "uploaded_at": now.isoformat()}, line.encode())
    with session_scope() as s:
        ra, rb = s.get(Run, a), s.get(Run, b)
        assert (ra.utc_offset_min, ra.tz_source) == (480, "genieguard")
        assert (rb.utc_offset_min, rb.tz_source) == (0, "estimated")


def test_time_zone_settings_api():
    from genie_ai.api.main import create_app

    with TestClient(create_app()) as c:
        h = {"X-Dev-User": "dev.manager", "X-Requested-With": "genie"}
        d = c.get("/api/v1/pulse/time-zones", headers=h).json()
        assert d["team"] == "Asia/Kolkata" and "Europe/London" in d["choices"]
        assert c.put("/api/v1/pulse/time-zones", headers=h, json={"bots": {"OPS": "Europe/London"}}).status_code == 200
        assert c.put("/api/v1/pulse/time-zones", headers=h, json={"team": "Mars/Base"}).status_code == 400
    assert timezones.bot_offset("OPS", datetime(2026, 7, 1, tzinfo=UTC)) == 60  # BST in summer
    timezones.save({"bots": {}}, "t")
