"""Code findings: [WARN]/[WARNING] lines – code issues that did not stop the bot run.

They never reach the user (no incident, no email, no rerun). L2 sees them grouped by warning type per bot, can note the
cause and fix, mark them fixed or ignored, and raise one Jira ticket per finding for the bot team. A cause + fix saved by
L2 becomes an approved (Tier A) knowledge-base answer, used for users at the next index build.
"""

from __future__ import annotations

import hashlib
import logging
import re

from sqlalchemy import func, select

from genie_ai.db import CodeFinding, CodeFindingHit, KbDocument, KbImport, audit, session_scope, utcnow
from genie_ai.masking.masker import get_masker
from genie_ai.parsing.log_parser import Record
from genie_ai.parsing.signature import normalise_message

log = logging.getLogger(__name__)
STATUSES = ("new", "acknowledged", "fixed", "ignored")
KB_IMPORT_NAME = "Code findings (L2)"


KINDS = ("code", "data")


def signature(bot: str, message: str, kind: str = "code") -> str:
    tag = "warn" if kind == "code" else "data"
    return hashlib.sha1(f"{bot.lower()}|{tag}|{message}".encode()).hexdigest()[:40]


def kind_of(f: CodeFinding) -> str:
    return f.kind or "code"


def record(bot: str, task: str, user_id: str, run_id: str, warnings: list[Record], incident_id: int | None = None,
           masked: bool = False, kind: str = "code") -> int:
    """Store the warnings of one run. `masked` = the records come from already-masked text. Returns findings touched."""
    if not warnings:
        return 0
    m = get_masker()
    grouped: dict[str, tuple[str, str, int]] = {}
    for r in warnings:
        text = r.full_text if masked else m.mask(r.full_text).text
        if kind == "data":
            from genie_ai.intake.log_outcome import strip_data_tag

            text = strip_data_tag(text)
        first = text.splitlines()[0] if text else ""
        norm = normalise_message(first)[:2000]
        if not norm:
            continue
        sig = signature(bot, norm, kind)
        _, sample, n = grouped.get(sig, (norm, "\n".join(text.splitlines()[:6])[:1500], 0))
        grouped[sig] = (norm, sample, n + 1)
    now = utcnow()
    with session_scope() as s:
        for sig, (norm, sample, n) in grouped.items():
            f = s.scalar(select(CodeFinding).where(CodeFinding.signature == sig))
            if f is None:
                f = CodeFinding(bot=bot, signature=sig, message=norm, sample=sample, first_seen=now, occurrences=0,
                                kind=kind)
                s.add(f)
                s.flush()
            if s.scalar(select(CodeFindingHit.id).where(CodeFindingHit.finding_id == f.id,
                                                        CodeFindingHit.run_id == run_id)):
                continue  # the same run processed twice
            f.occurrences += n
            f.last_seen = now
            if f.status == "fixed":  # it came back after it was marked fixed
                f.status = "acknowledged"
                audit(s, "system", "code_finding.back_after_fix", "code_finding", f.id, run_id=run_id)
            s.add(CodeFindingHit(finding_id=f.id, run_id=run_id, bot=bot, task=task, user_id=user_id,
                                 incident_id=incident_id, count=n, seen_at=now))
    return len(grouped)


def _row(s, f: CodeFinding, show_users: bool) -> dict:
    hits = list(s.execute(select(CodeFindingHit.task, CodeFindingHit.user_id).where(CodeFindingHit.finding_id == f.id)))
    return {"id": f.id, "kind": kind_of(f), "bot": f.bot, "message": f.message, "status": f.status, "occurrences": f.occurrences,
            "runs": len(hits), "users": len({u for _, u in hits if u}), "tasks": sorted({t for t, _ in hits if t}),
            "first_seen": f.first_seen, "last_seen": f.last_seen, "jira_key": f.jira_key, "fixed_in": f.fixed_in,
            "has_fix": bool(f.l2_fix), "in_kb": bool(f.kb_doc_id)}


def _kind_filter(q, kind: str):
    if kind == "data":
        return q.where(CodeFinding.kind == "data")
    if kind == "code":
        return q.where((CodeFinding.kind == "code") | CodeFinding.kind.is_(None))
    return q


def listing(status: str = "", bot: str = "", show_users: bool = False, kind: str = "") -> dict:
    with session_scope() as s:
        q = _kind_filter(select(CodeFinding), kind)
        if status == "open":
            q = q.where(CodeFinding.status.in_(("new", "acknowledged")))
        elif status:
            q = q.where(CodeFinding.status == status)
        if bot:
            q = q.where(CodeFinding.bot == bot)
        items = [_row(s, f, show_users) for f in s.scalars(q.order_by(CodeFinding.last_seen.desc()).limit(500))]
        counts = dict(s.execute(_kind_filter(select(CodeFinding.status, func.count()), kind)
                                .group_by(CodeFinding.status)).all())
    return {"items": items, "counts": {k: counts.get(k, 0) for k in STATUSES}}


def get(fid: int, show_users: bool = False) -> dict:
    with session_scope() as s:
        f = s.get(CodeFinding, fid)
        if f is None:
            raise KeyError(fid)
        out = _row(s, f, show_users)
        from genie_ai.config import get_settings
        from genie_ai.l2_suggest import MAX_OUT

        st = get_settings()
        est = 1500 + MAX_OUT  # typical prompt + the answer cap
        out.update(sample=f.sample, l2_cause=f.l2_cause, l2_fix=f.l2_fix, updated_by=f.updated_by,
                   updated_at=f.updated_at, signature=f.signature, ai_suggestion=f.ai_suggestion, code_fix=f.code_fix,
                   ai_available=st.llm_provider != "none",
                   ai_estimate={"tokens": est, "cost_usd": round(1500 / 1e6 * st.llm_price_in_per_1m
                                                                 + MAX_OUT / 1e6 * st.llm_price_out_per_1m, 5)})
        hits = list(s.scalars(select(CodeFindingHit).where(CodeFindingHit.finding_id == fid)
                              .order_by(CodeFindingHit.seen_at.desc()).limit(50)))
        names: dict[str, str] = {}
        out["recent_runs"] = [{"run_id": h.run_id, "task": h.task, "count": h.count, "seen_at": h.seen_at,
                               "incident_id": h.incident_id,
                               "user": h.user_id if show_users else names.setdefault(h.user_id, f"User {len(names) + 1}")}
                              for h in hits]
    return out


def update(fid: int, actor: str, *, status: str | None = None, l2_cause: str | None = None,
           l2_fix: str | None = None, fixed_in: str | None = None, jira_key: str | None = None) -> dict:
    m = get_masker()
    with session_scope() as s:
        f = s.get(CodeFinding, fid)
        if f is None:
            raise KeyError(fid)
        if status is not None:
            if status not in STATUSES:
                raise ValueError(f"unknown status '{status}'")
            f.status = status
        if l2_cause is not None:
            f.l2_cause = m.mask(l2_cause.strip()).text[:4000]
        if l2_fix is not None:
            f.l2_fix = m.mask(l2_fix.strip()).text[:4000]
        if fixed_in is not None:
            f.fixed_in = fixed_in.strip()[:50]
        if jira_key is not None:
            from genie_ai.integrations.jira import KEY_RE

            k = jira_key.strip().upper()
            if k and not KEY_RE.match(k):
                raise ValueError(f"'{k}' is not a Jira key")
            f.jira_key = k
        f.updated_by, f.updated_at = actor, utcnow()
        audit(s, actor, "code_finding.updated", "code_finding", fid, status=f.status, has_fix=bool(f.l2_fix))
        _sync_kb(s, f)
    return get(fid, show_users=True)


def _sync_kb(s, f: CodeFinding) -> None:
    """L2's cause + fix → an approved (Tier A) knowledge-base answer; removed again when the fix is cleared/ignored."""
    usable = bool(f.l2_fix) and f.status != "ignored"
    doc = s.get(KbDocument, f.kb_doc_id) if f.kb_doc_id else None
    if not usable:
        if doc is not None:
            doc.included, doc.exclude_reason = False, "code finding fix removed or ignored"
        return
    imp = s.scalar(select(KbImport).where(KbImport.source == "findings"))
    if imp is None:
        imp = KbImport(filename=KB_IMPORT_NAME, uploaded_by="system", source="findings", status="processed",
                       stats={"note": "L2 notes on code findings"})
        s.add(imp)
        s.flush()
    what = "Input data warning in the bot log" if kind_of(f) == "data" else "Warning in the bot log"
    from genie_ai.integrations.jira_format import strip_code

    cause = strip_code(f.l2_cause or "") or "–"
    fix = strip_code(f.l2_fix or "")
    if (f.code_fix or {}).get("accepted_by"):
        fix = (fix + "\n" if fix else "") + f"A code change was proposed – see code finding CF-{f.id} in Genie Pulse."
    if not fix:
        if doc is not None:
            doc.included, doc.exclude_reason = False, "code finding fix holds only code"
        return
    text = f"Summary: {f.bot}: {f.message}\n{what}: {f.message}\nRoot cause: {cause}\nResolution: {fix}"
    if doc is None:
        doc = KbDocument(import_id=imp.id, jira_key=f.jira_key or f"CF-{f.id}", masked_text=text, text_hash="")
        s.add(doc)
    doc.jira_key = f.jira_key or f"CF-{f.id}"
    doc.summary, doc.masked_text, doc.symptom_text = f"{f.bot}: {f.message}"[:1000], text, f.message
    doc.text_hash = hashlib.sha256(text.encode()).hexdigest()
    doc.est_tokens = max(1, len(text) // 4)
    doc.root_cause, doc.resolution = (cause if cause != "–" else ""), fix
    doc.tier, doc.fix_source, doc.included, doc.exclude_reason = "A", "reviewer", True, ""
    doc.status, doc.signature = "Fixed" if f.status == "fixed" else "Open", f.signature
    s.flush()
    f.kb_doc_id = doc.id


def _fix_table(cf: dict, fid: int) -> str:
    """The accepted AI code fix, explained in words for the ticket – never the code or the diff."""
    from genie_ai.integrations import jira_format as jf
    from genie_ai.integrations.jira import _inline

    where = cf.get("file_name") or "file not named"
    if cf.get("from_line"):
        where += f", lines {cf['from_line']}–{cf['to_line']}"
    rows = [("Likely cause in the code", cf.get("likely_cause_in_code")),
            ("Suggested fix", cf.get("proposed_change")),
            ("Confidence", jf.confidence_label(cf.get("confidence", 0))),
            ("Risk", cf.get("risk")),
            ("Test before release", "; ".join(cf.get("tests") or [])),
            ("Code looked at", where),
            ("Reviewed by L2", f"accepted by {cf.get('accepted_by')} on {str(cf.get('accepted_at', ''))[:10]}")]
    body = "\n".join(f"||{k}|{_inline(v, 700) if k != 'Confidence' else v}|" for k, v in rows if v)
    return (f"*Code fix suggestion (AI, reviewed by L2 – not tested):*\n{body}\n"
            f"The full code change is kept on code finding *CF-{fid}* in Genie Pulse.")


def jira_fields(d: dict) -> dict:
    """The ticket for a code finding: L2's notes and the accepted code fix, explained in words. No code, no diff, no
    links, no user IDs – the CF ID tells the bot team where to look in Genie Pulse."""
    from genie_ai.config import get_settings
    from genie_ai.integrations import jira_format as jf

    st = get_settings()
    fid = d["id"]
    cf = d.get("code_fix") or {}
    accepted = bool(cf.get("accepted_by"))
    rca = jf.text_block(d["l2_cause"])
    if accepted and cf.get("likely_cause_in_code") and not rca:
        rca = jf.text_block(cf["likely_cause_in_code"]) + "\n_(from the AI code fix suggestion, accepted by L2)_"
    fix = jf.text_block(d["l2_fix"])
    if accepted:
        fix = (fix + "\n\n" if fix else "") + _fix_table(cf, fid)
    sections = {
        "problem": f"*Code warning (did not stop the run):* {jf_inline(d['message'])}\n\n"
                   f"{{noformat}}{d['sample']}{{noformat}}\n\nGenie Pulse code finding: *CF-{fid}*",
        "l1": "None – code warnings are not shown to users.",
        "users": f"{d['users']} user(s) · {d['runs']} run(s) · {d['occurrences']} occurrence(s) · tasks: "
                 f"{jf_inline(', '.join(d['tasks']) or '–')}",
        "logs": f"The logs of each run can be downloaded from code finding CF-{fid} in Genie Pulse.",
        "l2_rca": rca, "l2_fix": fix,
    }
    fields: dict = {"project": {"key": st.jira_project_key}, "issuetype": {"name": st.jira_issue_type},
                    "summary": jf.summary(d["bot"], d["tasks"][0] if len(d["tasks"]) == 1 else "",
                                          f"Code warning: {d['message']}"),
                    "description": jf.render(sections, f"CF-{fid}"), "labels": jf.labels()}
    for k, v in st.jira_extra_fields.items():
        fields.setdefault(k, v)
    if st.jira_components:
        fields["components"] = [{"name": c} for c in st.jira_components]
    if st.jira_epic_key:
        if st.jira_epic_link_field:
            fields[st.jira_epic_link_field] = st.jira_epic_key
        else:
            fields["parent"] = {"key": st.jira_epic_key}
    return fields


def jf_inline(text: str) -> str:
    from genie_ai.integrations.jira import _inline

    return _inline(text, 500)


def jira_preview(fid: int) -> dict:
    d = get(fid)
    f = jira_fields(d)
    cf = d.get("code_fix") or {}
    return {"summary": f["summary"], "description": f["description"], "labels": f["labels"],
            "code_fix_left_out": bool(cf) and not cf.get("accepted_by"), "jira_key": d["jira_key"]}


def accept_code_fix(fid: int, actor: str, accept: bool = True) -> dict:
    """L2 accepts (or withdraws) the AI code fix: only an accepted one is explained in the Jira ticket and the KB.
    If the ticket already exists, one comment explains it there (L2's sections are never rewritten)."""
    note = ""
    with session_scope() as s:
        f = s.get(CodeFinding, fid)
        if f is None:
            raise KeyError(fid)
        if not f.code_fix:
            raise ValueError("there is no code fix suggestion to accept")
        cf = dict(f.code_fix)
        if accept:
            cf["accepted_by"], cf["accepted_at"] = actor, utcnow().isoformat()
        else:
            cf.pop("accepted_by", None)
            cf.pop("accepted_at", None)
        f.code_fix = cf  # new dict → the JSON column is saved
        audit(s, actor, "code_finding.code_fix_accepted" if accept else "code_finding.code_fix_withdrawn",
              "code_finding", fid, sha256=str(cf.get("code_sha256", ""))[:16])
        _sync_kb(s, f)
        key = f.jira_key
    if accept and key:
        note = _comment_fix(fid, key, cf)
    out = get(fid, show_users=True)
    out["jira_note"] = note
    return out


def _comment_fix(fid: int, key: str, cf: dict) -> str:
    from genie_ai.config import get_settings
    from genie_ai.connectors.jira import JiraClient

    if not get_settings().jira_enabled:
        return f"Jira is switched off – add the explanation to {key} by hand."
    try:
        JiraClient().comment(key, "Genie Pulse – code fix suggestion accepted by L2:\n" + _fix_table(cf, fid))
        return f"Explanation added to {key} as a comment."
    except Exception as e:  # noqa: BLE001 – the acceptance itself is saved either way
        log.warning("comment on %s failed: %s", key, type(e).__name__)
        return f"Accepted, but the comment on {key} failed – add the explanation by hand."


def patch_text(fid: int, actor: str) -> tuple[str, str]:
    """The AI diff as a .patch file for the bot team (L2 / managers; audited)."""
    with session_scope() as s:
        f = s.get(CodeFinding, fid)
        if f is None:
            raise KeyError(fid)
        cf = f.code_fix or {}
        if not cf.get("diff"):
            raise ValueError("this code fix suggestion has no diff")
        audit(s, actor, "code_finding.patch_downloaded", "code_finding", fid, sha256=str(cf.get("code_sha256", ""))[:16])
        state = f"accepted by {cf['accepted_by']}" if cf.get("accepted_by") else "not yet accepted by L2"
        head = (f"# Genie Pulse CF-{fid} – AI code fix suggestion ({state}); not tested – review before use.\n"
                f"# Confidence: {cf.get('confidence', 0):.0%} · file: {cf.get('file_name') or 'not named'}\n")
        stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", (cf.get("file_name") or "code").rsplit(".", 1)[0])[:40]
        return f"CF-{fid}-{stem}.patch", head + cf["diff"].rstrip("\n") + "\n"


LEGACY_DRAFT = "Proposed change (AI, not verified):"


def repair_diff_in_notes() -> int:
    """Before Dec 2026 'Use as draft' copied the AI diff into L2 notes. Keep only the words (the diff is still on the
    finding's code fix) and refresh the KB answer. Runs at startup; does nothing once repaired."""
    n = 0
    with session_scope() as s:
        for f in s.scalars(select(CodeFinding).where(CodeFinding.l2_fix.contains(LEGACY_DRAFT))):
            f.l2_fix = f.l2_fix.split(LEGACY_DRAFT, 1)[0].strip()
            audit(s, "system", "code_finding.repaired", "code_finding", f.id, reason="AI diff removed from L2 notes")
            _sync_kb(s, f)
            n += 1
    return n


def raise_jira(fid: int, actor: str) -> dict:
    """One ticket per finding for the bot team, in the standard layout – counts only, no user IDs."""
    from genie_ai.config import get_settings
    from genie_ai.connectors.jira import JiraClient
    from genie_ai.integrations import jira
    from genie_ai.integrations.jira import IntegrationError

    st = get_settings()
    if not st.jira_enabled:
        raise IntegrationError("Jira integration is switched off – enter the key of a ticket raised by hand instead")
    d = get(fid)
    if d["jira_key"]:
        return d
    if d["kind"] == "data":
        raise ValueError("data warnings are input problems for the user, not the bot team – no Jira ticket")
    client = JiraClient()
    ref = f"CF-{fid}"
    key = jira.find_by_reference(client, ref)
    if not key:
        fields = jira_fields(d)
        key = client.create(fields)
        with session_scope() as s:
            jira.mark_layout(s, key, bot=d["bot"], signature=f"cf-{fid}", summary=fields["summary"])
    with session_scope() as s:
        f = s.get(CodeFinding, fid)
        f.jira_key = key
        if f.status == "new":
            f.status = "acknowledged"
        audit(s, actor, "code_finding.jira_raised", "code_finding", fid, jira_key=key)
        _sync_kb(s, f)
    return get(fid, show_users=True)
