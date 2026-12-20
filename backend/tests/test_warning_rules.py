"""Known-error rules: "treat as a warning" for exceptions the developers expect, and add-only built-in rules."""

from sqlalchemy import select

from genie_ai import rules_store
from genie_ai.config import get_settings
from genie_ai.db import ControlSetting, Incident, RuleDef, session_scope
from genie_ai.intake.log_outcome import classify
from genie_ai.intake.processor import process_run
from genie_ai.triage.knowledge import get_knowledge
from tests.test_triage import log, rid

EXPECTED = "[ERROR] : Genie.Bonds.PriceStaleException: Price older than one day, bond skipped;"
WARN_RULE = {"title": "Stale price – expected", "action": "warning",
             "match": {"exception_types": ["PriceStaleException"]}}


def _add_warning_rule():
    rules_store.save("rule", "PRICE_STALE_EXPECTED", WARN_RULE, "tester")


def _drop_warning_rule():
    with session_scope() as s:
        row = s.get(RuleDef, "PRICE_STALE_EXPECTED")
        if row is not None:
            s.delete(row)
    get_knowledge(get_settings(), reload=True)


def test_completed_run_with_only_expected_errors_is_a_warning_not_an_incident():
    _add_warning_rule()
    try:
        text = log("[INFO] : Loading bonds;", EXPECTED, "[INFO] : Bot Run Completed;").decode()
        out = classify(text, bot="WR", task="Bonds")
        assert out.kind == "warnings" and not out.is_error and out.expected == {"PRICE_STALE_EXPECTED": 1}
        assert [r.line_no for r in out.warnings] and out.expected_lines  # becomes a code finding, not an incident
    finally:
        _drop_warning_rule()


def test_expected_error_in_a_run_that_did_not_finish_is_still_an_incident():
    _add_warning_rule()
    try:
        out = classify(log("[INFO] : Loading bonds;", EXPECTED).decode(), bot="WR2", task="Bonds")
        assert out.is_error and not out.expected
    finally:
        _drop_warning_rule()


def test_expected_error_is_never_the_primary_cause():
    _add_warning_rule()
    try:
        raw = log("[INFO] : Loading bonds;", EXPECTED,
                  "[ERROR] : Genie.Common.AllocationException: Allocation could not be written;",
                  "[INFO] : Bot Run Completed;")
        inc = process_run(rid(), {"bot": "WR3", "task": "Bonds", "user_id": "90000001"}, raw, origin="log_fallback")
        assert inc is not None
        with session_scope() as s:
            row = s.get(Incident, inc.id)
            assert "AllocationException" in (row.exception_type or "")
    finally:
        _drop_warning_rule()


def test_warning_action_refused_for_hangs():
    import pytest

    with pytest.raises(rules_store.RuleError):
        rules_store.clean_rule({**WARN_RULE, "match": {"failure_type": "HANG"}})


def test_new_built_in_rules_are_added_once_in_order_and_edits_are_kept():
    settings = get_settings()
    get_knowledge(settings, reload=True)  # rules are seeded into the database
    with session_scope() as s:
        s.delete(s.get(RuleDef, "OUT_OF_MEMORY"))
        s.delete(s.get(ControlSetting, rules_store.BUILTIN_KEY)) if s.get(ControlSetting, rules_store.BUILTIN_KEY) else None
        edited = s.get(RuleDef, "DISK_FULL")
        edited.data = {**edited.data, "message": "Edited by L2."}
    added = rules_store.add_new_builtin_rules(settings)
    assert added == ["OUT_OF_MEMORY"]
    assert rules_store.add_new_builtin_rules(settings) == []
    with session_scope() as s:
        order = [r.id for r in s.scalars(select(RuleDef).order_by(RuleDef.position))]
        assert order.index("OUT_OF_MEMORY") == order.index("BOT_FILES_INCOMPLETE") + 1
        assert s.get(RuleDef, "DISK_FULL").data["message"] == "Edited by L2."
