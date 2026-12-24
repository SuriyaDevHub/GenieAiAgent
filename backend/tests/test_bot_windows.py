"""Bot windows (FR-29–31): how GenieGuard reads a bot is kept in Genie Pulse, and the open bot windows reach L2."""

import json

from genie_ai import run_monitor

DEV = {"X-Dev-User": "mgr"}
HEAD = ("12/24/2026 7:43:41 AM\t[INFO] : IM PROD Bot triggered;\n12/24/2026 7:43:41 AM\t[INFO] : Version : Ver. 4.2.1;\n"
        "12/24/2026 7:43:41 AM\t[INFO] : Task : MF Task;")


def test_bot_profiles_have_defaults_validation_and_reach_genieguard(client):
    r = client.post("/api/v1/bots/profiles/test", json={"values": {}, "sample": HEAD}, headers=DEV)
    assert r.json() == {"bot": "IM", "task": "MF Task", "version": "4.2.1"}  # today's bots need nothing
    bad = client.put("/api/v1/bots/profiles/IM", json={"values": {"task_line": "Task : .+"}}, headers=DEV)
    assert bad.status_code == 400 and "bracketed group" in bad.text
    assert client.put("/api/v1/bots/profiles/IM", json={"values": {"log_glob": "../*.txt"}}, headers=DEV).status_code == 400
    ok = client.put("/api/v1/bots/profiles/FX", json={"values": {"task_line": r"Job\s*=\s*(.+?);?$"}}, headers=DEV)
    assert ok.status_code == 200 and ok.json()["task_line"].startswith("Job")
    from genie_ai.config import get_settings
    from genie_ai.connectors.storage import get_store

    deps = json.loads(get_store(get_settings()).get("status/dependencies.json"))
    assert deps["bots"] == {"FX": {"task_line": r"Job\s*=\s*(.+?);?$"}}  # only what L2 changed; GenieGuard has the defaults
    from genie_ai.auth import required_role

    assert required_role("GET", "/bots/profiles") == "admin" and required_role("PUT", "/bots/profiles/IM") == "admin"
    client.put("/api/v1/bots/profiles/FX", json={"values": None}, headers=DEV)
    assert client.get("/api/v1/bots/profiles", headers=DEV).json()["bots"] == {}


def test_bots_open_reach_l2_and_viewers_see_counts_only(client):
    k = {"X-Genie-Sim-Key": client.post("/api/v1/sim-pc/admin/key", headers=DEV).json()["key"]}
    doc = {"user_id": "4529501", "updated_at": "2026-12-24T07:00:00+00:00", "bots": [
        {"window": 1, "bot": "IM", "task": "", "state": "at its task list", "since": "2026-12-24T06:52:27+00:00"},
        {"window": 2, "bot": "IM", "task": "MF Task", "state": "running", "since": "2026-12-24T06:53:00+00:00"}]}
    assert client.put("/api/v1/sim-pc/object?key=incidents/sessions/4529501.json", content=json.dumps(doc),
                      headers=k).status_code == 200
    other = {**doc, "user_id": "4529502"}
    assert client.put("/api/v1/sim-pc/object?key=incidents/sessions/4529501.json", content=json.dumps(other),
                      headers=k).status_code == 400  # the file name and the user inside must match
    run_monitor._OPEN_CACHE["at"] = 0
    live = client.get("/api/v1/monitor/live", headers=DEV).json()["bots_open"]
    assert live["per_bot"] == [{"bot": "IM", "open": 2, "idle": 1}]
    assert [w["user_id"] for w in live["windows"]] == ["4529501", "4529501"]
    assert run_monitor.bots_open(show_user=False)["windows"] == []  # viewers: counts per bot only
