"""L2's My Work list, claiming items, and taking a run out of its known issue."""

from genie_ai import known_issues, work
from genie_ai.db import Incident, session_scope
from tests.test_known_issues import LOCKED, _run


def _group(bot):
    runs = [_run(bot, "Task A", f"w{n}", LOCKED) for n in range(3)]
    with session_scope() as s:
        ki_id = s.get(Incident, runs[0].id).known_issue_id
    assert ki_id
    return runs, ki_id


def test_my_work_lists_new_known_problem_and_claims():
    _, ki_id = _group("WORK_A")
    res = work.listing("l2.one")
    card = next(i for i in res["items"] if i["key"] == f"ki:{ki_id}")
    assert card["group"] == "known" and card["action"] == "Review or raise Jira ticket" and card["to"] == f"/incidents/known/{ki_id}"
    assert "3 run(s) of 3 user(s)" in card["why"] and not card["urgent"]
    # no user IDs on cards
    assert not any("w0" in (i["title"] + i["why"]) for i in res["items"])
    work.claim(card["key"], "l2.one")
    assert next(i for i in work.listing("l2.one")["items"] if i["key"] == card["key"])["mine"]
    try:
        work.claim(card["key"], "l2.two")
        raise AssertionError("second person must not take it silently")
    except ValueError as e:
        assert "l2.one" in str(e)
    work.claim(card["key"], "l2.two", take_over=True)
    assert next(i for i in work.listing("l2.one")["items"] if i["key"] == card["key"])["claimed_by"] == "l2.two"
    work.release(card["key"], "l2.two")
    assert next(i for i in work.listing("l2.one")["items"] if i["key"] == card["key"])["claimed_by"] == ""


def test_removed_run_is_handled_on_its_own_and_never_regrouped():
    runs, ki_id = _group("WORK_B")
    out = known_issues.move_incident(runs[1].id, None, "l2.one", "different file, user's own PC")
    assert out["removed_from"] == ki_id
    with session_scope() as s:
        inc = s.get(Incident, runs[1].id)
        assert inc.known_issue_id is None and inc.ki_removed_from == ki_id and inc.review_verdict == ""
    assert known_issues.get(ki_id)["runs"] == 2
    known_issues.rebuild("l2.one")  # "Group again" leaves L2's decision alone
    assert known_issues.after_incident(runs[1].id) is None
    with session_scope() as s:
        assert s.get(Incident, runs[1].id).known_issue_id is None
    card = next(i for i in work.listing("l2.one")["items"] if i["key"] == f"inc:{runs[1].id}")
    assert f"Removed from KI-{ki_id}" in card["why"]
    # moving it back on purpose still works
    known_issues.move_incident(runs[1].id, ki_id, "l2.one", "same cause after all")
    with session_scope() as s:
        assert s.get(Incident, runs[1].id).known_issue_id == ki_id


def test_work_api(client):
    r = client.get("/api/v1/work")
    assert r.status_code == 200 and "items" in r.json()
