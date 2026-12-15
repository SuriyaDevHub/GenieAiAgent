"""Email templates: every email renders, is Outlook-safe, and user emails never link to Jira or the console."""

from fastapi.testclient import TestClient

from genie_ai.notify import emails
from genie_ai.notify.templates import Email


def test_every_sample_renders_safely():
    samples = emails.samples()
    kinds = {s["kind"] for s in samples}
    assert {"known_issue_user", "known_issue_resolved", "ticket_l2", "known_issue_regression"} <= kinds
    for s in samples:
        html = s["html"]
        assert html.startswith("<!doctype html>") and "Genie Pulse" in html and "AI L1 Production Support" in html
        assert len(html) < 40_000 and "<script" not in html.lower() and "<img" not in html.lower()
        assert "class=" not in html  # inline styles only – Outlook drops stylesheets
        if s["audience"] == "user":
            assert "/browse/" not in html and "/incidents" not in html  # business users have neither Jira nor console
            assert "Need help?" in html


def test_text_is_escaped():
    html = Email("user", "ok", "Fixed", "<b>x</b>", intro=["a & <i>b</i>"], steps=["<script>"]).html()
    assert "&lt;b&gt;x&lt;/b&gt;" in html and "&lt;script&gt;" in html and "<script>" not in html


def test_gallery_endpoint():
    from genie_ai.api.main import create_app

    with TestClient(create_app()) as c:
        r = c.get("/api/v1/integrations/email/templates")
        assert r.status_code == 200 and len(r.json()) == len(emails.samples())
        bad = c.post("/api/v1/integrations/email/templates/send", json={"kind": "nope", "to": "a@b.test"},
                     headers={"X-Requested-With": "genie"})
        assert bad.status_code in (404, 200)  # 200 only when email is off ("status": "off")
