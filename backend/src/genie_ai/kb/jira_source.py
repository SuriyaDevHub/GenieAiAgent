"""Reading the knowledge-base tickets straight from Jira: epics → their tickets → comments, in batches.

Mirrors the manual export the team used (EPIC_NAMES + SUMMARY_SEARCH_TEXT + comments), but dynamic:
  1. each epic name (or epic key) is resolved to an epic key – by the Epic Name field, else by exact summary
  2. the epics' tickets are read page by page ("Epic Link" in (…) [AND extra JQL]), kept if the summary
     contains one of the search words (word match, any case)
  3. comments come with the search; tickets with more comments than Jira returned are completed page by page
Nothing is masked here – the rows go to the same preprocessing as a CSV export (mask, leak gate, fix evidence).
Reporter / assignee are only compared in memory to mark who wrote a comment; names are never stored.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from genie_ai.config import Settings
from genie_ai.contracts import IntegrationError

EPIC_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]+-\d+$")
BASE_FIELDS = ["summary", "description", "status", "resolution", "resolutiondate", "created", "components",
               "comment", "assignee", "reporter", "issuetype"]


@dataclass
class JiraQuery:
    epic_names: list[str]
    summary_text: str = ""
    extra_jql: str = ""
    max_comments: int = 0
    project_key: str = ""  # the project holding the prod-issue epics (may differ from GENIE_JIRA_PROJECT_KEY); "" = any

    @classmethod
    def from_settings(cls, s: Settings, body: dict | None = None) -> JiraQuery:
        b = body or {}
        names = b.get("epic_names")
        if names is None:
            names = s.kb_jira_epic_names
        return cls(
            epic_names=[n.strip() for n in names if n and n.strip()][:50],
            summary_text=(b.get("summary_text") if b.get("summary_text") is not None else s.kb_jira_summary_text) or "",
            extra_jql=(b.get("extra_jql") if b.get("extra_jql") is not None else s.kb_jira_extra_jql) or "",
            max_comments=int(b.get("max_comments") if b.get("max_comments") is not None else s.kb_jira_max_comments),
            project_key=((b.get("project_key") if b.get("project_key") is not None else s.kb_jira_project_key)
                         or "").strip().upper(),
        )

    def as_dict(self) -> dict:
        return {"epic_names": self.epic_names, "summary_text": self.summary_text, "extra_jql": self.extra_jql,
                "max_comments": self.max_comments, "project_key": self.project_key}


@dataclass
class EpicMatch:
    name: str
    key: str = ""
    summary: str = ""
    found_by: str = ""  # key | epic_name | summary | ""


@dataclass
class FetchResult:
    epics: list[EpicMatch]
    jql: str
    rows: list[dict] = field(default_factory=list)
    scanned: int = 0  # tickets read from Jira
    kept: int = 0  # after the summary filter
    comments: int = 0
    truncated: bool = False


def _quote(v: str) -> str:
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'


PROJECT_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,49}$")


def _project_clause(project: str) -> str:
    if not project:
        return ""
    if not PROJECT_RE.match(project):
        raise IntegrationError(f"'{project}' is not a valid Jira project key")
    return f"project = {project} AND "


def _check_jql(extra: str) -> str:
    extra = (extra or "").strip()
    if not extra:
        return ""
    if re.search(r"\border\s+by\b", extra, re.I):
        raise IntegrationError("Extra JQL must not contain ORDER BY")
    if extra.count("(") != extra.count(")") or extra.count('"') % 2:
        raise IntegrationError("Extra JQL has unbalanced brackets or quotes")
    return extra


def summary_matcher(text: str) -> Callable[[str], bool]:
    words = [w.strip() for w in (text or "").split(",") if w.strip()]
    if not words:
        return lambda _s: True
    rx = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(re.escape(w) for w in words) + r")(?![A-Za-z0-9])", re.I)
    return lambda s: bool(rx.search(s or ""))


def _page_all(client, jql: str, fields: str, page: int, cap: int, progress=None):
    start = 0
    total = None
    while True:
        data = client.search_page(jql, fields=fields, start_at=start, max_results=page)
        issues = data.get("issues", []) or []
        total = int(data.get("total", total if total is not None else len(issues)))
        yield from issues
        start += len(issues)
        if progress:
            progress(start, total)
        if not issues or start >= total or start >= cap:
            return


def resolve_epics(client, names: list[str], s: Settings, project: str = "") -> list[EpicMatch]:
    out: list[EpicMatch] = []
    in_project = _project_clause(project)
    name_field = _quote(s.kb_jira_epic_name_field)
    for name in names:
        m = EpicMatch(name=name)
        if EPIC_KEY_RE.match(name.upper()):
            try:
                data = client.search_page(f"key = {name.upper()}", fields="summary,issuetype", max_results=1)
                issue = (data.get("issues") or [None])[0]
                if issue:
                    m.key, m.summary, m.found_by = issue["key"], issue.get("fields", {}).get("summary", ""), "key"
            except IntegrationError:
                pass
            out.append(m)
            continue
        for jql, how in ((f"{in_project}issuetype = Epic AND {name_field} = {_quote(name)}", "epic_name"),
                         (f"{in_project}issuetype = Epic AND summary ~ {_quote(name)}", "summary")):
            try:
                issues = client.search_page(jql, fields="summary", max_results=20).get("issues", []) or []
            except IntegrationError:
                continue  # e.g. the Epic Name field does not exist on this Jira – try the summary
            if how == "summary":
                issues = [i for i in issues if i.get("fields", {}).get("summary", "").strip().lower() == name.lower()]
            if issues:
                m.key, m.summary, m.found_by = issues[0]["key"], issues[0].get("fields", {}).get("summary", ""), how
                break
        out.append(m)
    return out


def children_jql(epic_keys: list[str], s: Settings, extra: str, project: str = "") -> str:
    link = s.kb_jira_epic_link_jql.strip() or "Epic Link"
    link_ref = link if link.lower() == "parent" else _quote(link)
    jql = f"{_project_clause(project)}{link_ref} in ({', '.join(epic_keys)})"
    extra = _check_jql(extra)
    if extra:
        jql += f" AND ({extra})"
    return jql + " ORDER BY created ASC"


def _person(v) -> str:
    if not isinstance(v, dict):
        return ""
    return str(v.get("key") or v.get("accountId") or v.get("name") or "")


def _comments(client, issue: dict, limit: int) -> list[dict]:
    block = issue.get("fields", {}).get("comment") or {}
    items = list(block.get("comments") or [])
    total = int(block.get("total") or len(items))
    if total > len(items) and hasattr(client, "issue_comments"):
        items = []
        start = 0
        while start < total:
            page = client.issue_comments(issue["key"], start_at=start, max_results=100)
            got = page.get("comments") or []
            items.extend(got)
            start += len(got)
            if not got:
                break
    if limit and len(items) > limit:
        items = items[-limit:]  # the fix is near the end of a ticket
    return items


def to_row(issue: dict, comments: list[dict], s: Settings) -> dict:
    f = issue.get("fields", {}) or {}
    assignee, reporter = _person(f.get("assignee")), _person(f.get("reporter"))

    def role(c: dict) -> str:
        who = _person(c.get("author"))
        return "assignee" if who and who == assignee else "reporter" if who and who == reporter else "other"

    def text(v) -> str:
        if v is None:
            return ""
        if isinstance(v, dict):
            return str(v.get("value") or v.get("name") or "")
        if isinstance(v, list):
            return ", ".join(text(x) for x in v)
        return str(v)

    return {
        "key": issue.get("key", ""),
        "summary": f.get("summary") or "",
        "description": f.get("description") or "",
        "status": text(f.get("status")),
        "resolution": text(f.get("resolution")),
        "created": f.get("created") or "",
        "resolved": f.get("resolutiondate") or "",
        "components": text(f.get("components")),
        "root_cause": text(f.get(s.kb_jira_root_cause_field)) if s.kb_jira_root_cause_field else "",
        "resolution_text": text(f.get(s.kb_jira_resolution_field)) if s.kb_jira_resolution_field else "",
        "comment_list": [{"body": c.get("body") or "", "created": c.get("created") or "", "role": role(c)}
                         for c in comments],
    }


def _client():
    from genie_ai.connectors.jira import JiraClient

    c = JiraClient()
    if not hasattr(c, "search_page"):
        raise IntegrationError("Your connectors/jira.py has no search_page() – copy it from the release "
                               "(docs/CONNECTORS.md) to import tickets from Jira")
    return c


def check(q: JiraQuery, s: Settings) -> dict:
    """Resolve the epics and count the tickets – one small request per epic plus one count; no comments read."""
    if not q.epic_names:
        raise IntegrationError("Enter at least one epic name or epic key")
    client = _client()
    epics = resolve_epics(client, q.epic_names, s, q.project_key)
    keys = [e.key for e in epics if e.key]
    total = 0
    jql = ""
    if keys:
        jql = children_jql(keys, s, q.extra_jql, q.project_key)
        total = int(client.search_page(jql, fields="summary", max_results=1).get("total", 0))
    return {"epics": [e.__dict__ for e in epics], "jql": jql, "tickets_in_epics": total,
            "summary_filter": q.summary_text or "(none)"}


def fetch(q: JiraQuery, s: Settings, progress: Callable[[str], None] | None = None) -> FetchResult:
    if not q.epic_names:
        raise IntegrationError("Enter at least one epic name or epic key")
    client = _client()
    epics = resolve_epics(client, q.epic_names, s, q.project_key)
    keys = [e.key for e in epics if e.key]
    if not keys:
        raise IntegrationError("None of the epics was found in Jira – check the names (Epic Name field) or use keys")
    jql = children_jql(keys, s, q.extra_jql, q.project_key)
    fields = ",".join(BASE_FIELDS + [f for f in (s.kb_jira_root_cause_field, s.kb_jira_resolution_field) if f])
    keep = summary_matcher(q.summary_text)
    res = FetchResult(epics=epics, jql=jql)

    def page_progress(done: int, total: int) -> None:
        if progress:
            progress(f"read {min(done, total)}/{total} tickets from Jira")

    for issue in _page_all(client, jql, fields, max(1, min(s.kb_jira_page_size, 100)), s.kb_jira_max_issues,
                           page_progress):
        res.scanned += 1
        if res.scanned > s.kb_jira_max_issues:
            res.truncated = True
            break
        if not keep(issue.get("fields", {}).get("summary", "")):
            continue
        comments = _comments(client, issue, q.max_comments)
        res.comments += len(comments)
        res.rows.append(to_row(issue, comments, s))
    res.kept = len(res.rows)
    return res
