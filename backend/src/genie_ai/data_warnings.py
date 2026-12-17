"""Data warnings: [WARNING] [DATA] lines – problems in the user's input that the bot carried on with (duplicate ISINs,
blank values …). Console only: no incident, no ticket, no email. L2 tells the user if they come back about the output.

They are stored as code findings with kind "data", so they share the grouping, the L2 cause/fix notes and the
knowledge-base sync. Legacy logs without the [DATA] tag count as data warnings when they match a keyword L2 keeps here.
"""

from __future__ import annotations

from genie_ai.db import ControlSetting, audit, session_scope

KEY = "data_warnings"
DEFAULT_KEYWORDS = ["duplicate isin", "duplicate sedol", "duplicate cusip", "duplicate record", "duplicate row",
                    "missing value", "blank value", "empty value", "invalid isin", "invalid format"]


def keywords() -> list[str]:
    try:
        with session_scope() as s:
            row = s.get(ControlSetting, KEY)
            if row and isinstance(row.value, dict) and isinstance(row.value.get("keywords"), list):
                return [str(k) for k in row.value["keywords"]]
    except Exception:  # noqa: BLE001 – no database (e.g. Log Lab unit use): defaults
        pass
    return list(DEFAULT_KEYWORDS)


def set_keywords(values: list[str], actor: str) -> list[str]:
    clean: list[str] = []
    for v in values:
        k = " ".join(str(v).split()).lower()[:60]
        if len(k) >= 4 and k not in clean:
            clean.append(k)
    if len(clean) > 50:
        raise ValueError("at most 50 keywords")
    with session_scope() as s:
        row = s.get(ControlSetting, KEY) or ControlSetting(key=KEY)
        old = dict(row.value or {})
        row.value, row.updated_by = {"keywords": clean}, actor
        s.merge(row)
        audit(s, actor, "data_warnings.keywords_changed", "control", KEY, old=old.get("keywords"), new=clean)
    return clean
