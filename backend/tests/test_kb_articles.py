"""Knowledge articles: one article per problem and root cause, backed by its Jira tickets."""

from sqlalchemy import select

from genie_ai.db import BotTask, KbArticle, KbDocument, KbImport, KbMember, session_scope
from genie_ai.kb import articles
from genie_ai.kb.preprocess import rules_extraction


def _imp(s, name="art-test.csv"):
    imp = KbImport(filename=name, uploaded_by="t", row_count=0, columns=[], mapping={}, filters={},
                   status="processed", source="csv", stats={})
    s.add(imp)
    s.flush()
    return imp


def _doc(s, imp, key, summary, problem, fix="", cause="", fix_source="description", tier="A", links=None,
         cause_written=True, exc=""):
    ex = rules_extraction(problem=problem, symptom_source=problem, exc_type=exc, error_line="", root_cause=cause,
                          cause_written=cause_written, resolution=fix, workaround="", fix_source=fix_source,
                          evidence=[], reopened=0)
    d = KbDocument(import_id=imp.id, jira_key=key, status="Done", created="2026-10-01", resolved="2026-10-02",
                   summary=summary, masked_text=problem, text_hash=key, tier=tier if fix else "C",
                   fix_source=fix_source if fix else None, symptom_text=problem, root_cause=cause, resolution=fix,
                   included=True, exception_type=exc, links=links,
                   sections={"problem": problem, "cause": cause, "resolution": fix, "workaround": "", "found": []},
                   extraction=ex)
    s.add(d)
    return d


def _art(key):
    with session_scope() as s:
        m = s.get(KbMember, key)
        return s.get(KbArticle, m.article_id) if m else None


QUASAR = "Zephyr reconciliation bot cannot open the Quasar ledger export window, timeout after 60 seconds"


def test_similar_tickets_become_one_article_and_others_stay_apart(client):
    with session_scope() as s:
        s.add(BotTask(bot="ZRB", task="Ledger Export"))
        s.add(BotTask(bot="OPS", task="Ledger Export"))
        imp = _imp(s)
        _doc(s, imp, "ART-1", "ZRB - Ledger Export - Quasar export timeout", QUASAR,
             "Restart the Quasar client and rerun", "Quasar client hung")
        _doc(s, imp, "ART-2", "ZRB - Ledger Export - Quasar export timeout", QUASAR + " again today",
             "Close Quasar popups then rerun", fix_source="comment", tier="B")
        _doc(s, imp, "ART-3", "ZRB - Ledger Export - Missing price file",
             "Pricing feed file for the morning batch was not delivered to the shared folder")
        _doc(s, imp, "ART-4", "OPS - Ledger Export - Quasar export timeout", QUASAR,
             "Restart the Quasar client", "Quasar client hung")  # same text, other bot: never together
    out = articles.regroup("tester", index=False)
    assert out["tickets"] >= 4
    a1, a2, a3, a4 = (_art(k) for k in ("ART-1", "ART-2", "ART-3", "ART-4"))
    assert a1.id == a2.id and a1.id != a3.id and a1.id != a4.id
    assert a1.bot == "ZRB" and a4.bot == "OPS"
    d = articles.detail(a1.id)
    assert {s["text"] for s in d["solutions"]} >= {"Restart the Quasar client and rerun", "Close Quasar popups then rerun"}
    assert d["root_cause"] == "Quasar client hung" and d["rca_status"] == "confirmed"
    assert d["title"] == "Quasar export timeout"
    # The fix came from Jira's Resolution description → published straight away, answers users.
    assert d["status"] == "published" and d["auto_published"] and d["answers_users"]
    assert a3.status == "draft"  # no fix yet: a knowledge gap
    # The index holds the article card, not the member tickets.
    from genie_ai.kb.service import _docs_for_index

    with session_scope() as s:
        keys = {x.jira_key for x in _docs_for_index(s, None)}
    assert f"KB-{a1.id}" in keys and "ART-1" not in keys and "ART-2" not in keys
    # A regroup keeps the same article ids.
    articles.regroup("tester", index=False)
    assert _art("ART-1").id == a1.id and _art("ART-3").id == a3.id


def test_duplicate_link_groups_and_l2_split_is_kept(client):
    with session_scope() as s:
        imp = _imp(s, "dup.csv")
        _doc(s, imp, "DUP-1", "Vendor portal rejects upload", "Vendor portal rejects the upload with error 413",
             "Split the file in two", "File over the 10 MB limit")
        _doc(s, imp, "DUP-2", "Robot stops at login page", "Completely different words about a login page freeze",
             links=[{"type": "Duplicate", "dir": "out", "key": "DUP-1"}])
    articles.regroup("tester", index=False)
    a = _art("DUP-1")
    assert _art("DUP-2").id == a.id
    assert any(t["how"] == "Jira duplicate link" for t in articles.detail(a.id)["tickets_detail"])
    articles.split(a.id, ["DUP-2"], "l2")
    articles.regroup("tester", index=False)
    assert _art("DUP-2").id != _art("DUP-1").id  # L2's "not the same problem" wins over the Jira link
    m = articles.metrics()
    assert m["labelled"] >= 1 and m["different"] >= 1


def test_l2_edit_publish_revalidate_and_restore(client):
    with session_scope() as s:
        imp = _imp(s, "edit.csv")
        _doc(s, imp, "ED-1", "Bond setup fails on duplicate ISIN",
             "Bond set-up stops because the ISIN already exists in the security master")
    articles.regroup("tester", index=False)
    a = _art("ED-1")
    assert a.status == "draft"
    try:
        articles.save(a.id, "l2", {"title": "x"}, publish=True)
        raise AssertionError("publishing without a fix must fail")
    except articles.ArticleError:
        pass
    articles.save(a.id, "l2", {"solutions": [{"kind": "workaround", "text": "Remove the existing ISIN row first"}],
                                "root_cause": "Input file reuses an ISIN", "rca_status": "confirmed",
                                "user_message": "Your input file has an ISIN that already exists.",
                                "user_steps": ["Remove the row with that ISIN", "Run the task again"]}, publish=True)
    d = articles.detail(a.id)
    assert d["status"] == "published" and d["answers_users"] and d["edited"] and d["version"] >= 2
    # A new ticket with the same problem joins the published article → L2 is asked to revalidate.
    with session_scope() as s:
        imp = _imp(s, "edit2.csv")
        _doc(s, imp, "ED-2", "Bond setup fails on duplicate ISIN",
             "Bond set-up stops because the ISIN already exists in the security master")
    articles.regroup("tester", index=False)
    assert _art("ED-2").id == a.id
    d = articles.detail(a.id)
    assert d["status"] == "revalidate" and "ED-2" in d["revalidate_reason"]
    assert d["solutions"][0]["text"] == "Remove the existing ISIN row first"  # L2's text kept
    articles.set_status(a.id, "l2", "confirm")
    assert articles.detail(a.id)["status"] == "published"
    articles.save(a.id, "l2", {"title": "Changed title"})
    first = min(v["version"] for v in articles.detail(a.id)["versions"])
    articles.restore(a.id, first, "l2")
    assert articles.detail(a.id)["title"] != "Changed title"


def test_conflicting_confirmed_causes_are_not_merged(client):
    text = "Settlement bot fails when posting the daily cash file to the custodian gateway"
    with session_scope() as s:
        imp = _imp(s, "conf.csv")
        _doc(s, imp, "CF-1", "Cash file posting fails", text, "Renew the certificate",
             "Gateway TLS certificate expired on the custodian side")
        _doc(s, imp, "CF-2", "Cash file posting fails", text + " today",
             "Fix the column order", "Our file layout changed: amount and currency columns swapped")
    articles.regroup("tester", index=False)
    assert _art("CF-1").id != _art("CF-2").id


def test_old_approved_group_becomes_a_published_article(client):
    from genie_ai.db import ControlSetting, KbGroup

    with session_scope() as s:
        row = s.get(ControlSetting, articles.MIGRATED_KEY)
        if row is not None:
            s.delete(row)
        imp = _imp(s, "mig.csv")
        g = KbGroup(title="Old approved group", status="approved", root_cause="Old cause",
                    solutions=[{"kind": "fix", "text": "Old fix", "source": "reviewer"}], approved_by="l2")
        s.add(g)
        s.flush()
        d = _doc(s, imp, "MIG-1", "Old ticket", "Some problem that was grouped and approved before articles")
        d.problem_group = g.id
    articles.regroup("tester", index=False)
    a = _art("MIG-1")
    assert a.status == "published" and a.title == "Old approved group" and a.solutions[0]["text"] == "Old fix"
    with session_scope() as s:
        assert s.scalar(select(KbMember.locked).where(KbMember.jira_key == "MIG-1"))


def test_article_api_ask_and_access(client):
    from genie_ai.auth import allowed
    from genie_ai.intake.processor import answered_by

    with session_scope() as s:
        imp = _imp(s, "api.csv")
        _doc(s, imp, "API-1", "Swift gateway rejects MT540 message",
             "Swift gateway rejects the MT540 settlement message with error code K47 invalid BIC",
             "Correct the counterparty BIC in the static data and resend", "Counterparty BIC wrong in static data")
    articles.regroup("tester", index=False)
    aid = _art("API-1").id
    ov = client.get("/api/v1/kb/overview").json()
    assert ov["articles"] >= 1 and "metrics" in ov
    lst = client.get("/api/v1/kb/articles", params={"q": "API-1"}).json()
    assert [x["id"] for x in lst["items"]] == [aid]
    d = client.get(f"/api/v1/kb/articles/{aid}").json()
    assert d["tickets_detail"][0]["jira_key"] == "API-1" and d["why"]
    res = client.post("/api/v1/kb/ask", json={"text": "MT540 rejected K47"}).json()
    top = res["results"][0]
    assert top["key"] == f"KB-{aid}" and "k47" in top["matched_words"] and top["parts"]["keyword"] > 0
    est = client.post("/api/v1/kb/ask/explain/estimate", json={"text": "MT540 K47", "ids": [aid]}).json()
    assert est["articles"] == [f"KB-{aid}"] and est["tokens"] > 0
    assert client.put(f"/api/v1/kb/articles/{aid}", json={"title": "Swift MT540 rejected (K47)"}).status_code == 200
    assert client.get(f"/api/v1/kb/articles/{aid}").json()["title"] == "Swift MT540 rejected (K47)"
    assert answered_by("kb", f"KB-{aid}") == f"Knowledge base – KB-{aid} (from 1 Jira ticket)"
    # L2 reviews and publishes; managers run grouping, settings, sync and bulk AI extraction.
    for m, p in (("GET", "/kb/articles"), ("GET", f"/kb/articles/{aid}"), ("PUT", f"/kb/articles/{aid}"),
                 ("POST", f"/kb/articles/{aid}/publish"), ("POST", "/kb/articles/move"), ("POST", "/kb/ask"),
                 ("POST", "/kb/pairs/label"), ("POST", "/kb/documents/3/extract")):
        assert allowed("admin", m, p), (m, p)
        assert not allowed("viewer", m, p), (m, p)
    for m, p in (("POST", "/kb/articles-regroup"), ("PUT", "/kb/articles-settings"), ("POST", "/kb/ai-extract"),
                 ("POST", "/kb/imports/1/sync")):
        assert not allowed("admin", m, p) and allowed("manager", m, p), (m, p)
    bad = client.put("/api/v1/kb/articles-settings", json={"group": 0.5, "related": 0.7})
    assert bad.status_code == 400
