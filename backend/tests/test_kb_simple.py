"""The simpler knowledge base: value filter, grouping by bot + error then meaning, three buckets, publish several,
proof from real reruns, batched AI answers."""

import json

from sqlalchemy import select

from genie_ai.db import BotTask, Incident, KbArticle, KbMember, session_scope
from genie_ai.kb import articles
from genie_ai.kb.extract import _parse_batch, noise_reason
from tests.test_kb_articles import _art, _doc, _imp


def test_value_filter_rules():
    base = dict(problem="", resolution_name="", has_error=False, has_cause=False, has_fix=False, comments=[])
    assert noise_reason(summary="Access request for the IM bot folder", **base) == "access or set-up request"
    assert noise_reason(summary="How do I change the output folder?", **base) == "a 'how do I' question"
    assert noise_reason(**{**base, "resolution_name": "Duplicate"}, summary="Bot fails") .startswith("closed as")
    assert noise_reason(**{**base, "comments": ["Any update?", "Gentle reminder", "Thanks"]},
                        summary="Bot stopped") == "comments are only chasers, thanks or automatic messages"
    # a fix, a cause or an error keeps the ticket
    assert noise_reason(**{**base, "has_fix": True}, summary="How do I fix the export?") == ""
    assert noise_reason(**{**base, "has_error": True}, summary="Access request fails with IOException") == ""


def test_same_bot_and_error_group_generic_errors_do_not(client):
    with session_scope() as s:
        imp = _imp(s, "simple1.csv")
        for k, words in (("SB-1", "first morning run"), ("SB-2", "second run after lunch, other words entirely")):
            d = _doc(s, imp, k, f"SBB - Pricing - export {words}", f"Pricing export failed during the {words}",
                     "Close the workbook and rerun", "File was open in Excel")
            d.symptom_text = (d.symptom_text or "") + "\nError: IOException: The process cannot access the file " \
                "'C:\\\\x\\\\p.xlsx' because it is being used by another process"
        for k in ("SG-1", "SG-2"):  # same generic NullReference message, nothing else in common
            d = _doc(s, imp, k, f"SBB - {k} - totally unrelated topic {k}", f"Unrelated description number {k} zz")
            d.symptom_text = (d.symptom_text or "") + "\nError: NullReferenceException: Object reference not set " \
                "to an instance of an object"
    articles.regroup("tester", index=False)
    assert _art("SB-1").id == _art("SB-2").id
    assert any(t["how"] == "same bot and error" for t in articles.detail(_art("SB-1").id)["tickets_detail"])
    assert _art("SG-1").id != _art("SG-2").id


def test_buckets_publish_several_and_undo(client):
    with session_scope() as s:
        s.add(BotTask(bot="QQB", task="Load"))  # the bot list decides the bot; other tests fill it
        imp = _imp(s, "simple2.csv")
        _doc(s, imp, "BQ-1", "QQB - Load - Upload rejected", "Vendor upload rejected with error 413 file too large",
             "Split the file in two", "File over the size limit", fix_source="comment", tier="B")
        _doc(s, imp, "BQ-2", "QQB - Load - Upload rejected", "Vendor upload rejected again, error 413",
             "Split the file", "File over the size limit", fix_source="comment", tier="B")
        _doc(s, imp, "BQ-3", "QQB - Load - Login page freeze", "Robot freezes at the vendor login page each morning")
    articles.regroup("tester", index=False)
    ready, single = _art("BQ-1"), _art("BQ-3")
    assert ready.id == _art("BQ-2").id
    q = articles.queue(bot="QQB")
    by_id = {r["id"]: r for r in q["items"]}
    assert by_id[ready.id]["bucket"] == "ready" and by_id[single.id]["bucket"] == "oneoff"
    assert q["totals"]["ready"] >= 1
    out = articles.publish_many([ready.id, single.id], "l2")
    assert out["published"] == 1 and out["skipped"] == [single.id]
    assert articles.detail(ready.id)["status"] == "published"
    articles.undo_batch(out["batch"], "l2")
    assert articles.detail(ready.id)["status"] == "review"
    articles.set_status(single.id, "l2", "reference")
    assert articles.detail(single.id)["bucket"] == "done" and not articles.detail(single.id)["answers_users"]
    cmp = articles.compare()
    assert cmp["now"]["groups"] >= 2 and "stored" in cmp


def test_real_rerun_proves_a_kb_answer(client):
    from genie_ai.intake import followup

    with session_scope() as s:
        s.add(BotTask(bot="PRB", task="Run"))
        imp = _imp(s, "simple3.csv")
        _doc(s, imp, "PR-1", "PRB - Run - Share not reachable", "The bot cannot reach the output share at night",
             "Map the share again and rerun", "Share mapping lost after reboot")
    articles.regroup("tester", index=False)
    a = _art("PR-1")
    key = f"KB-{a.id}"
    with session_scope() as s:
        assert not articles.record_proof(s, "GIAT-1", 1)  # only KB-n keys count
        for rid, extra in (("kbproof-real", {}), ("kbproof-sim", {"simulated": True})):
            s.add(Incident(run_id=rid, bot="PRB", signature=rid, category="UNKNOWN", state="AWAITING_RERUN", source="kb",
                           decision={"title": "x", "kb_key": key}, evidence=extra))
    # a simulated run and a tester's rerun log never count; a real rerun success does
    followup.apply_outcome({"run_id": "kbproof-sim", "result": "success"})
    followup.apply_outcome({"run_id": "kbproof-real", "result": "success", "test": True})
    assert (articles.detail(a.id)["proven_runs"] or 0) == 0
    with session_scope() as s:
        s.scalar(select(Incident).where(Incident.run_id == "kbproof-real")).state = "AWAITING_RERUN"
    followup.apply_outcome({"run_id": "kbproof-real", "result": "success"})
    d = articles.detail(a.id)
    assert d["proven_runs"] == 1 and d["validated"] == (d["status"] in ("published", "revalidate"))
    with session_scope() as s:
        assert s.get(KbArticle, a.id).last_proven_at is not None
        assert s.get(KbMember, "PR-1") is not None
        assert articles.proven_this_month(s) >= 1


def test_batched_ai_answers_are_matched_by_ticket_number():
    reply = json.dumps({"tickets": [{"id": 2, "problem": "two", "confidence": 0.5},
                                    {"id": 1, "problem": "one", "confidence": 0.5},
                                    {"id": 9, "problem": "not a ticket we sent"},
                                    {"id": 3, "problem": "x", "confidence": 7}]})  # invalid confidence
    got = _parse_batch(reply, 3)
    assert set(got) == {1, 2} and got[1].problem == "one" and got[2].problem == "two"
    assert _parse_batch("not json", 2) == {}
    assert _parse_batch(json.dumps({"problem": "single, no wrapper"}), 1)[1].problem == "single, no wrapper"
    dup = json.dumps({"tickets": [{"id": 1, "problem": "a"}, {"id": 1, "problem": "b"}]})
    assert _parse_batch(dup, 1) == {}  # the same ticket answered twice: neither is trusted
