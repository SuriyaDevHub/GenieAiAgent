"""Review board: problem families per bot, lanes, quality checklist, approve a family (undo), AI names and drafts."""

import json

from genie_ai.connectors.llm import ChatReply
from genie_ai.db import BotTask, KbArticle, KbFamily, session_scope
from genie_ai.kb import ai_fix, articles, families
from tests.test_kb_ai_fix import _fake
from tests.test_kb_articles import _art, _doc, _imp

LOGIN = "Vega bot cannot log in to the Draco portal, the Draco session token expired during login"
LOGIN2 = "Vega bot login to the Draco portal fails, Draco session token expired before the home page"
FILE = "Vega bot cannot open the Lyra input workbook, the Lyra workbook is locked by another Excel process"


def _seed(p="FAM"):
    with session_scope() as s:
        for t in ("Login", "Input"):
            s.add(BotTask(bot=p, task=t))
        imp = _imp(s, f"{p}.csv")
        _doc(s, imp, f"{p}-1", f"{p} - Login - Draco token expired", LOGIN, "Clear the Draco cache and rerun",
             "Draco token lifetime too short")
        _doc(s, imp, f"{p}-2", f"{p} - Login - Draco token expired", LOGIN + " again", "Clear the Draco cache",
             fix_source="comment", tier="B")
        _doc(s, imp, f"{p}-3", f"{p} - Login - Draco session expired at login", LOGIN2)
        _doc(s, imp, f"{p}-4", f"{p} - Login - Draco session expired at login", LOGIN2 + " today")
        _doc(s, imp, f"{p}-5", f"{p} - Input - Lyra workbook locked", FILE)
    articles.regroup("tester", index=False)
    return {k: _art(f"{p}-{k}") for k in range(1, 6)}


def test_families_lanes_and_quality(client):
    a = _seed("FAM")
    with session_scope() as s:
        fams = {x.id: x for x in s.scalars(__import__("sqlalchemy").select(KbFamily).where(KbFamily.bot == "FAM"))}
        arts = {k: s.get(KbArticle, v.id) for k, v in a.items()}
        assert all(x.family_id in fams for x in arts.values())
        # both Draco login problems sit in one family; the locked workbook is apart
        assert arts[1].family_id == arts[3].family_id != arts[5].family_id
        assert any("draco" in " ".join(f.keywords).lower() for f in fams.values())
    b = families.board("FAM")
    lanes = {r["id"]: r["lane"] for r in b["items"]}
    assert b["bot"] == "FAM"
    assert lanes.get(a[3].id) == "fix"  # two tickets, no fix in Jira yet
    assert lanes.get(a[5].id) == "oneoff"
    q = next(r for r in b["items"] if r["id"] == a[3].id)["quality"]
    assert not q["can_approve"] and any(c["key"] == "solution" and not c["ok"] for c in q["checks"])


def test_approve_family_and_undo(client):
    a = _seed("FAP")
    with session_scope() as s:
        art = s.get(KbArticle, a[1].id)
        art.status, art.auto_published = "review", False  # as if it waited for L2
        fid = art.family_id
    b = families.board("FAP", fid, "ready")
    assert [r["id"] for r in b["items"]] == [a[1].id]
    out = families.approve_family(fid, "l2.reviewer")
    assert out["approved"] == 1 and _art("FAP-1").status == "published"
    assert _art("FAP-3").status != "published"  # no fix: never approved in bulk
    families.undo_approve(out["batch"], "l2.reviewer")
    assert _art("FAP-1").status == "review"


def test_ai_names_families_and_drafts_a_lane_within_the_cost_limit(monkeypatch, client):
    a = _seed("FAI")
    prompts: list[str] = []
    _fake(monkeypatch, prompts)
    from genie_ai.connectors import llm

    fid = _art("FAI-3").family_id

    class Namer:
        def __init__(self, *_a, **_k):
            pass

        def complete(self, system, user, *, max_tokens, temperature, json_mode):
            prompts.append(user)
            return ChatReply(json.dumps({"names": [{"id": fid, "name": "Draco login – session token expired"}]}), 300, 30)

    real = llm.ChatClient
    monkeypatch.setattr(llm, "ChatClient", Namer)
    est = families.name_estimate("FAI")
    assert est["families"] >= 1 and est["cost_usd"] > 0
    families.name_with_ai("FAI", "l2.reviewer")
    with session_scope() as s:
        f = s.get(KbFamily, fid)
        assert (f.name, f.named_by) == ("Draco login – session token expired", "ai")
    families.rename(fid, "Draco login failures", "l2.reviewer")
    articles.regroup("tester", index=False)  # an L2 name survives a regroup
    with session_scope() as s:
        assert s.get(KbFamily, _art("FAI-3").family_id).name == "Draco login failures"
    monkeypatch.setattr(llm, "ChatClient", real)
    _fake(monkeypatch, prompts)
    ids = families.draft_ids(_art("FAI-3").family_id, lane_="fix")
    assert a[3].id in ids
    e = ai_fix.bulk_estimate(len(ids), ids)
    assert e["will_ask"] == len(ids) and e["cost_usd"] > 0
    out = ai_fix.bulk("l2.reviewer", len(ids), ids=ids, max_cost=0.0)  # limit 0: nothing is spent
    assert out["done"] == 0 and "cost limit" in out["stopped"]
    out = ai_fix.bulk("l2.reviewer", len(ids), ids=ids, max_cost=1.0)
    assert out["done"] == len(ids)
    assert "resolution_in_description" in prompts[-1] and "comments" in prompts[-1]
    assert families.board("FAI", _art("FAI-3").family_id, "fix")["items"][0]["ai_draft"]


def test_board_api_and_roles(client):
    _seed("FAPI")
    r = client.get("/api/v1/kb/board?bot=FAPI")
    assert r.status_code == 200 and r.json()["families"]
