"""Code fix from pasted C# code (Phase 1): off until a manager switches it on, secrets block the call, the code is
never stored, the AI answer is a diff for the developers."""

import json

from genie_ai.config import Settings, get_settings
from genie_ai.contracts import ChatReply

CODE = """using System;
namespace Genie.Im.Fidessa
{
    public class Export
    {
        private const string Share = @"\\\\fileserver01\\genie\\out";
        public void Save(Workbook wb, string isin)
        {
            var sheet = wb.Sheets["Prices"];
            sheet.Cells[1, 1].Value = isin;   // ISIN US0378331005 for user 90000001
            Log.Warn("Excel sheet not released for " + isin);
        }
    }
}
"""


def _finding():
    from genie_ai import code_findings
    from genie_ai.intake.log_outcome import classify
    from tests.test_triage import log, rid

    o = classify(log("[WARN] Excel sheet not released for US0378331005;", "[INFO] : Bot Run Completed;").decode(),
                 data_keywords=[])
    code_findings.record("BOT_CFX", "Fidessa GBM", "90000001", rid(), o.warnings, kind="code")
    return code_findings.listing(kind="code", bot="BOT_CFX")["items"][0]["id"]


def test_code_fix_is_off_until_a_manager_switches_it_on(client):
    fid = _finding()
    assert client.get("/api/v1/code-fix/settings").json()["enabled"] is False
    r = client.post(f"/api/v1/code-findings/{fid}/code-fix", json={"code": CODE, "file_name": "Export.cs"})
    assert r.status_code == 409 and "InfoSec" in r.json()["detail"]
    assert client.post("/api/v1/code-fix/settings", json={"enabled": True, "note": ""}).status_code == 400  # needs a note
    assert client.post("/api/v1/code-fix/settings", json={"enabled": True, "note": "InfoSec ref SEC-123"}).json()["enabled"]
    client.post("/api/v1/code-fix/settings", json={"enabled": False, "note": "off again"})


def test_check_blocks_secrets_and_refuses_config(client):
    fid = _finding()
    bad = CODE.replace('var sheet', 'var pwd = "Sup3rSecret!";\n            var sheet')
    r = client.post(f"/api/v1/code-findings/{fid}/code-fix/check", json={"code": bad})
    out = r.json()
    assert r.status_code == 200 and out["ok"] is False and out["blocked"][0]["line"] == 9
    assert "Sup3rSecret" not in r.text and "_excerpt" not in out  # the value and the code never come back
    cs = 'var c = "Data Source=db01;Initial Catalog=x;User Id=svc;Password=y;";'
    assert client.post(f"/api/v1/code-findings/{fid}/code-fix/check", json={"code": cs}).json()["blocked"]
    cfg = '<configuration><connectionStrings><add name="x"/></connectionStrings></configuration>'
    assert client.post(f"/api/v1/code-findings/{fid}/code-fix/check", json={"code": cfg}).status_code == 400
    assert client.post(f"/api/v1/code-findings/{fid}/code-fix/check",
                       json={"code": CODE, "file_name": "app.config"}).status_code == 400
    long = "\n".join(f"int a{i} = {i};" for i in range(500))
    assert client.post(f"/api/v1/code-findings/{fid}/code-fix/check", json={"code": long}).status_code == 400
    part = client.post(f"/api/v1/code-findings/{fid}/code-fix/check", json={"code": long, "line": 420}).json()
    assert part["lines_sent"] == 300 and part["from_line"] <= 420 <= part["to_line"]


def test_code_fix_suggestion_masks_and_never_stores_code(monkeypatch, client):
    from genie_ai import code_fix, l2_suggest
    from genie_ai.connectors import llm
    from genie_ai.db import AiCall, CodeFinding, session_scope

    fid = _finding()
    client.post("/api/v1/code-fix/settings", json={"enabled": True, "note": "InfoSec ref SEC-123"})
    base = get_settings()
    fake = lambda: Settings(llm_provider="openai", llm_base_url="https://ai.example/v1",  # noqa: E731
                            data_dir=base.data_dir, database_url=base.database_url)
    monkeypatch.setattr(l2_suggest, "get_settings", fake)
    monkeypatch.setattr(code_fix, "get_settings", fake)
    sent: list[str] = []

    class FakeChat:
        def __init__(self, *_a, **_k):
            pass

        def complete(self, system, user, *, max_tokens, temperature, json_mode):
            sent.append(user)
            return ChatReply(json.dumps({
                "likely_cause_in_code": "Save() never releases the Excel sheet (line 9).",
                "proposed_change": "Release the sheet in a finally block.",
                "diff": "--- a/Export.cs\n+++ b/Export.cs\n@@ -9,3 +9,6 @@\n-            var sheet = wb.Sheets[\"Prices\"];\n"
                        "+            var sheet = wb.Sheets[\"Prices\"];\n+            try {\n",
                "risk": "Low", "tests": ["Run the Fidessa GBM task twice"], "confidence": 0.7}), 900, 200)

    monkeypatch.setattr(llm, "ChatClient", FakeChat)
    r = client.post(f"/api/v1/code-findings/{fid}/code-fix", json={"code": CODE, "file_name": "Export.cs", "line": 9})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["diff"].startswith("--- a/Export.cs") and out["lines_sent"] == 14
    prompt = sent[0]
    assert "<code>" in prompt and "9| " in prompt
    assert "90000001" not in prompt and "US0378331005" not in prompt and "fileserver01" not in prompt  # masked/redacted
    with session_scope() as s:
        f = s.get(CodeFinding, fid)
        assert "namespace Genie.Im.Fidessa" not in json.dumps(f.code_fix)  # the answer + fingerprint, not the pasted code
        rec = s.query(AiCall).filter(AiCall.ref == f"CF-{fid}").order_by(AiCall.id.desc()).first()
        assert "code omitted" in rec.prompt and "wb.Sheets" not in rec.prompt
    assert client.get(f"/api/v1/code-findings/{fid}").json()["code_fix"]["confidence"] == 0.7
    client.post("/api/v1/code-fix/settings", json={"enabled": False, "note": "off again"})


FIX = {"likely_cause_in_code": "Save() never releases the Excel sheet.", "proposed_change": "Release the sheet in a finally block.",
       "diff": "--- a/Export.cs\n+++ b/Export.cs\n@@ -9,3 +9,6 @@\n-            wb.Save();\n+            try { wb.Save(); }\n"
               "+            finally { Marshal.ReleaseComObject(sheet); }\n",
       "risk": "Low", "tests": ["Run the Fidessa GBM task twice"], "confidence": 0.8, "model": "m", "at": "2026-12-18",
       "by": "l2", "tokens": 1, "cost_usd": 0.0, "file_name": "Export.cs", "lines_sent": 14, "from_line": 1,
       "to_line": 14, "code_sha256": "ab" * 32, "redacted": 0}


class _Jira:
    def __init__(self):
        self.created, self.comments = [], []

    def search_page(self, *a, **k):
        return {"issues": [], "total": 0}

    def create(self, fields):
        self.created.append(fields)
        return "GIAT-900"

    def comment(self, key, body):
        self.comments.append((key, body))


def test_jira_explains_the_accepted_code_fix_in_words_never_the_diff(monkeypatch, client):
    from genie_ai import code_findings
    from genie_ai.config import get_settings
    from genie_ai.db import AuditLog, CodeFinding, KbDocument, session_scope
    from genie_ai.integrations import jira

    fid = _finding()
    with session_scope() as s:  # an old draft: the AI diff copied into L2 notes
        f = s.get(CodeFinding, fid)
        f.code_fix = dict(FIX)
        f.l2_cause = "Excel object not released"
        f.l2_fix = "Release the sheet - see below.\n\nProposed change (AI, not verified):\n" + FIX["diff"]
    assert code_findings.repair_diff_in_notes() == 1
    with session_scope() as s:
        f = s.get(CodeFinding, fid)
        assert f.l2_fix == "Release the sheet - see below." and f.code_fix["diff"] == FIX["diff"]  # diff kept on the finding
        assert "@@" not in s.get(KbDocument, f.kb_doc_id).masked_text

    # not accepted yet → the preview leaves the suggestion out
    p = client.get(f"/api/v1/code-findings/{fid}/jira-preview").json()
    assert p["code_fix_left_out"] is True and "Suggested fix" not in p["description"]
    assert "Release the sheet \\- see below." in p["description"]  # escaped: Jira shows it as typed

    r = client.post(f"/api/v1/code-findings/{fid}/code-fix/accept", json={"accept": True}, headers={"X-Requested-With": "genie"})
    assert r.status_code == 200 and r.json()["code_fix"]["accepted_by"]
    p = client.get(f"/api/v1/code-findings/{fid}/jira-preview").json()
    desc = p["description"]
    for want in ("CF-", "||Likely cause in the code|", "||Suggested fix|Release the sheet in a finally block.|",
                 "||Confidence|High (80%)|", "||Test before release|"):
        assert want in desc, want
    for never in ("@@", "Marshal", "wb.Save", "+++", "http", "90000001"):  # no code, no diff, no link, no user ID
        assert never not in desc, never

    fake = _Jira()
    monkeypatch.setattr("genie_ai.connectors.jira.JiraClient", lambda *a, **k: fake)
    monkeypatch.setattr(jira, "find_by_reference", lambda c, ref: "")
    monkeypatch.setattr(get_settings(), "jira_enabled", True)
    out = client.post(f"/api/v1/code-findings/{fid}/jira", headers={"X-Requested-With": "genie"}).json()
    assert out["jira_key"] == "GIAT-900" and fake.created[0]["description"] == desc

    # accepted again after the ticket exists → one comment, in words
    client.post(f"/api/v1/code-findings/{fid}/code-fix/accept", json={"accept": True}, headers={"X-Requested-With": "genie"})
    assert fake.comments and fake.comments[-1][0] == "GIAT-900" and "@@" not in fake.comments[-1][1]

    # the .patch download for the bot team – audited
    r = client.get(f"/api/v1/code-findings/{fid}/code-fix/patch")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"] and "CF-" in r.headers["content-disposition"]
    assert r.text.startswith("# Genie Pulse CF-") and "@@ -9,3 +9,6 @@" in r.text
    with session_scope() as s:
        assert s.query(AuditLog).filter(AuditLog.action == "code_finding.patch_downloaded").count() == 1
        doc = s.get(KbDocument, s.get(CodeFinding, fid).kb_doc_id)
        assert "@@" not in doc.masked_text and f"CF-{fid}" in doc.resolution
    code_findings.update(fid, "l2", status="ignored")  # take the KB answer out again for the other tests


def test_code_in_l2_notes_never_reaches_jira_as_markup():
    from genie_ai.integrations import jira_format as jf

    t = "Close Excel first - then rerun.\n- step one\n\nwb.Close(true);\nMarshal.ReleaseComObject(wb);"
    out = jf.text_block(t)
    assert "Close Excel first \\- then rerun." in out and "* step one" in out
    assert "wb.Close" not in out and "code omitted" in out
    assert jf.looks_like_code(t) and not jf.looks_like_code("Use the [ISIN] list - 2 items")
    assert jf.strip_code(t) == "Close Excel first - then rerun.\n- step one"
