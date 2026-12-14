"""Check that genie_ai/connectors/ provides everything the core calls (names and signatures, no network).

Run after putting your own connector files in place:   python -m genie_ai.contract_check
The service runs the same check at start-up and refuses to start, naming the problem, if anything is missing.
"""

from __future__ import annotations

import importlib
import inspect
import sys

# module -> {name: required leading parameter names}
CONTRACT: dict[str, dict[str, list[str]]] = {
    "storage": {"get_store": ["settings"], "get_log_store": ["settings"], "reset_store": []},
    "ai_auth": {"get_ai_auth": ["settings"]},
    "embeddings": {"get_embedder": ["settings"]},
    "llm": {"ChatClient": ["settings"]},
    "jira": {"JiraClient": []},
    "graph": {"send_mail": ["to", "subject", "html"], "find_user": ["odata_filter"], "check_signin": []},
    "http": {"make_client": ["timeout"], "safe_error": ["service", "r"]},
    "sso": {"authenticate": ["username", "password"]},
    "genie_auth": {"get_genie_auth_client": ["settings", "psid"], "clear_genie_auth_cache": []},
}
# Needed only when the matching setting uses them (a connectors/ folder without ews_mail.py is fine otherwise).
WHEN_USED: dict[str, dict[str, list[str]]] = {
    "ews_mail": {"send_mail": ["to", "subject", "html"], "check_signin": [], "find_user": ["user_id"]},
}
METHODS: dict[tuple[str, str], dict[str, list[str]]] = {
    ("llm", "ChatClient"): {"complete": ["system", "user"]},
    ("jira", "JiraClient"): {"myself": [], "project": [], "search": ["jql"], "create": ["fields"],
                             "comment": ["key", "body"], "add_watcher": ["key", "username"],
                             "attach": ["key", "filename", "data"]},
}
KEYWORD_ONLY = {("llm", "ChatClient", "complete"): {"max_tokens", "temperature", "json_mode"}}
SHARED_ERRORS = {"http": ["IntegrationError"], "ai_auth": ["AiAuthError"], "llm": ["ChatError", "AiAuthError"],
                 "sso": ["AuthFailed", "IntegrationError"]}


def _params(fn) -> list[inspect.Parameter]:
    return [p for p in inspect.signature(fn).parameters.values() if p.name != "self"]


def _sig_problem(fn, required: list[str], where: str) -> str | None:
    ps = [p for p in _params(fn) if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    names = [p.name for p in ps]
    if names[: len(required)] != required:
        return f"{where}: expected parameters {required}, found {names}"
    extra = [p.name for p in ps[len(required):] if p.default is inspect.Parameter.empty]
    if extra:
        return f"{where}: extra parameters without defaults: {extra}"
    return None


def check() -> list[str]:
    """Return a list of problems (empty = the connectors match the contract)."""
    from genie_ai import contracts
    from genie_ai.config import get_settings

    problems: list[str] = []
    wanted = dict(CONTRACT)
    if "ews" in (get_settings().notify_provider, get_settings().directory_provider):
        wanted["ews_mail"] = WHEN_USED["ews_mail"]
    for module, names in wanted.items():
        try:
            mod = importlib.import_module(f"genie_ai.connectors.{module}")
        except Exception as e:  # noqa: BLE001
            problems.append(f"connectors/{module}.py cannot be imported: {type(e).__name__}: {e}")
            continue
        for name, required in names.items():
            if not hasattr(mod, name):
                problems.append(f"connectors/{module}.py must define {name}")
                continue
            obj = getattr(mod, name)
            p = _sig_problem(obj.__init__ if inspect.isclass(obj) else obj, required, f"connectors/{module}.py {name}")
            if p:
                problems.append(p)
            for meth, req in METHODS.get((module, name), {}).items():
                if not hasattr(obj, meth):
                    problems.append(f"connectors/{module}.py {name} must have method {meth}()")
                    continue
                p = _sig_problem(getattr(obj, meth), req, f"connectors/{module}.py {name}.{meth}")
                if p:
                    problems.append(p)
                missing = KEYWORD_ONLY.get((module, name, meth), set()) - {x.name for x in _params(getattr(obj, meth))}
                if missing:
                    problems.append(f"connectors/{module}.py {name}.{meth} must accept {sorted(missing)}")
        for err in SHARED_ERRORS.get(module, []):
            if hasattr(mod, err) and getattr(mod, err) is not getattr(contracts, err):
                problems.append(f"connectors/{module}.py must use {err} from genie_ai.contracts, not its own class")
    return problems


def main() -> int:
    problems = check()
    for p in problems:
        print(f"FAIL  {p}")
    print("Connector contract: " + ("OK" if not problems else f"{len(problems)} problem(s)"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
