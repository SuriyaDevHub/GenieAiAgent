"""Merging related knowledge articles: possible duplicates, preview, merge several, keep published, undo, not the same."""

import pytest

from genie_ai.db import BotTask, KbArticle, KbMember, session_scope
from genie_ai.kb import articles, merging
from tests.test_kb_articles import _doc, _imp


def _art(key: str) -> KbArticle:
    with session_scope() as s:
        return s.get(KbArticle, s.get(KbMember, key).article_id)


def _setup(prefix: str, bot: str):
    with session_scope() as s:
        s.add(BotTask(bot=bot, task="Load"))
        imp = _imp(s, f"{prefix}.csv")
        _doc(s, imp, f"{prefix}-1", f"{bot} - Load - Upload rejected by vendor portal",
             "Vendor portal rejected the price upload, file too large", "Split the file in two and upload both",
             "File over the 10 MB limit", fix_source="comment", tier="B")
        _doc(s, imp, f"{prefix}-2", f"{bot} - Load - Price upload refused",
             "Vendor portal refused the price upload because the file is too big", "Zip the file before upload",
             "File over the size limit", fix_source="comment", tier="B")
        _doc(s, imp, f"{prefix}-3", f"{bot} - Load - Upload refused at the portal",
             "The vendor portal refused the price upload as the file was too large", "Split the file in two and upload both",
             "File too large for the portal", fix_source="comment", tier="B")
    # keep them apart first, as if grouping had not joined them
    with session_scope() as s:
        for k in (f"{prefix}-2", f"{prefix}-3"):
            articles._label_all(s, [f"{prefix}-1"], [k], "different", "l2", "t")
    articles.regroup("t", index=False)
    with session_scope() as s:  # the test's labels were only to split them; the duplicate finder must see them
        from sqlalchemy import delete

        from genie_ai.db import KbPairLabel
        s.execute(delete(KbPairLabel).where(KbPairLabel.a_key.like(f"{prefix}-%")))
    a, b, c = (_art(f"{prefix}-{n}") for n in (1, 2, 3))
    assert len({a.id, b.id, c.id}) == 3
    return a, b, c


def test_duplicates_merge_several_keep_published_and_undo(client):
    a, b, c = _setup("MG", "MGB")
    with session_scope() as s:
        s.get(KbArticle, a.id).status = "published"
    out = articles.save_settings({"related": 0.30, "duplicate": 0.30}, "t")  # local hash embeddings: low similarity numbers
    assert out["duplicate"] == 0.30
    d = merging.duplicates(bot="MGB")
    ids = {frozenset((p["a"]["id"], p["b"]["id"])) for p in d["pairs"]}
    assert frozenset((a.id, b.id)) in ids and d["pairs"][0]["why"]
    pv = merging.preview(a.id, [b.id, c.id])
    assert pv["tickets"] == 3 and pv["status_after"] == "published"
    assert pv["duplicates_dropped"] == 1 and len(pv["solutions"]) == 2  # "Split the file…" only once
    assert pv["cause_conflict"]  # differently worded confirmed causes: L2 picks one
    r = merging.merge_many(a.id, [b.id, c.id], "l2", title_from=b.id, cause_from=a.id)
    assert r["status"] == "published" and r["tickets"] == 3
    det = articles.detail(a.id)
    assert det["status"] == "published" and det["title"] == b.title and len(det["solutions"]) == 2
    assert articles.detail(b.id)["status"] == "retired"
    articles.regroup("t", index=False)  # grouping never undoes a merge
    assert _art("MG-2").id == a.id
    m = merging.merges(a.id)
    assert m[0]["can_undo"]
    merging.undo(r["merge_id"], "l2")
    assert _art("MG-2").id == b.id and _art("MG-3").id == c.id
    assert articles.detail(b.id)["status"] != "retired" and articles.detail(a.id)["title"] == a.title
    with pytest.raises(articles.ArticleError):
        merging.undo(r["merge_id"], "l2")


def test_not_same_and_guards(client):
    a, b, _c = _setup("NS", "NSB")
    articles.save_settings({"related": 0.30, "duplicate": 0.30}, "t")
    merging.not_same(a.id, b.id, "l2")
    pairs = {frozenset((p["a"]["id"], p["b"]["id"])) for p in merging.duplicates(bot="NSB")["pairs"]}
    assert frozenset((a.id, b.id)) not in pairs
    with session_scope() as s:
        s.add(BotTask(bot="OTH", task="Load"))
        s.get(KbArticle, b.id).bot = "OTH"
    with pytest.raises(articles.ArticleError, match="different bots"):
        merging.preview(a.id, [b.id])
    with session_scope() as s:
        s.get(KbArticle, b.id).bot = "NSB"
        for x, cause in ((a.id, "Portal limit is 10 MB"), (b.id, "Proxy blocked the upload port")):
            row = s.get(KbArticle, x)
            row.root_cause, row.rca_status = cause, "confirmed"
    assert merging.preview(a.id, [b.id])["cause_conflict"]
    with pytest.raises(articles.ArticleError, match="choose which cause"):
        merging.merge_many(a.id, [b.id], "l2")
    assert merging.merge_many(a.id, [b.id], "l2", cause_from=b.id)["tickets"] == 2
    assert articles.detail(a.id)["root_cause"] == "Proxy blocked the upload port"


def test_merge_routes_for_l2(client):
    a, b, _c = _setup("RT", "RTB")
    r = client.post("/api/v1/kb/merge/preview", json={"target": a.id, "sources": [b.id]})
    assert r.status_code == 200, r.text
    assert r.json()["tickets"] == 2
    assert client.get("/api/v1/kb/duplicates?bot=RTB").status_code == 200
    r = client.post("/api/v1/kb/merge", json={"target": a.id, "sources": [b.id]})
    assert r.status_code == 200
    assert client.post(f"/api/v1/kb/merges/{r.json()['merge_id']}/undo").status_code == 200
    assert client.post("/api/v1/kb/duplicates/ai-same/estimate", json={"a": a.id, "b": b.id}).json()["tokens"] > 0
