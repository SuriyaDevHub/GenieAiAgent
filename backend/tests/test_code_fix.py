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
