"""Reading Jira CSV exports and mapping their columns to knowledge-base fields."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass

# Knowledge-base fields and the Jira column names they are usually exported as.
FIELD_HINTS: dict[str, list[str]] = {
    "key": ["issue key", "key", "issue id"],
    "summary": ["summary", "title"],
    "description": ["description"],
    "status": ["status"],
    "resolution": ["resolution"],
    "root_cause": ["root cause", "custom field (root cause)", "rca", "cause"],
    "resolution_text": ["resolution details", "custom field (resolution details)", "solution",
                        "custom field (solution)", "fix description", "resolution comment"],
    "comments": ["comment", "comments"],
    "components": ["component/s", "components", "component"],
    "created": ["created"],
    "resolved": ["resolved", "resolution date"],
}
REQUIRED_FIELDS = ("key", "summary")
MULTI_FIELDS = ("comments", "components")  # may map to several columns (Jira repeats "Comment")


@dataclass
class CsvTable:
    columns: list[str]
    rows: list[list[str]]


def read_csv(data: bytes) -> CsvTable:
    text = data.decode("utf-8-sig", errors="replace")
    sample = text[:20000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows = list(reader)
    if not rows:
        raise ValueError("The CSV file is empty")
    header = [h.strip() for h in rows[0]]
    # Jira exports repeat column names (Comment, Comment, …) – make them unique: Comment, Comment #2, …
    seen: dict[str, int] = {}
    columns: list[str] = []
    for h in header:
        n = seen.get(h, 0) + 1
        seen[h] = n
        columns.append(h if n == 1 else f"{h} #{n}")
    body = [r + [""] * (len(columns) - len(r)) for r in rows[1:] if any(c.strip() for c in r)]
    return CsvTable(columns=columns, rows=body)


def _base(col: str) -> str:
    return re.sub(r"\s+#\d+$", "", col).strip().lower()


def suggest_mapping(columns: list[str]) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for field, hints in FIELD_HINTS.items():
        matches = [c for c in columns if _base(c) in hints]
        if not matches:
            matches = [c for c in columns if any(h in _base(c) for h in hints if len(h) > 4)]
        if matches:
            mapping[field] = matches if field in MULTI_FIELDS else matches[:1]
    return mapping


def validate_mapping(mapping: dict[str, list[str]], columns: list[str]) -> list[str]:
    errors = [f"'{f}' must be mapped" for f in REQUIRED_FIELDS if not mapping.get(f)]
    for field, cols in mapping.items():
        if field not in FIELD_HINTS:
            errors.append(f"unknown field '{field}'")
        for c in cols:
            if c not in columns:
                errors.append(f"column '{c}' not in file")
    return errors


def row_to_fields(row: list[str], columns: list[str], mapping: dict[str, list[str]]) -> dict:
    idx = {c: i for i, c in enumerate(columns)}
    out: dict[str, str] = {}
    for field, cols in mapping.items():
        values = [row[idx[c]].strip() for c in cols if c in idx and row[idx[c]].strip()]
        out[field] = "\n".join(values) if field in MULTI_FIELDS else (values[0] if values else "")
    # Each "Comment" column of a Jira export is one comment: "12/Jan/26 10:15 AM;user;text".
    comment_cols = [c for c in mapping.get("comments", []) if c in idx]
    if comment_cols:
        out["comment_list"] = []
        for c in comment_cols:
            v = row[idx[c]].strip()
            if not v:
                continue
            parts = v.split(";", 2)
            if len(parts) == 3 and re.match(r"^\d{1,2}/\w{3}/\d{2,4}", parts[0].strip()):
                out["comment_list"].append({"created": parts[0].strip(), "body": parts[2]})
            else:
                out["comment_list"].append({"body": v})
    return out
