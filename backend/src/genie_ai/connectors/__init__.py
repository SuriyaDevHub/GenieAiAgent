"""Connectivity layer: the ONLY code that talks to S3, the AI platform, Jira, Exchange and Genie Auth.

Each site may keep its own version of this folder. When taking a new release, copy everything EXCEPT this folder.
The functions the core calls are listed in docs/CONNECTORS.md and checked by tests/test_connector_contract.py;
shared types and errors come from genie_ai/contracts.py (core-owned, do not copy them in here).
"""
