"""The standard Genie Jira layout: summary, labels, 7 sections, and updates that never touch L2's text."""

from datetime import UTC, datetime, timedelta

from genie_ai.integrations import jira_format as jf
from genie_ai.kb.description_sections import split_sections
from genie_ai.kb.preprocess import clean_jira_markup


def _members(n: int, users: int) -> list[jf.Member]:
    t = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    return [jf.Member(i + 1, t + timedelta(minutes=i), f"9000000{i % users}", "DMDS Bond Set-up", asked=True)
            for i in range(n)]


def test_summary_and_labels():
    assert jf.summary("IM", "DMDS Bond Set-up", "Bot failed to click\n a button") == \
        "IM - DMDS Bond Set-up - Bot failed to click a button"
    assert jf.summary("IM", "", "x") == "IM - x"
    assert jf.labels() == ["GENIE-AI-Support"] and jf.labels(12) == ["GENIE-AI-Support", "KI-12"]


def test_users_are_counts_and_logs_are_links():
    m = _members(4, 2)
    u, logs = jf.users_section(m), jf.logs_section(m)
    assert "|*2*| |*4*|" in u and "90000000, 90000001" in u and "90000000" not in logs  # IDs in users, never logs
    assert logs.count("|INC-") == 4
    many = jf.logs_section(_members(60, 3))
    assert many.count("|INC-") == jf.MAX_LOG_LINES and "… and 10 more" in many


def test_merge_keeps_l2_sections_and_everything_l2_typed():
    desc = jf.render({"problem": "P", "ai_rca": "A", "l1": "L", "users": jf.users_section(_members(1, 1)),
                      "logs": jf.logs_section(_members(1, 1))}, jf.reference(ki_id=7))
    # L2 fills its sections and adds a note to the problem statement
    edited = (desc.replace("h3. L2 RCA:\nTo be filled by L2", "h3. L2 RCA:\nRace condition in split")
                  .replace("h3. L2 Resolution:\nTo be filled by L2", "h3. L2 Resolution:\nBot 2.4.1 deployed")
                  .replace("h3. Problem statement:\nP", "h3. Problem statement:\nP\nL2 note: seen on Citrix only"))
    merged = jf.merge(edited, {"problem": "NEW", "users": jf.users_section(_members(5, 3)),
                               "logs": jf.logs_section(_members(5, 3))})
    assert "|3|90000000, 90000001, 90000002|5|" in merged and merged.count("|INC-") == 5
    assert "L2 note: seen on Citrix only" in merged and "NEW" not in merged  # filled section untouched
    assert "Race condition in split" in merged and "Bot 2.4.1 deployed" in merged
    assert merged.rstrip().endswith("created by Genie Pulse (AI L1 Production Support)")
    # the knowledge base reads only L2's sections as cause / fix – never the AI-RCA or the L1 resolution
    sec = split_sections(clean_jira_markup(merged))
    assert sec.cause == "Race condition in split" and sec.resolution == "Bot 2.4.1 deployed"
    assert "P" in sec.problem
    # unfilled L2 sections count as empty
    assert split_sections(clean_jira_markup(desc)).resolution == ""


def test_changed_layout_is_never_overwritten():
    desc = jf.render({"problem": "P"}, "R-1")
    assert jf.merge(desc.replace("h3. Users Affected:", "Users:"), {"users": "x"}) is None
    assert jf.merge("free text written by L2", {"users": "x"}) is None


def test_users_affected_split_by_bot_and_task():
    t = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    m = [jf.Member(1, t, "90000001", "DMDS Bond Set-up", "IM", True), jf.Member(2, t, "90000002", "DMDS Bond Set-up", "IM", True),
         jf.Member(3, t, "90000001", "DMDS Bond Set-up", "IM", True), jf.Member(4, t, "90000001", "MF Task", "IM", True)]
    u = jf.users_section(m)
    lines = u.splitlines()
    assert lines[0] == "||Bot||Task||Users||Employee numbers||Failed runs||First seen||Last seen||"
    assert lines[1].startswith("|IM|DMDS Bond Set-up|2|90000001, 90000002|3|")  # busiest first
    assert lines[2].startswith("|IM|MF Task|1|90000001|1|")
    assert lines[3].startswith("|*Total*|*2 tasks*|*2*| |*4*|")
    assert "counted in each task row but once in the total" in u  # 90000001 is in both tasks


def test_users_affected_shows_employee_numbers_only():
    t = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    ids = [f"452{n:04d}" for n in range(45)] + ["john.roe@example.com"]
    u = jf.users_section([jf.Member(i + 1, t, x, "T", "IM", True) for i, x in enumerate(ids)])
    assert "4520000" in u and "+6 more" in u and "@" not in u


def test_open_tickets_get_the_task_table_once():
    from genie_ai.db import ControlSetting, JiraTicket, session_scope, utcnow
    from genie_ai.integrations import jira

    with session_scope() as s:
        s.query(ControlSetting).filter(ControlSetting.key == jira.USERS_LAYOUT_KEY).delete()
        s.add(JiraTicket(key="GIAT-T1", bot="IM", layout=jf.LAYOUT, status_category="indeterminate",
                         created_at=utcnow() - timedelta(days=2), desc_updated_at=utcnow()))
        s.add(JiraTicket(key="GIAT-T2", bot="IM", layout=jf.LAYOUT, status_category="done",
                         created_at=utcnow() - timedelta(days=2)))
    assert jira._mark_all_once() >= 1
    with session_scope() as s:
        t1, t2 = s.get(JiraTicket, "GIAT-T1"), s.get(JiraTicket, "GIAT-T2")
        assert t1.desc_dirty and t1.desc_updated_at is None and not t2.desc_dirty  # closed tickets untouched
    assert jira._mark_all_once() == 0  # once only


def test_users_affected_lists_only_users_who_asked_or_ran_overnight():
    t = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    m = [jf.Member(1, t, "90000001", "T", "IM", asked=True), jf.Member(2, t, "90000002", "T", "IM", auto=True),
         jf.Member(3, t, "90000003", "T", "IM"), jf.Member(4, t, "90000004", "T", "IM"),
         jf.Member(5, t, "90000004", "T", "IM")]
    u = jf.users_section(m, "KI-3")
    assert "90000001" in u and "90000002 (overnight run)" in u
    assert "90000003" not in u and "90000004" not in u  # hit it but did not ask: counted only
    assert "without asking to be added: *2 user(s), 3 run(s)* – see KI-3 in Genie Pulse" in u
    nobody = jf.users_section([jf.Member(1, t, "90000003", "T", "IM")], "KI-4")
    assert nobody.startswith("_No user has asked to be added yet") and "90000003" not in nobody
