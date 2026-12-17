"""Group past tickets that describe the same problem, so L2 decides once per problem.

* Similarity: the embedding model compares each ticket's masked *problem* text (Problem statement / Error description,
  else the summary). Vectors are cached in embedding_cache, so a regroup only pays for new tickets.
* Greedy grouping: tickets in order (approved / resolved first) join the most similar existing group when the
  similarity to its centre is at least the chosen threshold, else start a new one. Only groups of 2+ are kept.
* L2 split / merge / "not the same problem" lock tickets, so a regroup never undoes a human decision.
* Approving a group writes ONE card (root cause + several fixes / workarounds) into the "Grouped problems" import;
  the index then holds that card instead of the member tickets. Rejecting it ungroups the tickets.
"""

from __future__ import annotations

import hashlib
import logging
from collections import Counter

import numpy as np
from sqlalchemy import select

from genie_ai.config import get_settings
from genie_ai.db import EmbeddingCache, KbDocument, KbGroup, KbImport, audit, session_scope, utcnow
from genie_ai.masking.masker import LeakGate, get_masker

log = logging.getLogger(__name__)

THRESHOLDS = {"strict": 0.90, "normal": 0.85, "loose": 0.78}
GROUP_IMPORT = "Grouped problems"
SOLUTION_KINDS = ("fix", "workaround")
MAX_SOLUTIONS = 10


class GroupError(ValueError):
    pass


def problem_text(d: KbDocument) -> str:
    sec = d.sections or {}
    text = (sec.get("problem") or "").strip() or (d.symptom_text or d.summary or "")
    head = d.summary or ""
    return (f"{head}\n{text}" if head and head not in text else text)[:2000]


def _latest_docs(s) -> list[KbDocument]:
    """The newest version of each real ticket (not the learned / group cards), not rejected."""
    latest: dict[str, KbDocument] = {}
    q = (select(KbDocument).join(KbImport, KbImport.id == KbDocument.import_id)
         .where(KbImport.status == "processed", KbImport.source.in_(["csv", "jira"]) | KbImport.source.is_(None))
         .order_by(KbDocument.import_id))
    for d in s.scalars(q):
        latest[d.jira_key] = d
    return [d for d in latest.values() if d.review_status != "rejected"]


def _embed(texts: list[str]) -> tuple[np.ndarray, int]:
    from genie_ai.kb.embedder import get_embedder

    emb = get_embedder(get_settings())
    hashes = [hashlib.sha256(("group\n" + t).encode()).hexdigest() for t in texts]
    with session_scope() as s:
        cache = {c.text_hash: np.frombuffer(c.vector, dtype=np.float32) for c in s.scalars(
            select(EmbeddingCache).where(EmbeddingCache.model == emb.model, EmbeddingCache.text_hash.in_(hashes)))
            if c.dimensions == emb.dimensions}
    todo = [(h, t) for h, t in zip(hashes, texts, strict=True) if h not in cache]
    new = 0
    batch = max(1, get_settings().embedding_batch_size)
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        vecs = emb.embed([t for _, t in chunk])
        new += len(chunk)
        with session_scope() as s:
            for (h, _), v in zip(chunk, vecs, strict=True):
                cache[h] = np.asarray(v, dtype=np.float32)
                s.merge(EmbeddingCache(model=emb.model, text_hash=h, dimensions=emb.dimensions,
                                       vector=cache[h].astype(np.float32).tobytes()))
    m = np.vstack([cache[h] for h in hashes]).astype(np.float32) if hashes else np.zeros((0, emb.dimensions), np.float32)
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(norms == 0, 1, norms), new


def regroup(user: str, similarity: str = "normal") -> dict:
    """(Re)build the proposed groups. Approved groups keep their members; locked tickets stay where L2 put them."""
    if similarity not in THRESHOLDS:
        raise GroupError("similarity must be strict, normal or loose")
    threshold = THRESHOLDS[similarity]
    with session_scope() as s:
        docs = _latest_docs(s)
        approved = {g.id for g in s.scalars(select(KbGroup).where(KbGroup.status == "approved"))}
        fixed = [d for d in docs if d.group_locked or (d.problem_group in approved)]
        free = [d for d in docs if d not in fixed]
        rank = {"A": 0, "B": 1}
        free.sort(key=lambda d: (rank.get(d.tier or "C", 2), d.resolved or "~"), reverse=False)
        texts = [problem_text(d) for d in fixed + free]
        ids = [d.id for d in fixed + free]
        fixed_groups = {d.id: d.problem_group for d in fixed}
    if not ids:
        return {"tickets": 0, "groups": 0, "new_embeddings": 0}
    vecs, new = _embed(texts)
    by_id = dict(zip(ids, vecs, strict=True))
    # centres of approved / locked groups first – new tickets may join them
    centres: dict[str, list[np.ndarray]] = {}
    assign: dict[int, str] = {}
    for did, gid in fixed_groups.items():
        if gid:
            centres.setdefault(f"g{gid}", []).append(by_id[did])
            assign[did] = f"g{gid}"
    n_new = 0
    for did in ids:
        if did in fixed_groups:
            continue
        v = by_id[did]
        best, score = None, -1.0
        for key, members in centres.items():
            c = np.mean(members, axis=0)
            c = c / (np.linalg.norm(c) or 1)
            sc = float(v @ c)
            if sc > score:
                best, score = key, sc
        if best is not None and score >= threshold:
            centres[best].append(v)
            assign[did] = best
        else:
            n_new += 1
            key = f"n{n_new}"
            centres[key] = [v]
            assign[did] = key
    sizes = Counter(assign.values())
    with session_scope() as s:
        # proposed groups are rebuilt from scratch; approved ones are kept
        old = {g.id: g for g in s.scalars(select(KbGroup).where(KbGroup.status == "proposed"))}
        made: dict[str, int] = {}
        for key, n in sizes.items():
            if key.startswith("g") or n < 2:
                continue
            g = KbGroup(status="proposed")
            s.add(g)
            s.flush()
            made[key] = g.id
        docs = {d.id: d for d in s.scalars(select(KbDocument).where(KbDocument.id.in_(ids)))}
        for did, key in assign.items():
            d = docs[did]
            if did in fixed_groups:
                continue
            gid = int(key[1:]) if key.startswith("g") else made.get(key)
            if key.startswith("g") and d.problem_group != gid:
                g = s.get(KbGroup, gid)
                if g is not None and g.status == "approved":
                    g.new_members = (g.new_members or 0) + 1
            d.problem_group = gid
        for g in old.values():
            s.delete(g)
        s.flush()
        for gid in made.values():
            _refresh_title(s, gid)
        audit(s, user, "kb.groups.rebuilt", "kb_group", "", similarity=similarity, tickets=len(ids),
              groups=len(made), new_embeddings=new)
    return {"tickets": len(ids), "groups": len(made), "new_embeddings": new, "similarity": similarity}


def _members(s, gid: int) -> list[KbDocument]:
    latest = {d.id for d in _latest_docs(s)}
    return [d for d in s.scalars(select(KbDocument).where(KbDocument.problem_group == gid).order_by(KbDocument.created))
            if d.id in latest]


def _refresh_title(s, gid: int) -> None:
    g = s.get(KbGroup, gid)
    ms = _members(s, gid)
    if g is None or g.status == "approved" or not ms:
        return
    best = sorted(ms, key=lambda d: ({"A": 0, "B": 1}.get(d.tier or "C", 2), -len(d.summary or "")))[0]
    g.title = (best.summary or best.exception_type or f"Group {gid}")[:300]


def _member_row(d: KbDocument) -> dict:
    sec = d.sections or {}
    return {"id": d.id, "jira_key": d.jira_key, "status": d.status, "created": d.created, "resolved": d.resolved,
            "summary": d.summary, "tier": d.tier or "C", "fix_source": d.fix_source or "",
            "problem": (sec.get("problem") or d.symptom_text or "")[:1500], "root_cause": d.root_cause or "",
            "resolution": d.resolution or "", "workaround": sec.get("workaround", ""),
            "suggested_root_cause": (d.ai or {}).get("suggested_root_cause", ""), "locked": bool(d.group_locked)}


def _suggest(ms: list[KbDocument]) -> dict:
    """Pre-filled decision: the most common / best root cause and every distinct fix and workaround."""
    order = sorted(ms, key=lambda d: ({"A": 0, "B": 1}.get(d.tier or "C", 2), d.resolved or ""), reverse=False)
    cause = next((d.root_cause for d in order if d.root_cause), "") or \
        next(((d.ai or {}).get("suggested_root_cause", "") for d in order if (d.ai or {}).get("suggested_root_cause")), "")
    seen: set[str] = set()
    sols = []
    for d in order:
        work = (d.sections or {}).get("workaround", "")
        for kind, text in (("fix", d.resolution or ""), ("workaround", work)):
            key = " ".join(text.lower().split())[:300]
            if not text or key in seen or (kind == "fix" and text == work):
                continue
            seen.add(key)
            sols.append({"kind": kind, "text": text, "source": d.jira_key})
    return {"root_cause": cause, "solutions": sols[:MAX_SOLUTIONS]}


def listing(status: str = "") -> dict:
    with session_scope() as s:
        q = select(KbGroup)
        if status:
            q = q.where(KbGroup.status == status)
        out = []
        for g in s.scalars(q):
            ms = _members(s, g.id)
            if len(ms) < 2 and g.status != "approved":
                continue
            dates = sorted(x for x in (d.created for d in ms) if x)
            out.append({"id": g.id, "key": f"GRP-{g.id}", "title": g.title, "status": g.status, "size": len(ms),
                        "first": dates[0] if dates else "", "last": dates[-1] if dates else "",
                        "tiers": dict(Counter(d.tier or "C" for d in ms)), "new_members": g.new_members,
                        "root_cause": g.root_cause, "solutions": g.solutions or [], "user_text": g.user_text or None,
                        "approved_by": g.approved_by, "approved_at": g.approved_at,
                        "members": [_member_row(d) for d in ms], "suggested": _suggest(ms)})
        out.sort(key=lambda x: ({"proposed": 0, "approved": 1, "rejected": 2}.get(x["status"], 3), -x["size"]))
        counts = Counter(x["status"] for x in out)
        grouped = sum(x["size"] for x in out if x["status"] != "rejected")
        return {"groups": out, "counts": dict(counts), "tickets_in_groups": grouped, "thresholds": THRESHOLDS}


def _clean(text: str, limit: int) -> str:
    t = get_masker().mask((text or "").strip()[:limit]).text
    if LeakGate(get_masker()).scan(t):
        raise GroupError("The text still contains personal data after masking – remove it")
    return t


def approve(gid: int, user: str, *, title: str, root_cause: str, solutions: list[dict],
            user_message: str | None = None, user_steps: list[str] | None = None) -> dict:
    """One decision per problem: the card (root cause + fixes / workarounds) replaces the members in the index."""
    from genie_ai.kb.service import apply_fix

    sols = []
    for x in solutions[:MAX_SOLUTIONS]:
        kind = x.get("kind", "fix")
        text = _clean(x.get("text", ""), 1500)
        if kind not in SOLUTION_KINDS:
            raise GroupError("A solution is a fix or a workaround")
        if text:
            sols.append({"kind": kind, "text": text, "source": str(x.get("source", "reviewer"))[:50],
                         "added_by": user, "at": utcnow().isoformat()})
    if not sols:
        raise GroupError("Add at least one fix or workaround")
    rc = _clean(root_cause, 1500)
    from genie_ai.kb.service import KbError, clean_user_text

    try:
        ut = clean_user_text(user_message, user_steps)
    except KbError as e:
        raise GroupError(str(e)) from e
    settings = get_settings()
    with session_scope() as s:
        g = s.get(KbGroup, gid)
        if g is None:
            raise GroupError("Group not found")
        ms = _members(s, gid)
        if len(ms) < 1:
            raise GroupError("The group has no tickets")
        g.title = _clean(title or g.title, 300) or g.title
        g.root_cause, g.solutions, g.status = rc, sols, "approved"
        if ut is not None:
            g.user_text = ut or None
        g.approved_by, g.approved_at, g.new_members = user, utcnow(), 0
        imp = s.scalar(select(KbImport).where(KbImport.source == "group", KbImport.filename == GROUP_IMPORT))
        if imp is None:
            imp = KbImport(filename=GROUP_IMPORT, uploaded_by="genie-ai", status="processed", source="group",
                           stats={"note": "one approved card per group of similar tickets"})
            s.add(imp)
            s.flush()
        card = s.get(KbDocument, g.card_doc_id) if g.card_doc_id else None
        if card is None:
            card = KbDocument(import_id=imp.id, jira_key=f"GRP-{gid}", masked_text="", text_hash="")
            s.add(card)
        fix_text = "\n".join(f"{'Workaround' if x['kind'] == 'workaround' else 'Fix'}: {x['text']}" for x in sols)
        problem = problem_text(sorted(ms, key=lambda d: len(problem_text(d)), reverse=True)[0])
        card.status, card.summary = "Approved group", g.title
        card.exception_type = Counter(d.exception_type for d in ms if d.exception_type).most_common(1)[0][0] \
            if any(d.exception_type for d in ms) else ""
        card.signature = ""
        card.symptom_text = problem
        card.sections = {"problem": problem, "cause": rc, "resolution": fix_text,
                         "workaround": "\n".join(x["text"] for x in sols if x["kind"] == "workaround"), "found": []}
        card.evidence = [{"n": 0, "score": None, "labels": ["group"], "members": [d.jira_key for d in ms][:100]}]
        card.included, card.exclude_reason = True, ""
        card.user_text = g.user_text
        apply_fix(card, settings, root_cause=rc, resolution=fix_text, tier="A", fix_source="reviewer",
                  review_status="approved", reviewed_by=user, reviewed_at=utcnow())
        s.flush()
        g.card_doc_id = card.id
        audit(s, user, "kb.group.approved", "kb_group", gid, members=len(ms), solutions=len(sols))
        return {"id": gid, "key": f"GRP-{gid}", "card_doc_id": card.id, "members": len(ms)}


def reject(gid: int, user: str) -> None:
    """Not one problem: ungroup the tickets and keep them apart on the next regroup."""
    with session_scope() as s:
        g = s.get(KbGroup, gid)
        if g is None:
            raise GroupError("Group not found")
        for d in s.scalars(select(KbDocument).where(KbDocument.problem_group == gid)):
            d.problem_group, d.group_locked = None, True
        _drop_card(s, g)
        g.status = "rejected"
        audit(s, user, "kb.group.rejected", "kb_group", gid)


def _drop_card(s, g: KbGroup) -> None:
    if g.card_doc_id:
        card = s.get(KbDocument, g.card_doc_id)
        if card is not None:
            card.included, card.exclude_reason, card.review_status = False, "group no longer approved", "rejected"
        g.card_doc_id = None


def split(doc_id: int, user: str) -> None:
    with session_scope() as s:
        d = s.get(KbDocument, doc_id)
        if d is None or not d.problem_group:
            raise GroupError("Ticket is not in a group")
        gid = d.problem_group
        d.problem_group, d.group_locked = None, True
        s.flush()
        g = s.get(KbGroup, gid)
        if g is not None and len(_members(s, gid)) < 2 and g.status != "approved":
            s.delete(g)
        audit(s, user, "kb.group.split", "kb_document", doc_id, group=gid)


def merge(source: int, target: int, user: str) -> None:
    if source == target:
        raise GroupError("Choose another group")
    with session_scope() as s:
        a, b = s.get(KbGroup, source), s.get(KbGroup, target)
        if a is None or b is None:
            raise GroupError("Group not found")
        for d in s.scalars(select(KbDocument).where(KbDocument.problem_group == source)):
            d.problem_group, d.group_locked = target, True
        if b.status == "approved":
            b.new_members = (b.new_members or 0) + 1
        _drop_card(s, a)
        s.delete(a)
        audit(s, user, "kb.group.merged", "kb_group", target, merged=source)


def approved_member_ids(s) -> set[int]:
    """Tickets represented by an approved group card – left out of the index (the card stands for them)."""
    gids = [g.id for g in s.scalars(select(KbGroup).where(KbGroup.status == "approved", KbGroup.card_doc_id.is_not(None)))]
    if not gids:
        return set()
    return set(s.scalars(select(KbDocument.id).where(KbDocument.problem_group.in_(gids))))
