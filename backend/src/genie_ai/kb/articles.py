"""Knowledge articles: one article per problem and root cause, backed by its Jira tickets.

Pipeline (``regroup``)
  1. Tickets: the newest version of every Jira / CSV ticket (rejected ones left out). Bot and task are read from the
     summary ("IM - DMDS Bond Set-up - …") against the Bots & tasks catalog.
  2. Matching: a weighted score per candidate pair (only the 25 nearest problems of each ticket are scored)::

         S = 0.25·problem + 0.20·symptoms + 0.25·cause + 0.15·errors + 0.15·bot/task

     A part that is missing on either side (no cause written yet, no symptoms) is left out and the rest re-weighted –
     unknown is not a mismatch. Exact signals score 1.0: a Jira "Duplicate" link, the same problem text.
  3. Rules that are never broken: tickets of different bots, two *confirmed* causes that disagree, and L2's
     "not the same problem" are never put together; Jira duplicates and L2's "same problem" always are.
  4. Grouping: average linkage – two groups join only when their tickets are similar *on average* (≥ 0.85), so a
     chain A~B~C never drags A and C together. Below 0.95 the article is marked "check grouping". 0.70–0.85 = related.
  5. Article: the members' text consolidated – the written / reviewed cause beats a suspected one, every distinct fix
     and workaround kept with the ticket it came from, conflicts listed, every Jira key kept.
  6. Published articles keep their text and their tickets; a new ticket joining one (or a member reopened in Jira)
     marks it "revalidate". Tickets L2 moved stay where L2 put them.

Only published articles whose cause is not merely suspected answer users; the rest is L2-only context.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from collections import Counter, defaultdict
from datetime import UTC, datetime

import numpy as np
from sqlalchemy import delete, func, select

from genie_ai.config import get_settings
from genie_ai.db import (
    BotTask,
    ControlSetting,
    EmbeddingCache,
    KbArticle,
    KbDocument,
    KbFamily,
    KbImport,
    KbMember,
    KbPairLabel,
    KnowledgeVersion,
    audit,
    session_scope,
    utcnow,
)
from genie_ai.masking.masker import LeakGate, get_masker

log = logging.getLogger(__name__)

KEY = "kb_articles"
PAIRS_KEY = "kb_article_pairs"
MIGRATED_KEY = "kb_articles_migrated"
CARD_IMPORT = "Knowledge articles"
WEIGHTS = {"problem": 0.25, "symptoms": 0.20, "cause": 0.25, "errors": 0.15, "meta": 0.15}
DEFAULTS = {"group": 0.85, "strong": 0.95, "related": 0.70, "rca_conflict": 0.60, "weights": WEIGHTS,
            "auto_publish": True, "sync_every_hours": 0}
STATUSES = ("draft", "review", "published", "revalidate", "retired", "rejected")
FIXED = ("published", "revalidate", "retired", "rejected")  # their tickets stay; their text is L2's
ANSWERING = ("published", "revalidate")
SOLUTION_KINDS = ("fix", "workaround")
MAX_SOLUTIONS = 10
TOP_K = 25
_lock = threading.Lock()


class ArticleError(ValueError):
    pass


# ── settings ──────────────────────────────────────────────────────────────────────────
def settings() -> dict:
    v = {**DEFAULTS, "weights": dict(WEIGHTS)}
    with session_scope() as s:
        row = s.get(ControlSetting, KEY)
        if row and isinstance(row.value, dict):
            for k in DEFAULTS:
                if k in row.value:
                    v[k] = row.value[k]
    return v


def save_settings(values: dict, actor: str) -> dict:
    new = settings()
    for k in ("group", "strong", "related", "rca_conflict"):
        if values.get(k) is not None:
            x = float(values[k])
            if not 0.3 <= x <= 1.0:
                raise ArticleError(f"{k} must be between 0.30 and 1.00")
            new[k] = round(x, 3)
    if not new["related"] < new["group"] <= new["strong"]:
        raise ArticleError("Keep related < group ≤ strong")
    if values.get("weights") is not None:
        w = {k: float(values["weights"].get(k, new["weights"][k])) for k in WEIGHTS}
        if any(x < 0 for x in w.values()) or sum(w.values()) <= 0:
            raise ArticleError("Weights must be 0 or more and not all 0")
        total = sum(w.values())
        new["weights"] = {k: round(x / total, 3) for k, x in w.items()}
    if values.get("auto_publish") is not None:
        new["auto_publish"] = bool(values["auto_publish"])
    if values.get("sync_every_hours") is not None:
        h = int(values["sync_every_hours"])
        if h not in (0, 1, 2, 4, 6, 12, 24):
            raise ArticleError("Sync every 0 (off), 1, 2, 4, 6, 12 or 24 hours")
        new["sync_every_hours"] = h
    with session_scope() as s:
        row = s.get(ControlSetting, KEY) or ControlSetting(key=KEY)
        row.value, row.updated_by = new, actor
        s.merge(row)
        audit(s, actor, "kb.articles.settings", "control_setting", KEY, **{k: new[k] for k in ("group", "strong")})
    return new


# ── tickets ───────────────────────────────────────────────────────────────────────────
def _latest_tickets(s) -> list[KbDocument]:
    latest: dict[str, KbDocument] = {}
    q = (select(KbDocument).join(KbImport, KbImport.id == KbDocument.import_id)
         .where(KbImport.status == "processed", KbImport.source.in_(["csv", "jira"]) | KbImport.source.is_(None))
         .order_by(KbDocument.import_id, KbDocument.id))
    for d in s.scalars(q):
        latest[d.jira_key] = d
    return [d for d in latest.values() if d.review_status != "rejected"]


_SPLIT = re.compile(r"\s+[-–—|:]\s+")


def _catalog(s) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
    bots: dict[str, str] = {}
    tasks: dict[tuple[str, str], str] = {}
    for b, t in s.execute(select(BotTask.bot, BotTask.task)):
        bots[b.lower()] = b
        tasks[(b.lower(), t.lower())] = t
    return bots, tasks


def bot_task(summary: str, bots: dict[str, str], tasks: dict[tuple[str, str], str]) -> tuple[str, str, str]:
    """("IM", "DMDS Bond Set-up", "Duplicate ISIN") from "IM - DMDS Bond Set-up - Duplicate ISIN"; unknown → ""."""
    parts = [p.strip() for p in _SPLIT.split(summary or "") if p.strip()]
    if len(parts) < 2:
        return "", "", (summary or "").strip()
    first = parts[0]
    bot = bots.get(first.lower(), "")
    if not bot and not bots and re.fullmatch(r"[A-Z][A-Za-z0-9]{0,11}", first):
        bot = first  # no catalog yet: a short code in front is the bot
    if not bot:
        return "", "", (summary or "").strip()
    task = tasks.get((bot.lower(), parts[1].lower()), "") if len(parts) > 2 else ""
    if not task and len(parts) > 2 and not tasks:
        task = parts[1]
    rest = " - ".join(parts[2:] if task else parts[1:])
    return bot, task, rest


def problem_text(d: KbDocument) -> str:
    ex = d.extraction or {}
    sec = d.sections or {}
    text = (ex.get("problem") or "").strip() or (sec.get("problem") or "").strip() or (d.symptom_text or d.summary or "")
    head = d.summary or ""
    return (f"{head}\n{text}" if head and head not in text else text)[:2000]


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", (t or "").lower())).strip()


def _cause(d: KbDocument) -> tuple[str, str, int]:
    """(cause, status, rank) – lower rank is more trustworthy."""
    ex = d.extraction or {}
    if d.root_cause and d.fix_source == "reviewer":
        return d.root_cause, "confirmed", 0
    if ex.get("confirmed_rca"):
        return ex["confirmed_rca"], "confirmed", 1 if ex.get("source") == "rules" else 2
    sus = [x for x in ex.get("suspected_rca") or [] if x]
    if sus:
        return sus[0], "unconfirmed", 3
    if d.root_cause:
        return d.root_cause, "unconfirmed", 4
    return "", "unknown", 9


def _errors(d: KbDocument) -> set[str]:
    ex = d.extraction or {}
    out = {_norm(x) for x in ex.get("error_signatures") or [] if x}
    if d.exception_type:
        out.add(_norm(d.exception_type))
    return {x for x in out if x}


# ── embeddings ────────────────────────────────────────────────────────────────────────
def _embed(texts: list[str], prefix: str) -> tuple[np.ndarray, int]:
    """Unit vectors for the texts, cached by (model, hash) – a regroup only pays for new or changed text."""
    from genie_ai.kb.embedder import get_embedder

    emb = get_embedder(get_settings())
    if not texts:
        return np.zeros((0, emb.dimensions), np.float32), 0
    hashes = [hashlib.sha256((prefix + "\n" + t).encode()).hexdigest() for t in texts]
    with session_scope() as s:
        cache = {c.text_hash: np.frombuffer(c.vector, dtype=np.float32) for c in s.scalars(
            select(EmbeddingCache).where(EmbeddingCache.model == emb.model, EmbeddingCache.text_hash.in_(set(hashes))))
            if c.dimensions == emb.dimensions}
    todo = list({h: t for h, t in zip(hashes, texts, strict=True) if h not in cache}.items())
    batch = max(1, get_settings().embedding_batch_size)
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        vecs = emb.embed([t for _, t in chunk])
        with session_scope() as s:
            for (h, _), v in zip(chunk, vecs, strict=True):
                cache[h] = np.asarray(v, dtype=np.float32)
                s.merge(EmbeddingCache(model=emb.model, text_hash=h, dimensions=emb.dimensions,
                                       vector=cache[h].astype(np.float32).tobytes()))
    m = np.vstack([cache[h] for h in hashes]).astype(np.float32)
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(norms == 0, 1, norms), len(todo)


class _Field:
    """Vectors of one text field; tickets without that text have no vector (unknown)."""

    def __init__(self, texts: list[str], prefix: str):
        self.idx = {i: n for n, i in enumerate(i for i, t in enumerate(texts) if t)}
        self.m, self.new = _embed([t for t in texts if t], prefix)

    def sim(self, i: int, j: int) -> float | None:
        a, b = self.idx.get(i), self.idx.get(j)
        if a is None or b is None:
            return None
        return float(max(0.0, min(1.0, self.m[a] @ self.m[b])))


# ── grouping ──────────────────────────────────────────────────────────────────────────
class _Ticket:
    __slots__ = ("cause", "cause_rank", "cause_status", "doc", "errors", "i", "key", "links", "problem_hash",
                 "summary_norm", "bot", "task")

    def __init__(self, i: int, d: KbDocument, bot: str, task: str, rest: str):
        self.i, self.doc, self.key, self.bot, self.task = i, d, d.jira_key, bot, task
        self.cause, self.cause_status, self.cause_rank = _cause(d)
        self.errors = _errors(d)
        p = _norm((d.extraction or {}).get("problem") or (d.sections or {}).get("problem") or "")
        self.problem_hash = hashlib.sha1(p.encode()).hexdigest() if len(p) >= 30 else ""
        self.summary_norm = _norm(rest) if len(_norm(rest)) >= 12 else ""
        self.links = {(x.get("key") or "").upper(): (x.get("type") or "") for x in d.links or [] if x.get("key")}


def _pair(a: _Ticket, b: _Ticket, f: dict[str, _Field], cfg: dict) -> tuple[float, str, str] | None:
    """(score, how, kind) with kind exact | similar | conflict:<why>; None = never together (different bots)."""
    if a.bot and b.bot and a.bot.lower() != b.bot.lower():
        return None
    if "duplicate" in (a.links.get(b.key, "") + b.links.get(a.key, "")).lower():
        return 1.0, "Jira duplicate link", "exact"
    if a.problem_hash and a.problem_hash == b.problem_hash:
        return 1.0, "same problem text", "exact"
    w = cfg["weights"]
    parts: dict[str, float] = {}
    for name in ("problem", "symptoms", "cause"):
        x = f[name].sim(a.i, b.i)
        if x is not None:
            parts[name] = x
    if a.errors and b.errors:
        parts["errors"] = len(a.errors & b.errors) / len(a.errors | b.errors)
    meta = 1.0 if a.bot and a.task and a.task.lower() == (b.task or "").lower() and a.bot == b.bot else \
        0.8 if a.bot and a.bot == b.bot else 0.5
    parts["meta"] = meta
    total_w = sum(w[k] for k in parts)
    score = sum(w[k] * v for k, v in parts.items()) / total_w if total_w else 0.0
    if a.summary_norm and a.summary_norm == b.summary_norm:
        score = max(score, 0.85)
    label = {"problem": "problem", "symptoms": "symptoms", "cause": "cause", "errors": "errors"}
    how = ", ".join(f"{label[k]} {v:.2f}" for k, v in parts.items() if k != "meta")
    how += ", same bot & task" if meta == 1.0 else ", same bot" if meta == 0.8 else ""
    kind = "similar"
    if a.cause_status == b.cause_status == "confirmed" and parts.get("cause", 1.0) < cfg["rca_conflict"]:
        kind = "conflict:different confirmed causes"
    return round(score, 4), f"similar {score:.2f} ({how.strip(', ')})", kind


class _UF:
    def __init__(self, n: int):
        self.p = list(range(n))

    def find(self, x: int) -> int:
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: int, b: int) -> None:
        self.p[self.find(a)] = self.find(b)


def _cluster(tickets: list[_Ticket], pairs: dict[tuple[int, int], tuple[float, str, str]],
             cannot: set[tuple[int, int]], must: list[tuple[int, int]], fixed: dict[int, int],
             cfg: dict) -> list[dict]:
    """Constrained average linkage. fixed: ticket index → existing article id whose membership must not change."""
    n = len(tickets)
    uf = _UF(n)
    by_article: dict[int, list[int]] = defaultdict(list)
    for i, aid in fixed.items():
        by_article[aid].append(i)
    for ms in by_article.values():
        for x in ms[1:]:
            uf.union(x, ms[0])
    for a, b in must:
        ra, rb = uf.find(a), uf.find(b)
        fa = {fixed[i] for i in range(n) if uf.find(i) == ra and i in fixed}
        fb = {fixed[i] for i in range(n) if uf.find(i) == rb and i in fixed}
        if fa and fb and fa != fb:
            continue  # two L2-owned articles: only L2 merges them
        uf.union(a, b)
    groups: dict[int, set[int]] = defaultdict(set)
    for i in range(n):
        groups[uf.find(i)].add(i)
    clusters = {cid: {"members": ms, "fixed": next((fixed[i] for i in ms if i in fixed), None), "conf": 1.0,
                      "exact": True} for cid, ms in enumerate(groups.values())}
    where = {i: cid for cid, c in clusters.items() for i in c["members"]}
    # Score sums and "never together" flags between clusters.
    sums: dict[tuple[int, int], float] = defaultdict(float)
    blocked: set[tuple[int, int]] = set()
    for (i, j), (score, _, kind) in pairs.items():
        ci, cj = where[i], where[j]
        if ci == cj:
            continue
        k = (min(ci, cj), max(ci, cj))
        sums[k] += score
        if kind.startswith("conflict"):
            blocked.add(k)
    for i, j in cannot:
        ci, cj = where[i], where[j]
        if ci != cj:
            blocked.add((min(ci, cj), max(ci, cj)))
    while True:
        best, best_k = 0.0, None
        for k, total in sums.items():
            if k in blocked:
                continue
            a, b = clusters[k[0]], clusters[k[1]]
            if a["fixed"] is not None and b["fixed"] is not None:
                continue
            avg = total / (len(a["members"]) * len(b["members"]))
            if avg > best:
                best, best_k = avg, k
        if best_k is None or best < cfg["group"]:
            break
        keep, gone = best_k
        a, b = clusters[keep], clusters.pop(gone)
        a["members"] |= b["members"]
        a["fixed"] = a["fixed"] if a["fixed"] is not None else b["fixed"]
        a["conf"] = min(a["conf"], b["conf"], best)
        a["exact"] = False
        new_sums: dict[tuple[int, int], float] = defaultdict(float)
        new_blocked: set[tuple[int, int]] = set()
        for (x, y), total in sums.items():
            x2, y2 = (keep if x == gone else x), (keep if y == gone else y)
            if x2 != y2:
                new_sums[(min(x2, y2), max(x2, y2))] += total
        for x, y in blocked:
            x2, y2 = (keep if x == gone else x), (keep if y == gone else y)
            if x2 != y2:
                new_blocked.add((min(x2, y2), max(x2, y2)))
        sums, blocked = new_sums, new_blocked
    related: dict[int, list[tuple[int, float]]] = defaultdict(list)
    for (x, y), total in sums.items():
        if x in clusters and y in clusters:
            avg = total / (len(clusters[x]["members"]) * len(clusters[y]["members"]))
            if cfg["related"] <= avg < cfg["group"] or (avg >= cfg["group"] and (x, y) in blocked):
                related[x].append((y, avg))
                related[y].append((x, avg))
    out = []
    for cid, c in clusters.items():
        c["related"] = sorted(related.get(cid, []), key=lambda r: -r[1])[:5]
        c["cid"] = cid
        out.append(c)
    return out


# ── consolidation ─────────────────────────────────────────────────────────────────────
def _uniq(items: list[str], limit: int) -> list[str]:
    seen, out = set(), []
    for x in items:
        k = _norm(x)[:120]
        if x and k and k not in seen:
            seen.add(k)
            out.append(x.strip())
    return out[:limit]


def consolidate(docs: list[KbDocument], titles: dict[str, str]) -> dict:
    """The article text from its tickets (all text already masked)."""
    ranked = sorted(docs, key=lambda d: (_cause(d)[2], {"A": 0, "B": 1}.get(d.tier or "C", 2), d.jira_key))
    lead = ranked[0]
    causes = [(d.jira_key, *_cause(d)) for d in ranked]
    root, status = next(((c, st) for _, c, st, _ in causes if c), ("", "unknown"))
    confirmed = _uniq([c for _, c, st, _ in causes if c and st == "confirmed"], 5)
    others = []
    seen = {_norm(root)[:120]}
    for key, c, st, _ in causes:
        if c and _norm(c)[:120] not in seen:
            seen.add(_norm(c)[:120])
            others.append({"jira_key": key, "text": c[:600], "status": st})
    sols: list[dict] = []
    seen_fix: set[str] = set()
    for d in ranked:
        ex = d.extraction or {}
        for kind, texts in (("fix", [d.resolution or ""] + list(ex.get("resolution_steps") or [])[1:]),
                            ("workaround", list(ex.get("workaround") or []))):
            for t in texts:
                k = _norm(t)[:120]
                if t and k and k not in seen_fix:
                    seen_fix.add(k)
                    sols.append({"kind": kind, "text": t.strip()[:1500], "source": d.jira_key})
    conflicts = []
    if len(confirmed) > 1:
        conflicts.append({"kind": "cause", "text": "The tickets give different confirmed causes – check that they "
                          "are one problem", "items": confirmed})
    if len([s for s in sols if s["kind"] == "fix"]) > 1 and others:
        conflicts.append({"kind": "fix", "text": "Different fixes were used – keep the ones that apply",
                          "items": [s["source"] for s in sols if s["kind"] == "fix"][:6]})

    def gather(name: str, limit: int = 8) -> list[str]:
        return _uniq([x for d in ranked for x in (d.extraction or {}).get(name) or [] if isinstance(x, str)], limit)

    evidence = []
    for d in ranked:
        for e in (d.extraction or {}).get("evidence") or []:
            evidence.append({"jira_key": d.jira_key, "where": e.get("where", ""), "type": e.get("type", ""),
                             "statement": (e.get("statement") or "")[:300]})
    common_title = Counter(t for t in (titles.get(d.jira_key, "") for d in docs) if t).most_common(1)
    title = (common_title[0][0] if common_title else "") or (lead.summary or "")[:200] or problem_text(lead)[:120]
    confs = [float((d.extraction or {}).get("confidence") or 0.2) for d in docs]
    user_text = next((d.user_text for d in ranked if d.user_text), None)
    return {
        "title": title[:300], "problem": problem_text(lead)[:2000],
        "symptoms": gather("symptoms"), "error_signatures": _uniq(
            [x for d in ranked for x in ((d.extraction or {}).get("error_signatures") or [])] +
            [d.exception_type for d in ranked if d.exception_type], 8),
        "root_cause": root[:1500], "rca_status": status, "other_causes": others[:10],
        "investigation": gather("investigation"), "solutions": sols[:MAX_SOLUTIONS],
        "validation": gather("validation"), "prevention": gather("prevention"),
        "evidence": evidence[:40], "conflicts": conflicts, "user_text": user_text,
        "extraction_confidence": round(sum(confs) / len(confs), 2) if confs else 0.2,
        "auto_fix": any(d.tier == "A" and d.fix_source in ("field", "description") and d.resolution for d in docs),
    }


CONTENT_FIELDS = ("title", "problem", "symptoms", "error_signatures", "root_cause", "rca_status", "other_causes",
                  "investigation", "solutions", "validation", "prevention", "user_text")


def _snapshot(a: KbArticle) -> dict:
    return {k: getattr(a, k) for k in CONTENT_FIELDS} | {"status": a.status}


def _version(s, a: KbArticle, user: str, action: str) -> None:
    a.version = (a.version or 0) + 1 if action != "created" else 1
    s.add(KnowledgeVersion(kind="article", item_id=str(a.id), version=a.version, data=_snapshot(a),
                           action=action, changed_by=user))


# ── cards in the index ────────────────────────────────────────────────────────────────
def _card_import(s) -> KbImport:
    imp = s.scalar(select(KbImport).where(KbImport.source == "article", KbImport.filename == CARD_IMPORT))
    if imp is None:
        imp = KbImport(filename=CARD_IMPORT, uploaded_by="genie-ai", status="processed", source="article",
                       stats={"note": "one card per knowledge article – stands for its Jira tickets in the index"})
        s.add(imp)
        s.flush()
    return imp


def usable_solutions(a: KbArticle) -> list[dict]:
    """Solutions that may reach users: everything except an AI suggestion nobody has proven yet."""
    return [x for x in a.solutions or [] if x.get("source") != "AI" or x.get("proven")]


def _write_card(s, a: KbArticle, members: list[str]) -> None:
    from genie_ai.kb.service import apply_fix

    settings = get_settings()
    card = s.get(KbDocument, a.card_doc_id) if a.card_doc_id else None
    if card is None:
        card = KbDocument(import_id=_card_import(s).id, jira_key=f"KB-{a.id}", masked_text="", text_hash="")
        s.add(card)
    sols = usable_solutions(a)  # an AI fix stays L2-only until a user's rerun proved it
    fix_text = "\n".join(f"{'Workaround' if x['kind'] == 'workaround' else 'Fix'}: {x['text']}" for x in sols)
    symptom = "\n".join(filter(None, [a.title, a.problem, *(a.symptoms or [])[:4],
                                      *(f"Error: {e}" for e in (a.error_signatures or [])[:3])]))
    card.status, card.summary = f"Article {a.status}", a.title
    card.exception_type = next((e for e in a.error_signatures or [] if re.fullmatch(r"[\w.]+(Exception|Error)", e)), "")
    card.signature = ""
    card.symptom_text = symptom[:3000]
    card.sections = {"problem": a.problem, "cause": a.root_cause, "resolution": fix_text,
                     "workaround": "\n".join(x["text"] for x in sols if x["kind"] == "workaround"),
                     "found": []}
    card.evidence = [{"n": 0, "score": None, "labels": ["article"], "members": members[:200]}]
    card.user_text = a.user_text
    usable = a.status not in ("retired", "rejected") and bool(a.problem or a.title)
    answering = a.status in ANSWERING and a.rca_status != "unconfirmed" and bool(sols)
    apply_fix(card, settings, root_cause=a.root_cause or "", resolution=fix_text,
              tier="A" if answering else "B", fix_source="reviewer" if a.published_by and not a.auto_published else
              "description" if a.auto_published else "comment",
              review_status="approved" if a.status in ANSWERING else "pending",
              reviewed_by=a.published_by or None, reviewed_at=a.published_at)
    card.included, card.exclude_reason = usable, "" if usable else f"article {a.status}"
    s.flush()
    a.card_doc_id = card.id


def member_keys(s) -> set[str]:
    return set(s.scalars(select(KbMember.jira_key)))


def _members(s, aid: int) -> list[str]:
    return sorted(s.scalars(select(KbMember.jira_key).where(KbMember.article_id == aid)))


# ── regroup ───────────────────────────────────────────────────────────────────────────
def regroup(user: str = "genie-ai", index: bool = True) -> dict:
    """Match, group and consolidate all tickets into articles. Safe to run any time; L2's work is kept."""
    with _lock:
        out = _regroup(user)
        try:  # problem families for the Review board
            from genie_ai.kb import families

            out["families"] = families.rebuild(user)
        except Exception as e:  # noqa: BLE001 – the board still works; families come back at the next regroup
            log.warning("families not rebuilt: %s", e)
    if index and out.get("changed_cards"):
        schedule_index(user)
    return out


def _regroup(user: str) -> dict:
    cfg = settings()
    _migrate(user)
    with session_scope() as s:
        docs = _latest_tickets(s)
        bots, tasks = _catalog(s)
        members = {m.jira_key: m for m in s.scalars(select(KbMember))}
        arts = {a.id: a for a in s.scalars(select(KbArticle))}
        labels = list(s.execute(select(KbPairLabel.a_key, KbPairLabel.b_key, KbPairLabel.label)))
        for d in docs:
            s.expunge(d)
        for a in arts.values():
            s.expunge(a)
        for m in members.values():
            s.expunge(m)
    if not docs:
        return {"tickets": 0, "articles": 0, "changed_cards": 0}
    tickets: list[_Ticket] = []
    titles: dict[str, str] = {}
    for i, d in enumerate(docs):
        b, t, rest = bot_task(d.summary or "", bots, tasks)
        tickets.append(_Ticket(i, d, b, t, rest))
        titles[d.jira_key] = rest[:200]
    by_key = {t.key: t for t in tickets}
    fields = {
        "problem": _Field([problem_text(t.doc) for t in tickets], "kbp"),
        "symptoms": _Field(["\n".join((t.doc.extraction or {}).get("symptoms") or []) for t in tickets], "kbs"),
        "cause": _Field([t.cause for t in tickets], "kbr"),
    }
    new_vectors = sum(f.new for f in fields.values())
    # Candidates: the nearest problems of each ticket, plus every exact signal.
    cand: set[tuple[int, int]] = set()
    pm = fields["problem"]
    if pm.m.shape[0]:
        sims = pm.m @ pm.m.T
        rev = {n: i for i, n in pm.idx.items()}
        k = min(TOP_K, sims.shape[0] - 1)
        if k > 0:
            nearest = np.argpartition(-sims, kth=k, axis=1)[:, :k + 1]
            for a in range(sims.shape[0]):
                for b in nearest[a]:
                    if a != b and sims[a, b] >= cfg["related"] - 0.15:
                        x, y = rev[a], rev[int(b)]
                        cand.add((min(x, y), max(x, y)))
    for t in tickets:
        for k2 in t.links:
            if k2 in by_key:
                cand.add((min(t.i, by_key[k2].i), max(t.i, by_key[k2].i)))
    same_text: dict[str, list[int]] = defaultdict(list)
    for t in tickets:
        for h in (t.problem_hash, t.summary_norm and "s:" + t.summary_norm):
            if h:
                same_text[h].append(t.i)
    for ids in same_text.values():
        for x in ids:
            for y in ids:
                if x < y:
                    cand.add((x, y))
    pairs: dict[tuple[int, int], tuple[float, str, str]] = {}
    cannot: set[tuple[int, int]] = set()
    must: list[tuple[int, int]] = []
    for x, y in cand:
        r = _pair(tickets[x], tickets[y], fields, cfg)
        if r is None:
            cannot.add((x, y))
            continue
        pairs[(x, y)] = r
        if r[2] == "exact":
            must.append((x, y))
    for a_key, b_key, label in labels:
        if a_key in by_key and b_key in by_key:
            x, y = sorted((by_key[a_key].i, by_key[b_key].i))
            if label == "same":
                must.append((x, y))
                pairs[(x, y)] = (1.0, "L2: same problem", "exact")
            else:
                cannot.add((x, y))
                pairs.pop((x, y), None)
    # Tickets whose place L2 decided (or whose article L2 owns) do not move.
    fixed: dict[int, int] = {}
    for t in tickets:
        m = members.get(t.key)
        if m and m.article_id in arts and (m.locked or arts[m.article_id].status in FIXED or arts[m.article_id].edited):
            fixed[t.i] = m.article_id
    clusters = _cluster(tickets, pairs, cannot, must, fixed, cfg)
    # Keep article ids stable: a group keeps the article most of its tickets were in.
    claimed: dict[int, int] = {}
    order = sorted(clusters, key=lambda c: (c["fixed"] is None, -len(c["members"])))
    for c in order:
        if c["fixed"] is not None:
            c["aid"] = c["fixed"]
        else:
            votes = Counter(members[tickets[i].key].article_id for i in c["members"]
                            if tickets[i].key in members and members[tickets[i].key].article_id in arts)
            c["aid"] = next((aid for aid, _ in votes.most_common() if aid not in claimed
                             and arts[aid].status not in FIXED and not arts[aid].edited), None)
        if c["aid"] is not None:
            claimed[c["aid"]] = c["cid"]
    stats = Counter()
    pending_pairs = []
    with session_scope() as s:
        for c in order:
            keys = sorted(tickets[i].key for i in c["members"])
            mdocs = [tickets[i].doc for i in c["members"]]
            a = s.get(KbArticle, c["aid"]) if c["aid"] else None
            created = a is None
            if a is None:
                a = KbArticle(status="review", created_at=utcnow())
                s.add(a)
                s.flush()
                c["aid"] = a.id
                stats["new"] += 1
            a.bot = Counter(tickets[i].bot for i in c["members"] if tickets[i].bot).most_common(1)[0][0] \
                if any(tickets[i].bot for i in c["members"]) else ""
            before = set(_members(s, a.id))
            joined = [k for k in keys if k not in before]
            for i in c["members"]:
                t = tickets[i]
                best = max(((pairs.get((min(i, j), max(i, j))) or (0.0, "", ""))) for j in c["members"] if j != i) \
                    if len(c["members"]) > 1 else (1.0, "only ticket", "exact")
                m = s.get(KbMember, t.key)
                if m is None:
                    s.add(KbMember(jira_key=t.key, article_id=a.id, how=best[1][:200], score=best[0]))
                elif m.article_id != a.id or (not m.locked and m.how != best[1][:200]):
                    if not m.locked:
                        m.how, m.score = best[1][:200], best[0]
                    m.article_id = a.id
                dd = s.get(KbDocument, t.doc.id)
                if dd is not None and (dd.bot != (t.bot or None) or dd.task != (t.task or None)):
                    dd.bot, dd.task = t.bot or None, t.task or None
            s.flush()
            a.related = [{"id": next((o["aid"] for o in order if o["cid"] == cid), None), "score": round(sc, 3)}
                         for cid, sc in c["related"]]
            a.needs_check = len(keys) > 1 and not c["exact"] and c["conf"] < cfg["strong"]
            a.check_reason = (f"grouped by similarity {c['conf']:.2f} – below {cfg['strong']:.2f}, check that the "
                              "tickets are one problem") if a.needs_check else ""
            body = consolidate(mdocs, titles)
            a.confidence = round(0.5 * (c["conf"] if len(keys) > 1 else 1.0) + 0.5 * body["extraction_confidence"], 2)
            if a.status in FIXED or a.edited:
                # L2's text stays. New tickets / reopened ones ask L2 to look again.
                new_ev = [e for e in body["evidence"] if e["jira_key"] in joined]
                a.evidence = (list(a.evidence or []) + new_ev)[:60]
                reasons = []
                if joined and not created and a.status in ANSWERING:
                    reasons.append(f"new ticket(s) {', '.join(joined[:5])} joined")
                reopened = [d.jira_key for d in mdocs if (d.reopened or 0) > 0 and a.published_at
                            and _after(d.updated, a.published_at)]
                if reopened and a.status in ANSWERING:
                    reasons.append(f"{', '.join(reopened[:5])} reopened in Jira")
                if reasons and a.status == "published":
                    a.status, a.revalidate_reason = "revalidate", "; ".join(reasons)[:300]
                    stats["revalidate"] += 1
            else:
                for k in CONTENT_FIELDS:
                    if k == "user_text" and a.user_text:
                        continue
                    setattr(a, k, body[k])
                a.evidence = body["evidence"]
                a.conflicts = body["conflicts"]
                if not a.solutions:
                    a.status = "draft"
                elif a.status == "draft":
                    a.status = "review"
                if (cfg["auto_publish"] and body["auto_fix"] and a.status == "review" and not a.needs_check
                        and not a.conflicts and a.rca_status != "unconfirmed"):
                    a.status, a.auto_published = "published", True
                    a.published_by, a.published_at = "genie-ai (Jira Resolution description)", utcnow()
                    stats["auto_published"] += 1
                    _version(s, a, "genie-ai", "auto-published")
                elif created:
                    _version(s, a, "genie-ai", "created")
            _write_card(s, a, keys)
            stats["changed_cards"] += 1
            if a.needs_check:
                stats["needs_check"] += 1
        # Articles that lost all their tickets.
        used = {c["aid"] for c in order}
        for aid, _old in arts.items():
            if aid in used:
                continue
            a = s.get(KbArticle, aid)
            if a is None:
                continue
            if a.status in ANSWERING or a.edited:
                a.status, a.revalidate_reason = "retired", "its tickets moved to other articles"
                _write_card(s, a, [])
            else:
                if a.card_doc_id:
                    s.execute(delete(KbDocument).where(KbDocument.id == a.card_doc_id))
                s.delete(a)
            stats["removed"] += 1
        # Borderline pairs for L2's optional "same problem?" check.
        labelled = {(a2, b2) for a2, b2, _ in labels}
        aid_of = {tickets[i].key: c["aid"] for c in order for i in c["members"]}
        for (x, y), (score, how, kind) in pairs.items():
            if kind == "exact" or not cfg["related"] <= score <= cfg["strong"]:
                continue
            ka, kb = sorted((tickets[x].key, tickets[y].key))
            if (ka, kb) not in labelled:
                pending_pairs.append({"a": ka, "b": kb, "score": score, "how": how,
                                      "together": aid_of.get(ka) == aid_of.get(kb)})
        pending_pairs.sort(key=lambda p: abs(p["score"] - cfg["group"]))
        row = s.get(ControlSetting, PAIRS_KEY) or ControlSetting(key=PAIRS_KEY)
        row.value, row.updated_by = {"pairs": pending_pairs[:200], "at": utcnow().isoformat()}, user
        s.merge(row)
        total = s.scalar(select(func.count(KbArticle.id))) or 0
        audit(s, user, "kb.articles.regrouped", "kb_articles", "", tickets=len(tickets), articles=total,
              **{k: v for k, v in stats.items()})
    return {"tickets": len(tickets), "articles": int(total), "new_embeddings": new_vectors,
            "pairs_scored": len(pairs), **{k: stats[k] for k in ("new", "auto_published", "needs_check",
                                                               "revalidate", "removed", "changed_cards")}}


def _after(jira_ts: str | None, when: datetime) -> bool:
    if not jira_ts:
        return False
    try:
        t = datetime.fromisoformat(re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", jira_ts.replace("Z", "+00:00")))
    except ValueError:
        return False
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    w = when if when.tzinfo else when.replace(tzinfo=UTC)
    return t > w


def schedule_index(user: str) -> int | None:
    """Rebuild the index after articles changed – at most one waiting rebuild at a time."""
    from genie_ai.db import Job
    from genie_ai.kb import service

    with session_scope() as s:
        busy = s.scalar(select(func.count(Job.id)).where(Job.kind == "kb.build_index",
                                                         Job.status.in_(["queued", "pending"])))
    if busy:
        return None
    try:
        return service.build_index_job(None, user)
    except Exception as e:  # noqa: BLE001 – the next change or a manual rebuild catches up
        log.warning("index rebuild not started: %s", e)
        return None


# ── migration from the old groups / single-ticket review ──────────────────────────────
def _migrate(user: str) -> None:
    """Once: approved groups and approved single tickets become published articles (L2's decisions kept)."""
    from genie_ai.db import KbGroup

    with session_scope() as s:
        if s.get(ControlSetting, MIGRATED_KEY) is not None:
            return
        moved = 0
        for g in s.scalars(select(KbGroup).where(KbGroup.status == "approved")):
            keys = sorted({d.jira_key for d in s.scalars(select(KbDocument).where(KbDocument.problem_group == g.id))})
            keys = [k for k in keys if s.get(KbMember, k) is None]
            if not keys:
                continue
            a = KbArticle(title=g.title, status="published", root_cause=g.root_cause, solutions=list(g.solutions or []),
                          rca_status="confirmed" if g.root_cause else "unknown", user_text=g.user_text, edited=True,
                          published_by=g.approved_by or user, published_at=g.approved_at or utcnow())
            s.add(a)
            s.flush()
            for k in keys:
                s.add(KbMember(jira_key=k, article_id=a.id, locked=True, how="approved group (before articles)",
                               score=1.0, added_by=g.approved_by or user))
            if g.card_doc_id:
                card = s.get(KbDocument, g.card_doc_id)
                if card is not None:
                    card.included, card.exclude_reason = False, "moved to a knowledge article"
            _version(s, a, user, "created")
            moved += 1
        latest: dict[str, KbDocument] = {}
        for d in s.scalars(select(KbDocument).join(KbImport, KbImport.id == KbDocument.import_id)
                           .where(KbImport.source.in_(["csv", "jira"]) | KbImport.source.is_(None))
                           .order_by(KbDocument.import_id, KbDocument.id)):
            latest[d.jira_key] = d
        for d in latest.values():
            if d.review_status != "approved" or s.get(KbMember, d.jira_key) is not None:
                continue
            cause, st, _ = _cause(d)
            a = KbArticle(title=(d.summary or "")[:300], problem=problem_text(d), root_cause=cause or "",
                          rca_status=st, status="published", user_text=d.user_text, edited=True,
                          solutions=[{"kind": "fix", "text": d.resolution, "source": d.jira_key}] if d.resolution else [],
                          published_by=d.reviewed_by or user, published_at=d.reviewed_at or utcnow())
            if not a.solutions:
                a.status = "review"
            s.add(a)
            s.flush()
            s.add(KbMember(jira_key=d.jira_key, article_id=a.id, locked=True, how="approved fix (before articles)",
                           score=1.0, added_by=d.reviewed_by or user))
            _version(s, a, user, "created")
            moved += 1
        s.add(ControlSetting(key=MIGRATED_KEY, value={"v": True, "articles": moved}, updated_by=user))
        if moved:
            audit(s, user, "kb.articles.migrated", "kb_articles", "", articles=moved)


# ── reading ───────────────────────────────────────────────────────────────────────────
def _row(a: KbArticle, n_members: int) -> dict:
    return {"id": a.id, "key": f"KB-{a.id}", "title": a.title, "bot": a.bot, "status": a.status,
            "rca_status": a.rca_status, "tickets": n_members, "solutions": len(a.solutions or []),
            "fixes": sum(1 for x in a.solutions or [] if x.get("kind") == "fix"),
            "workarounds": sum(1 for x in a.solutions or [] if x.get("kind") == "workaround"),
            "confidence": a.confidence, "needs_check": a.needs_check, "check_reason": a.check_reason,
            "revalidate_reason": a.revalidate_reason, "auto_published": a.auto_published, "edited": a.edited,
            "conflicts": len(a.conflicts or []), "version": a.version,
            "answers_users": a.status in ANSWERING and a.rca_status != "unconfirmed" and bool(usable_solutions(a)),
            "published_by": a.published_by, "published_at": a.published_at.isoformat() if a.published_at else None,
            "updated_at": a.updated_at.isoformat() if a.updated_at else None}


def listing(status: str = "", q: str = "", bot: str = "", view: str = "", offset: int = 0, limit: int = 50) -> dict:
    """view: to_review (review + revalidate + check grouping) | gaps (draft) | auto (auto-published) | ''."""
    with session_scope() as s:
        counts = dict(s.execute(select(KbMember.article_id, func.count()).group_by(KbMember.article_id)).all())
        query = select(KbArticle)
        if status:
            query = query.where(KbArticle.status.in_(status.split(",")))
        if bot:
            query = query.where(KbArticle.bot == bot)
        if view == "to_review":
            query = query.where(KbArticle.status.in_(["review", "revalidate"]) |
                                (KbArticle.needs_check.is_(True) & KbArticle.status.not_in(["retired", "rejected"])))
        elif view == "gaps":
            query = query.where(KbArticle.status == "draft")
        elif view == "auto":
            query = query.where(KbArticle.auto_published.is_(True), KbArticle.status.in_(ANSWERING))
        rows = list(s.scalars(query))
        if q:
            ql = q.strip().lower()
            keys_hit = set()
            if re.fullmatch(r"kb-?\d+", ql):
                rows = [a for a in rows if a.id == int(re.sub(r"\D", "", ql))]
            else:
                keys_hit = set(s.scalars(select(KbMember.article_id).where(func.lower(KbMember.jira_key) == ql)))
                rows = [a for a in rows if a.id in keys_hit or ql in (a.title or "").lower()
                        or ql in (a.problem or "").lower() or ql in (a.root_cause or "").lower()
                        or any(ql in e.lower() for e in a.error_signatures or [])]
        prio = {"revalidate": 0, "review": 1, "draft": 2, "published": 3, "retired": 4, "rejected": 5}
        rows.sort(key=lambda a: (prio.get(a.status, 9), not a.needs_check, -counts.get(a.id, 0), a.id))
        bots = sorted({b for b in s.scalars(select(KbArticle.bot).distinct()) if b})
        return {"total": len(rows), "bots": bots,
                "items": [_row(a, counts.get(a.id, 0)) for a in rows[offset:offset + limit]]}


def detail(aid: int) -> dict:
    with session_scope() as s:
        a = s.get(KbArticle, aid)
        if a is None:
            raise ArticleError("Article not found")
        ms = {m.jira_key: m for m in s.scalars(select(KbMember).where(KbMember.article_id == aid))}
        docs = {d.jira_key: d for d in _latest_tickets(s) if d.jira_key in ms}
        base = (get_settings().jira_base_url or "").rstrip("/")
        tickets = []
        for k in sorted(ms):
            m, d = ms[k], docs.get(k)
            ex = (d.extraction or {}) if d else {}
            cause, cst, _ = _cause(d) if d else ("", "unknown", 9)
            tickets.append({
                "jira_key": k, "url": f"{base}/browse/{k}" if base else "", "how": m.how, "score": m.score,
                "locked": m.locked, "doc_id": d.id if d else None, "summary": d.summary if d else "(not in the KB)",
                "status": d.status if d else "", "resolved": d.resolved if d else "", "task": d.task if d else "",
                "tier": d.tier if d else None, "fix_source": d.fix_source if d else None,
                "problem": problem_text(d)[:1500] if d else "", "symptoms": ex.get("symptoms") or [],
                "root_cause": cause, "rca_status": cst, "resolution": d.resolution if d else "",
                "workaround": ex.get("workaround") or [], "extracted_by": ex.get("source") or "",
                "ai_extracted": ex.get("source") == "ai", "reopened": d.reopened if d else 0,
                "evidence": ex.get("evidence") or [], "links": d.links or [] if d else []})
        rel_ids = [r["id"] for r in a.related or [] if r.get("id")]
        rel = {x.id: x for x in s.scalars(select(KbArticle).where(KbArticle.id.in_(rel_ids)))} if rel_ids else {}
        versions = [{"version": v.version, "action": v.action, "by": v.changed_by,
                     "at": v.at.isoformat() if v.at else None}
                    for v in s.scalars(select(KnowledgeVersion).where(KnowledgeVersion.kind == "article",
                                                                      KnowledgeVersion.item_id == str(aid))
                                       .order_by(KnowledgeVersion.version.desc()))]
        out = _row(a, len(ms))
        out.update({
            "problem": a.problem, "symptoms": a.symptoms or [], "error_signatures": a.error_signatures or [],
            "root_cause": a.root_cause, "other_causes": a.other_causes or [], "investigation": a.investigation or [],
            "solutions": a.solutions or [], "validation": a.validation or [], "prevention": a.prevention or [],
            "user_text": a.user_text, "evidence": a.evidence or [], "conflicts": a.conflicts or [],
            "ai_fix": a.ai_fix, "users_see_solutions": bool(usable_solutions(a)),
            "related": [{"id": r["id"], "key": f"KB-{r['id']}", "score": r["score"], "title": rel[r["id"]].title,
                         "status": rel[r["id"]].status} for r in a.related or [] if r.get("id") in rel],
            "tickets_detail": tickets, "versions": versions,
            "why": _why(a, tickets)})
        from genie_ai.kb import families

        f = s.get(KbFamily, a.family_id) if a.family_id else None
        out.update(quality=families.quality(a, len(ms)), lane=families.lane(a, len(ms)),
                   family={"id": f.id, "name": f.name} if f else None)
        return out


def _why(a: KbArticle, tickets: list[dict]) -> list[str]:
    out = []
    if len(tickets) == 1:
        out.append("One ticket – no other ticket describes the same problem yet.")
    else:
        hows = Counter(t["how"].split(" (")[0] if t["how"].startswith("similar") else t["how"] for t in tickets)
        out += [f"{n} ticket(s): {h}" for h, n in hows.most_common(4)]
    if a.rca_status == "confirmed":
        out.append("Root cause written down in Jira (field, description section or by L2).")
    elif a.rca_status == "unconfirmed":
        out.append("Root cause only suspected (from a comment) – L2 only, never shown to users.")
    else:
        out.append("No root cause found yet.")
    return out


# ── L2 actions ────────────────────────────────────────────────────────────────────────
def _clean(text: str, limit: int) -> str:
    t = get_masker().mask((text or "").strip()[:limit]).text
    if LeakGate(get_masker()).scan(t):
        raise ArticleError("The text still contains personal data after masking – remove it")
    return t


def _clean_list(items, limit: int = 10, size: int = 600) -> list[str]:
    return [x for x in (_clean(str(i), size) for i in (items or [])[:limit]) if x]


def save(aid: int, user: str, values: dict, publish: bool = False) -> dict:
    """L2 edits the article (optionally publishing it). Edited text is never overwritten by a regroup."""
    from genie_ai.kb.service import KbError, clean_user_text

    with session_scope() as s:
        a = s.get(KbArticle, aid)
        if a is None:
            raise ArticleError("Article not found")
        if "title" in values and values["title"] is not None:
            a.title = _clean(values["title"], 300) or a.title
        for k in ("problem", "root_cause"):
            if values.get(k) is not None:
                setattr(a, k, _clean(values[k], 2000))
        if values.get("rca_status") is not None:
            if values["rca_status"] not in ("confirmed", "unconfirmed", "unknown"):
                raise ArticleError("Root cause status is confirmed, unconfirmed or unknown")
            a.rca_status = values["rca_status"]
        for k in ("symptoms", "error_signatures", "investigation", "validation", "prevention"):
            if values.get(k) is not None:
                setattr(a, k, _clean_list(values[k]))
        if values.get("solutions") is not None:
            sols = []
            for x in values["solutions"][:MAX_SOLUTIONS]:
                kind = x.get("kind", "fix")
                if kind not in SOLUTION_KINDS:
                    raise ArticleError("A solution is a fix or a workaround")
                t = _clean(x.get("text", ""), 1500)
                if t:
                    sol = {"kind": kind, "text": t, "source": str(x.get("source") or "L2")[:50]}
                    old = next((o for o in a.solutions or [] if o.get("text") == t and o.get("source") == "AI"), None)
                    if sol["source"] == "AI" and old and old.get("proven"):  # editing the text resets the proof
                        sol.update({k: old[k] for k in ("proven", "proven_by", "proven_incident", "proven_at") if k in old})
                    sols.append(sol)
            a.solutions = sols
        if "user_message" in values or "user_steps" in values:
            try:
                ut = clean_user_text(values.get("user_message"), values.get("user_steps"))
            except KbError as e:
                raise ArticleError(str(e)) from e
            if ut is not None:
                a.user_text = ut or None
        a.edited = True
        if publish:
            if not a.solutions:
                raise ArticleError("Add at least one fix or workaround before publishing")
            # an article with only unproven AI fixes can be published: it is then L2-only until a fix is proven
            if not (a.problem or a.title):
                raise ArticleError("Describe the problem before publishing")
            a.status, a.auto_published = "published", False
            a.published_by, a.published_at = user, utcnow()
            a.needs_check, a.check_reason, a.revalidate_reason = False, "", ""
        elif a.status == "draft" and a.solutions:
            a.status = "review"
        a.reviewed_at = utcnow()
        _version(s, a, user, "published" if publish else "saved")
        _write_card(s, a, _members(s, aid))
        audit(s, user, "kb.article.published" if publish else "kb.article.saved", "kb_article", aid,
              version=a.version, status=a.status)
        out = {"id": aid, "status": a.status, "version": a.version}
    schedule_index(user)
    return out


def set_status(aid: int, user: str, status: str, reason: str = "") -> dict:
    """reject (not useful knowledge) | retire (out of date) | review (take back for review) | confirm (revalidated)."""
    with session_scope() as s:
        a = s.get(KbArticle, aid)
        if a is None:
            raise ArticleError("Article not found")
        if status == "confirm":
            if a.status != "revalidate":
                raise ArticleError("Only an article to revalidate can be confirmed")
            a.status, a.revalidate_reason, a.published_by, a.published_at = "published", "", user, utcnow()
            a.needs_check, a.check_reason = False, ""
        elif status in ("rejected", "retired", "review"):
            a.status = status
            if reason:
                a.revalidate_reason = _clean(reason, 300)
            if status == "review":
                a.edited = True
        else:
            raise ArticleError("Unknown status")
        _version(s, a, user, status)
        _write_card(s, a, _members(s, aid))
        audit(s, user, f"kb.article.{status}", "kb_article", aid, reason=(reason or "")[:200])
        out = {"id": aid, "status": a.status}
    schedule_index(user)
    return out


def grouping_ok(aid: int, user: str) -> dict:
    """L2 checked the grouping: the tickets stay together (as 'same problem' rules for future regroups)."""
    with session_scope() as s:
        a = s.get(KbArticle, aid)
        if a is None:
            raise ArticleError("Article not found")
        keys = _members(s, aid)
        for k in keys:
            m = s.get(KbMember, k)
            m.locked = True
        _label_all(s, keys[:1], keys[1:], "same", "l2", user)
        a.needs_check, a.check_reason = False, ""
        audit(s, user, "kb.article.grouping_ok", "kb_article", aid, tickets=len(keys))
    return {"id": aid, "tickets": len(keys)}


def restore(aid: int, version: int, user: str) -> dict:
    with session_scope() as s:
        a = s.get(KbArticle, aid)
        v = s.scalar(select(KnowledgeVersion).where(KnowledgeVersion.kind == "article",
                                                    KnowledgeVersion.item_id == str(aid),
                                                    KnowledgeVersion.version == version))
        if a is None or v is None:
            raise ArticleError("Version not found")
        for k in CONTENT_FIELDS:
            if k in v.data:
                setattr(a, k, v.data[k])
        a.edited = True
        if v.data.get("status") in STATUSES:
            a.status = v.data["status"]
        _version(s, a, user, "restored")
        _write_card(s, a, _members(s, aid))
        audit(s, user, "kb.article.restored", "kb_article", aid, from_version=version)
        out = {"id": aid, "version": a.version, "status": a.status}
    schedule_index(user)
    return out


def _label_all(s, left: list[str], right: list[str], label: str, source: str, user: str, cap: int = 50) -> None:
    n = 0
    for x in left:
        for y in right:
            if x == y or n >= cap:
                continue
            a_key, b_key = sorted((x, y))
            row = s.scalar(select(KbPairLabel).where(KbPairLabel.a_key == a_key, KbPairLabel.b_key == b_key))
            if row is None:
                s.add(KbPairLabel(a_key=a_key, b_key=b_key, label=label, source=source, by=user))
            else:
                row.label, row.source, row.by, row.at = label, source, user, utcnow()
            n += 1


def _touch(s, aid: int, user: str, note: str) -> None:
    """After tickets moved: refresh a non-L2 article's text, or ask L2 to revalidate a published one."""
    a = s.get(KbArticle, aid)
    if a is None:
        return
    keys = _members(s, aid)
    if not keys:
        if a.status in ANSWERING or a.edited:
            a.status, a.revalidate_reason = "retired", "its tickets moved to other articles"
            _write_card(s, a, [])
        else:
            if a.card_doc_id:
                s.execute(delete(KbDocument).where(KbDocument.id == a.card_doc_id))
            s.delete(a)
        return
    if a.status in FIXED or a.edited:
        if a.status == "published":
            a.status, a.revalidate_reason = "revalidate", note[:300]
    else:
        docs = [d for d in _latest_tickets(s) if d.jira_key in keys]
        bots, tasks = _catalog(s)
        body = consolidate(docs, {d.jira_key: bot_task(d.summary or "", bots, tasks)[2][:200] for d in docs})
        for k in CONTENT_FIELDS:
            if k == "user_text" and a.user_text:
                continue
            setattr(a, k, body[k])
        a.evidence, a.conflicts = body["evidence"], body["conflicts"]
        a.status = "review" if a.solutions else "draft"
    a.needs_check = False if len(keys) == 1 else a.needs_check
    _write_card(s, a, keys)


def move(jira_key: str, target: int | None, user: str) -> dict:
    """Move a ticket to another article (or out to an article of its own). It stays where L2 put it."""
    with session_scope() as s:
        m = s.get(KbMember, jira_key)
        if m is None:
            raise ArticleError("Ticket is not in an article")
        src = m.article_id
        if target == src:
            raise ArticleError("The ticket is already in that article")
        old = [k for k in _members(s, src) if k != jira_key]
        if target is None:
            a = KbArticle(status="review", created_at=utcnow())
            s.add(a)
            s.flush()
            target = a.id
            _version(s, a, user, "created")
        elif s.get(KbArticle, target) is None:
            raise ArticleError("Target article not found")
        new_mates = _members(s, target)
        m.article_id, m.locked, m.how, m.score, m.added_by, m.added_at = target, True, "moved by L2", 1.0, user, utcnow()
        _label_all(s, [jira_key], old, "different", "split", user)
        _label_all(s, [jira_key], new_mates, "same", "merge", user)
        s.flush()
        _touch(s, src, user, f"{jira_key} moved out by L2")
        _touch(s, target, user, f"{jira_key} moved in by L2")
        audit(s, user, "kb.article.ticket_moved", "kb_member", jira_key, source=src, target=target)
        out = {"jira_key": jira_key, "from": src, "to": target}
    schedule_index(user)
    return out


def merge(source: int, target: int, user: str) -> dict:
    if source == target:
        raise ArticleError("Choose another article")
    with session_scope() as s:
        a, b = s.get(KbArticle, source), s.get(KbArticle, target)
        if a is None or b is None:
            raise ArticleError("Article not found")
        moving, staying = _members(s, source), _members(s, target)
        for k in moving:
            m = s.get(KbMember, k)
            m.article_id, m.locked, m.how, m.added_by = target, True, f"merged from KB-{source} by L2", user
        _label_all(s, moving[:1], staying[:1], "same", "merge", user)
        if a.solutions and b.edited:
            seen = {_norm(x["text"])[:120] for x in b.solutions or []}
            b.solutions = (list(b.solutions or []) + [x for x in a.solutions if _norm(x["text"])[:120] not in seen]
                           )[:MAX_SOLUTIONS]
        s.flush()
        _touch(s, target, user, f"KB-{source} merged in by L2")
        a.status, a.revalidate_reason = "retired", f"merged into KB-{target}"
        a.edited = True
        _write_card(s, a, [])
        audit(s, user, "kb.article.merged", "kb_article", target, merged=source, tickets=len(moving))
        out = {"id": target, "merged": source, "tickets": len(moving) + len(staying)}
    schedule_index(user)
    return out


def split(aid: int, keys: list[str], user: str) -> dict:
    """'Not the same problem': the chosen tickets leave together for a new article and never rejoin the others."""
    with session_scope() as s:
        if s.get(KbArticle, aid) is None:
            raise ArticleError("Article not found")
        current = _members(s, aid)
        keys = [k for k in keys if k in current]
        if not keys or len(keys) == len(current):
            raise ArticleError("Choose some, not all, of the article's tickets")
        a = KbArticle(status="review", created_at=utcnow(), family_id=s.get(KbArticle, aid).family_id)
        s.add(a)
        s.flush()
        _version(s, a, user, "created")
        for k in keys:
            m = s.get(KbMember, k)
            m.article_id, m.locked, m.how, m.added_by = a.id, True, f"split from KB-{aid} by L2", user
        rest = [k for k in current if k not in keys]
        _label_all(s, keys, rest, "different", "split", user)
        if len(keys) > 1:
            _label_all(s, keys[:1], keys[1:], "same", "split", user)
        s.flush()
        _touch(s, aid, user, f"{', '.join(keys[:5])} split out by L2")
        _touch(s, a.id, user, "split")
        audit(s, user, "kb.article.split", "kb_article", aid, new=a.id, tickets=len(keys))
        out = {"id": aid, "new": a.id}
    schedule_index(user)
    return out


# ── "same problem?" pairs (optional) ──────────────────────────────────────────────────
def next_pairs(limit: int = 5) -> dict:
    with session_scope() as s:
        row = s.get(ControlSetting, PAIRS_KEY)
        pairs = list((row.value or {}).get("pairs") or []) if row else []
        labelled = {(a, b) for a, b in s.execute(select(KbPairLabel.a_key, KbPairLabel.b_key))}
        pairs = [p for p in pairs if (p["a"], p["b"]) not in labelled]
        keys = {k for p in pairs[:limit] for k in (p["a"], p["b"])}
        docs = {d.jira_key: d for d in _latest_tickets(s) if d.jira_key in keys}
        items = []
        for p in pairs[:limit]:
            da, db_ = docs.get(p["a"]), docs.get(p["b"])
            if da is None or db_ is None:
                continue
            items.append({**p, "a_summary": da.summary, "b_summary": db_.summary,
                          "a_problem": problem_text(da)[:600], "b_problem": problem_text(db_)[:600],
                          "a_cause": _cause(da)[0][:400], "b_cause": _cause(db_)[0][:400]})
        return {"items": items, "waiting": len(pairs)}


def label_pair(a_key: str, b_key: str, label: str, user: str) -> dict:
    if label not in ("same", "different"):
        raise ArticleError("Answer same or different")
    with session_scope() as s:
        _label_all(s, [a_key], [b_key], label, "l2", user)
        audit(s, user, "kb.pair.labelled", "kb_pair", f"{a_key}|{b_key}", label=label)
    return {"a": a_key, "b": b_key, "label": label}


def metrics() -> dict:
    """How well grouping matches L2's answers. Without answers it still works – the numbers just say 'no data'."""
    with session_scope() as s:
        art = dict(s.execute(select(KbMember.jira_key, KbMember.article_id)).all())
        rows = list(s.execute(select(KbPairLabel.a_key, KbPairLabel.b_key, KbPairLabel.label, KbPairLabel.source)))
    tp = fp = fn = tn = 0
    for a, b, label, _ in rows:
        together = a in art and art.get(a) == art.get(b)
        if label == "same":
            tp, fn = tp + together, fn + (not together)
        else:
            fp, tn = fp + together, tn + (not together)
    l2 = sum(1 for r in rows if r[3] == "l2")
    return {"labelled": len(rows), "by_l2": l2, "same": tp + fn, "different": fp + tn,
            "precision": round(tp / (tp + fp), 3) if tp + fp else None,
            "recall": round(tp / (tp + fn), 3) if tp + fn else None,
            "note": "" if rows else "No answers yet – grouping uses the default thresholds."}


# ── overview ──────────────────────────────────────────────────────────────────────────
def overview() -> dict:
    with session_scope() as s:
        tickets = _latest_tickets(s)
        by_status = dict(s.execute(select(KbArticle.status, func.count()).group_by(KbArticle.status)).all())
        pub = list(s.scalars(select(KbArticle).where(KbArticle.status.in_(ANSWERING))))
        multi = s.scalar(select(func.count()).select_from(
            select(KbMember.article_id).group_by(KbMember.article_id).having(func.count() > 1).subquery())) or 0
        exact = s.scalar(select(func.count(KbMember.jira_key)).where(
            KbMember.how.in_(["Jira duplicate link", "same problem text"]))) or 0
        needs_check = s.scalar(select(func.count(KbArticle.id)).where(
            KbArticle.needs_check.is_(True), KbArticle.status.not_in(["retired", "rejected"]))) or 0
        imports = list(s.scalars(select(KbImport).where(KbImport.source == "jira")))
        last_sync = max(((i.stats or {}).get("jira") or {}).get("last_sync", "") for i in imports) if imports else ""
        in_articles = len(member_keys(s))
    ai = sum(1 for d in tickets if (d.extraction or {}).get("source") == "ai")
    with_cause = sum(1 for d in tickets if _cause(d)[0])
    return {
        "tickets": len(tickets), "in_articles": in_articles, "ai_extracted": ai,
        "articles": sum(by_status.values()), "by_status": by_status,
        "published": by_status.get("published", 0), "to_review": by_status.get("review", 0) +
        by_status.get("revalidate", 0), "gaps": by_status.get("draft", 0), "needs_check": needs_check,
        "multi_ticket": multi, "exact_duplicates": exact,
        "answering": sum(1 for a in pub if a.rca_status != "unconfirmed" and a.solutions),
        "rca_confirmed_pct": round(100 * sum(1 for a in pub if a.rca_status == "confirmed") / len(pub)) if pub else None,
        "tickets_with_cause_pct": round(100 * with_cause / len(tickets)) if tickets else None,
        "last_sync": last_sync, "sources": len(imports), "metrics": metrics(), "settings": settings(),
    }
