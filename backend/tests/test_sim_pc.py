"""PC simulator door: key-protected, only GenieGuard's own files, only test users, always simulated."""

import json

from sqlalchemy import select

from genie_ai.db import Incident, session_scope
from genie_ai.intake.poller import poller
from tests.test_triage import SAMPLE, rid

DEV = {"X-Dev-User": "mgr"}


def _key(client) -> dict:
    r = client.post("/api/v1/sim-pc/admin/key", headers=DEV)
    assert r.status_code == 200, r.text
    return {"X-Genie-Sim-Key": r.json()["key"]}


def test_without_a_key_nothing_gets_through(client):
    assert client.get("/api/v1/sim-pc/hello").status_code == 401
    assert client.get("/api/v1/sim-pc/hello", headers={"X-Genie-Sim-Key": "gsim_wrong"}).status_code == 401
    k = _key(client)
    assert client.get("/api/v1/sim-pc/hello", headers=k).json()["env"] == "DEV"
    client.delete("/api/v1/sim-pc/admin/key", headers=DEV)
    assert client.get("/api/v1/sim-pc/hello", headers=k).status_code == 401


def test_genieguard_files_go_to_the_mailbox_marked_simulated(client):
    k, run = _key(client), rid()
    meta = {"run_id": run, "bot": "IM", "task": "PC sim task", "user_id": "4529101", "machine": "PC-SIM",
            "mode": "attended", "failure_type": "ERROR_EXIT", "exit_code": 1, "last_step": "", "simulated": False,
            "started_at": "2026-12-23T10:00:00+05:30", "ended_at": "2026-12-23T10:01:00+05:30"}
    assert client.put(f"/api/v1/sim-pc/object?key=incidents/incoming/{run}/log.txt", content=SAMPLE if isinstance(SAMPLE, bytes) else SAMPLE.encode(),
                      headers=k).status_code == 200
    assert client.put(f"/api/v1/sim-pc/object?key=incidents/incoming/{run}/meta.json", content=json.dumps(meta),
                      headers=k).status_code == 200
    poller.poll_once()
    with session_scope() as s:
        assert (s.scalar(select(Incident).where(Incident.run_id == run)).evidence or {}).get("simulated")  # never real
    r = client.get(f"/api/v1/sim-pc/object?key=incidents/status/{run}.json", headers=k)
    assert r.status_code == 200 and json.loads(r.content)["run_id"] == run
    assert client.get(f"/api/v1/sim-pc/object?key=incidents/status/{rid()}.json", headers=k).status_code == 404


def test_only_contract_files_and_test_users(client):
    k, run = _key(client), rid()
    bad_user = {"run_id": run, "user_id": "1234567", "bot": "IM", "task": "T"}
    assert client.put(f"/api/v1/sim-pc/object?key=incidents/incoming/{run}/meta.json", content=json.dumps(bad_user),
                      headers=k).status_code == 400
    assert client.put("/api/v1/sim-pc/object?key=status/dependencies.json", content=b"{}", headers=k).status_code == 400
    assert client.put(f"/api/v1/sim-pc/object?key=incidents/status/{run}.json", content=b"{}", headers=k).status_code == 400
    assert client.get("/api/v1/sim-pc/object?key=incidents/users/1234567/open.json", headers=k).status_code == 403
    assert client.get("/api/v1/sim-pc/object?key=../secrets.json", headers=k).status_code == 403
    r = client.put("/api/v1/sim-pc/bot-log?bot=IM&task=PC%20sim%20task&user=4529101&started=2026-12-23T10:00:00",
                   content=b"log", headers=k)
    assert r.status_code == 200 and "_SIM/PC sim task/2026/December/4529101_Log_23Dec2026 10.00.00_AM.txt" in r.json()["key"]
    assert client.post("/api/v1/sim-pc/admin/cleanup", headers=DEV).json()["deleted"] >= 1


def test_testers_edit_users_and_task_menus_with_the_key_only(client, monkeypatch):
    from genie_ai.db import BotTask

    with session_scope() as s:
        s.merge(BotTask(bot="IM", task="Menu task A", enabled=True))
        s.merge(BotTask(bot="IM", task="Menu task B", enabled=True))
    assert client.get("/api/v1/sim-pc/users").status_code == 401  # no key, nothing
    k = _key(client)
    refs = {t["ref"] for t in client.get("/api/v1/sim-pc/catalog", headers=k).json()["tasks"]}
    assert {"IM/Menu task A", "IM/Menu task B"} <= refs
    r = client.put("/api/v1/sim-pc/users/4529401", json={"name": "Tester One", "tasks": ["IM/Menu task A", "IM/Nope"]}, headers=k)
    assert r.status_code == 200 and r.json()["tasks"] == ["IM/Menu task A"]  # unknown tasks are dropped
    hello = client.get("/api/v1/sim-pc/hello", headers=k).json()
    assert {"bot": "IM", "task": "Menu task A", "allowed": True, "bot_allowed": True} in next(u for u in hello["users"] if u["user"] == "4529401")["tasks"]
    assert client.put("/api/v1/sim-pc/users/1234567", json={"name": "x", "tasks": []}, headers=k).status_code == 400
    assert client.delete("/api/v1/sim-pc/users/4529401", headers=k).status_code == 200
    assert all(u["user"] != "4529401" for u in client.get("/api/v1/sim-pc/users", headers=k).json()["users"])
