"""The Jira description's "Problem statement: … Resolution description: …" layout feeds the knowledge base."""

from genie_ai.kb.description_sections import contradicted, is_resolved, split_sections
from genie_ai.kb.fix_evidence import Comment, find_fix
from genie_ai.kb.preprocess import clean_jira_markup, prepare_document
from genie_ai.masking.masker import LeakGate, get_masker


def sp(text: str):
    return split_sections(clean_jira_markup(text))


def test_team_layout_and_variants():
    s = sp("Problem statement: Bot fails at login for user 90000001.\n\nResolution description: Reset the ICON "
           "password and reran the bot.")
    assert "fails at login" in s.problem and s.resolution.startswith("Reset the ICON password")
    s = sp("h3. Issue\nExcel COM error on save\nh3. Root Cause\nOld Office build\nh3. Fix\nUpgraded Office, reran")
    assert s.problem.startswith("Excel COM") and s.cause == "Old Office build" and "Upgraded Office" in s.resolution
    s = sp("Issue: Login failed for user. RCA: password expired. Fix: reset password via portal.")
    assert (s.problem, s.cause, s.resolution) == ("Login failed for user.", "password expired.",
                                                  "reset password via portal.")
    s = sp("*Problem Statement:* window not found\n*Steps to reproduce:* run task\n*Resolution Description:* TBD")
    assert s.problem == "window not found" and s.resolution == ""  # placeholder; steps are never the problem
    s = sp("The fix: was not obvious. Bot stopped at step 3.")  # no headings → whole text is the problem
    assert not s.structured and s.resolution == ""


def test_resolved_status_and_contradiction():
    assert is_resolved("Done", "") and is_resolved("In Progress", "2026-11-02") and not is_resolved("Open", "")
    assert contradicted(["tried that", "still failing after the reset"])
    assert not contradicted(["reran, working now"])


def _fix(desc: str, comments: list[str], resolved: bool):
    cs = [Comment(n=i + 1, text=t, at=f"2026-11-0{i + 1}", role="assignee") for i, t in enumerate(comments)]
    return find_fix(cs, root_cause_field="", resolution_field="", resolved_at="", min_score=3.0,
                    sections=sp(desc), resolved=resolved)


def test_trust_order():
    desc = "Problem statement: COM error\nRoot cause: Office update\nResolution description: Repaired Office, reran OK"
    f = _fix(desc, ["any update?"], resolved=True)
    assert (f.tier, f.fix_source, f.root_cause) == ("A", "description", "Office update")
    assert f.resolution.startswith("Repaired Office")
    assert _fix(desc, [], resolved=False).tier == "B"                       # not resolved yet → L2 review
    bad = _fix(desc, ["fix applied", "still failing, reopened"], resolved=True)
    assert bad.tier == "B" and "contradicted" in bad.evidence[0]["labels"]
    # No resolution section → falls back to the comments, as before.
    f = _fix("Problem statement: COM error\nResolution description: N/A",
             ["Root cause was a stale Excel process; killed it and reran the bot – working now"], resolved=True)
    assert f.fix_source == "comment" and f.tier == "B"


def test_prepared_document_uses_problem_for_search_and_masks_sections():
    d = prepare_document(
        {"key": "GEN-1", "status": "Done", "resolved": "2026-11-02", "summary": "IM bot fails",
         "description": "Problem statement: ICON login fails for user 90000001 on ISIN US0378331005\n"
                        "Resolution description: Unlocked the ICON account and reran."},
        masker=get_masker(), leak_gate=LeakGate(get_masker()), library_namespaces=[], include_statuses=[],
        require_resolution_text=False, max_chars=2000)
    assert d.tier == "A" and d.fix_source == "description" and d.resolution.startswith("Unlocked the ICON account")
    assert "Unlocked" not in d.symptom_text and "ICON login fails" in d.symptom_text  # search on the problem only
    assert d.sections and "90000001" not in str(d.sections) and "US0378331005" not in str(d.sections)
