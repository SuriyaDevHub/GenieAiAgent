"""The built-in connectors satisfy the contract the core relies on (genie_ai/contract_check.py)."""

import pytest

from genie_ai import contract_check


def test_built_in_connectors_match_contract():
    assert contract_check.check() == []


def test_contract_check_reports_a_broken_connector(monkeypatch):
    from genie_ai.connectors import jira

    class Broken:
        def __init__(self):
            pass

        def create(self, fields, project):  # extra required parameter, and other methods missing
            return ""

    monkeypatch.setattr(jira, "JiraClient", Broken)
    problems = contract_check.check()
    assert any("must have method myself()" in p for p in problems)
    assert any("JiraClient.create: extra parameters" in p for p in problems)


def test_startup_refuses_broken_connectors(monkeypatch):
    from genie_ai.connectors import graph

    monkeypatch.delattr(graph, "check_signin")
    from fastapi.testclient import TestClient

    from genie_ai.api.main import create_app

    with pytest.raises(RuntimeError, match="check_signin"):
        with TestClient(create_app()):
            pass
