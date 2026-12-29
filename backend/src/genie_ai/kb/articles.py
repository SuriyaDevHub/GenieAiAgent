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
import uuid
from collections import Counter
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
    KbImport,
    KbMember,
    KbPairLabel,
    KnowledgeVersion,
    audit,
    session_scope,
    utcnow,
)
from genie_ai.kb.extract import NOISE
from genie_ai.masking.masker import LeakGate, get_masker

log = logging.getLogger(__name__)

KEY = "kb_articles"
PAIRS_KEY = "kb_article_pairs"
MIGRATED_KEY = "kb_articles_migrated"
CARD_IMPORT = "Knowledge articles"
DEFAULTS = {"group": 0.85, "strong": 0.95, "related": 0.70, "duplicate": 0.78, "auto_publish": True,
            "sync_every_hours": 0}
STATUSES = ("draft", "review", "published", "revalidate", "reference", "retired", "rejected")
FIXED = ("published", "revalidate", "reference", "retired", "rejected")  # their tickets stay; their text is L2's
ANSWERING = ("published", "revalidate")
SOLUTION_KINDS = ("fix", "workaround")
MAX_SOLUTIONS = 10
_lock = threading.Lock()


class ArticleError(ValueError):
    pass


# ── settings ──────────────────────────────────────────────────────────────────────────
def settings() -> dict:
    v = dict(DEFAULTS)
    with session_scope() as s:
        row = s.get(ControlSetting, KEY)
        if row and isinstance(row.value, dict):
            for k in DEFAULTS:
                if k in row.value:
                    v[k] = row.value[k]
    return v


def save_settings(values: dict, actor: str) -> dict:
    new = settings()
    for k in ("group", "strong", "related", "duplicate"):
        if values.get(k) is not None:
            x = float(values[k])
            if not 0.3 <= x <= 1.0:
                raise ArticleError(f"{k} must be between 0.30 and 1.00")
            new[k] = round(x, 3)
    if not new["related"] < new["group"] <= new["strong"]:
        raise ArticleError("Keep related < group ≤ strong")
    if not new["related"] <= new["duplicate"] <= new["strong"]:
        raise ArticleError("Keep related ≤ possible duplicate ≤ strong")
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


# ── grouping ──────────────────────────────────────────────────────────────────────────
_ERR_NOISE = re.compile(r"<[a-z_]+(_\d+)?>|'[^']*'|\"[^\"]*\"|\b\d[\d.,:/-]*\b|[^a-z0-9 .]")
# Messages too common to say anything on their own: they group only with the code location (signature).
_GENERIC = re.compile(r"object reference not set|index was outside|sequence contains no|not in a correct format|"
                      r"specified cast is not valid|value cannot be null|operation has timed out|exception of type|"
                      r"an error occurred|unknown error|unhandled exception", re.I)
_WORD = re.compile(r"[a-z]{3,}")


def error_key(d: KbDocument) -> str:
    """The ticket's error with numbers, names and placeholders removed – "" when there is no usable error."""
    if d.signature:
        return f"sig:{d.signature}"
    ex = d.extraction or {}
    line = next((x[7:] for x in (d.symptom_text or "").splitlines() if x.startswith("Error: ")), "")
    for c in [line, *(ex.get("error_signatures") or [])]:
        k = re.sub(r"\s+", " ", _ERR_NOISE.sub(" ", (c or "").lower())).strip(" .")
        if len(k) >= 12 and len(k.split()) >= 2 and not _GENERIC.search(k):
            return k[:160]
    return ""


def _words(t: str) -> set[str]:
    return set(_WORD.findall((t or "").lower()))


class _Ticket:
    __slots__ = ("bot", "cause", "cause_status", "doc", "err", "i", "key", "links", "problem_hash", "summary_norm",
                 "task")

    def __init__(self, i: int, d: KbDocument, bot: str, task: str, rest: str):
        self.i, self.doc, self.key, self.bot, self.task = i, d, d.jira_key, bot, task
        self.cause, self.cause_status, _ = _cause(d)
        self.err = error_key(d)
        p = _norm((d.extraction or {}).get("problem") or (d.sections or {}).get("problem") or "")
        self.problem_hash = hashlib.sha1(p.encode()).hexdigest() if len(p) >= 30 else ""
        self.summary_norm = _norm(rest) if len(_norm(rest)) >= 12 else ""
        self.links = {(x.get("key") or "").upper(): (x.get("type") or "") for x in d.links or [] if x.get("key")}


def _apart(a: _Ticket, b: _Ticket) -> bool:
    """Never together: different bots, or two confirmed causes that share almost no words."""
    if a.bot and b.bot and a.bot.lower() != b.bot.lower():
        return True
    if a.cause_status == b.cause_status == "confirmed":
        wa, wb = _words(a.cause), _words(b.cause)
        if len(wa) >= 3 and len(wb) >= 3 and len(wa & wb) / len(wa | wb) < 0.25:
            return True
    return False


def _group(tickets: list[_Ticket], vec: np.ndarray, idx: dict[int, int], labels: list[tuple[str, str, str]],
           fixed: dict[int, int], cfg: dict) -> list[dict]:
    """Step A: exact signals. Step B: the rest joins the most similar group of its bot, above the threshold.

    fixed: ticket index → article id L2 owns – those tickets stay where they are."""
    by_key = {t.key: t for t in tickets}
    cannot: set[tuple[int, int]] = set()
    must: list[tuple[int, int, str]] = []
    for a_key, b_key, label in labels:
        if a_key in by_key and b_key in by_key:
            x, y = sorted((by_key[a_key].i, by_key[b_key].i))
            if label == "same":
                must.append((x, y, "L2: same problem"))
            else:
                cannot.add((x, y))
    for t in tickets:
        for k2, typ in t.links.items():
            if k2 in by_key and "duplicate" in typ.lower():
                must.append((min(t.i, by_key[k2].i), max(t.i, by_key[k2].i), "Jira duplicate link"))
    signals = (("err", "same bot and error"), ("problem_hash", "same problem text"),
               ("summary_norm", "same title"))
    for attr, how in signals:
        seen: dict[tuple[str, str], int] = {}
        for t in tickets:
            v = getattr(t, attr)
            if v:
                k = ((t.bot or "").lower(), v)
                if k in seen:
                    must.append((seen[k], t.i, how))
                else:
                    seen[k] = t.i
    groups: dict[int, dict] = {}
    where: dict[int, int] = {}

    def new(i: int, how: str, score: float) -> None:
        groups[i] = {"members": {i}, "fixed": fixed.get(i), "how": {i: (how, score)}, "conf": 1.0, "exact": True}
        where[i] = i

    def blocked(ga: dict, gb: dict) -> bool:
        if ga["fixed"] is not None and gb["fixed"] is not None and ga["fixed"] != gb["fixed"]:
            return True  # two L2-owned articles: only L2 merges them
        return any((min(x, y), max(x, y)) in cannot or _apart(tickets[x], tickets[y])
                   for x in ga["members"] for y in gb["members"])

    def join(gid: int, i: int, how: str, score: float) -> None:
        old = where[i]
        if old == gid:
            return
        g, o = groups[gid], groups.pop(old)
        g["members"] |= o["members"]
        g["how"].update(o["how"])
        g["how"][i] = (how, score)
        g["fixed"] = g["fixed"] if g["fixed"] is not None else o["fixed"]
        g["conf"] = min(g["conf"], o["conf"], score)
        g["exact"] = g["exact"] and o["exact"] and score >= 1.0
        for m in o["members"]:
            where[m] = gid

    for t in tickets:
        new(t.i, "only ticket", 1.0)
    for i, aid in fixed.items():  # L2-owned articles start whole
        first = next(j for j, a2 in fixed.items() if a2 == aid)
        if first != i:
            join(where[first], i, "kept by L2", 1.0)
    for x, y, how in sorted(must, key=lambda m: (not m[2].startswith("L2"), m[0], m[1])):
        gx, gy = where[x], where[y]
        if gx != gy and not blocked(groups[gx], groups[gy]):
            join(gx, y, how, 1.0)
    # Step B – by meaning: single tickets (no exact signal) join the closest group of their bot.
    full = vec @ vec.T if vec.shape[0] else np.zeros((0, 0), np.float32)

    def sim(i: int, members: set[int]) -> float | None:
        a = idx.get(i)
        vs = [idx[m] for m in members if m in idx]
        if a is None or not vs:
            return None
        return float(full[a, vs].mean())

    singles = sorted((g for g in groups.values() if len(g["members"]) == 1 and g["fixed"] is None),
                     key=lambda g: tickets[next(iter(g["members"]))].key)
    for g in singles:
        i = next(iter(g["members"]))
        if where[i] != i or len(groups[i]["members"]) > 1:
            continue
        best, best_gid = 0.0, None
        for gid, other in groups.items():
            if gid == i:
                continue
            bot_o = next((tickets[m].bot for m in other["members"] if tickets[m].bot), "")
            if (tickets[i].bot or "").lower() != (bot_o or "").lower():
                continue
            sc = sim(i, other["members"])
            if sc is not None and sc > best and not blocked(groups[i], other):
                best, best_gid = sc, gid
        if best_gid is not None and best >= cfg["group"]:
            join(best_gid, i, f"similar problem {best:.2f}", round(best, 4))
    # Related groups (information only): same bot, similar on average, below the threshold.
    out = list(groups.values())
    for g in out:
        g["related"] = []
    if len(out) > 1 and vec.shape[0]:
        cent = {}
        for n, g in enumerate(out):
            vs = [idx[m] for m in g["members"] if m in idx]
            if vs:
                c = vec[vs].mean(axis=0)
                cent[n] = c / (np.linalg.norm(c) or 1)
        for n, g in enumerate(out):
            if n not in cent:
                continue
            bot = next((tickets[m].bot for m in g["members"] if tickets[m].bot), "")
            rel = []
            for m2, g2 in enumerate(out):
                if m2 == n or m2 not in cent:
                    continue
                if (next((tickets[m].bot for m in g2["members"] if tickets[m].bot), "") or "").lower() != \
                        (bot or "").lower():
                    continue
                sc = float(cent[n] @ cent[m2])
                if cfg["related"] <= sc < cfg["group"]:
                    rel.append((m2, sc))
            g["related"] = sorted(rel, key=lambda r: -r[1])[:5]
    for n, g in enumerate(out):
        g["cid"] = n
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
    if index and out.get("changed_cards"):
        schedule_index(user)
    return out


def _load(s) -> tuple:
    members0 = {m.jira_key: m.locked for m in s.scalars(select(KbMember))}
    docs = [d for d in _latest_tickets(s) if NOISE not in (d.exclude_reason or "")
            or (d.jira_key in members0 and members0[d.jira_key])]
    bots, tasks = _catalog(s)
    members = {m.jira_key: m for m in s.scalars(select(KbMember))}
    arts = {a.id: a for a in s.scalars(select(KbArticle))}
    labels = list(s.execute(select(KbPairLabel.a_key, KbPairLabel.b_key, KbPairLabel.label)))
    for x in (*docs, *arts.values(), *members.values()):
        s.expunge(x)
    return docs, bots, tasks, members, arts, labels


def _compute(docs, bots, tasks, members, arts, labels, cfg) -> tuple:
    tickets: list[_Ticket] = []
    titles: dict[str, str] = {}
    for i, d in enumerate(docs):
        b, t, rest = bot_task(d.summary or "", bots, tasks)
        tickets.append(_Ticket(i, d, b, t, rest))
        titles[d.jira_key] = rest[:200]
    # Tickets whose place L2 decided (or whose article L2 owns) do not move.
    fixed: dict[int, int] = {}
    for t in tickets:
        m = members.get(t.key)
        if m and m.article_id in arts and (m.locked or arts[m.article_id].status in FIXED or arts[m.article_id].edited):
            fixed[t.i] = m.article_id
    texts = [problem_text(t.doc) for t in tickets]
    have = [n for n, x in enumerate(texts) if x]
    vec, new_vectors = _embed([texts[n] for n in have], "kbp")
    idx = {n: k for k, n in enumerate(have)}
    return tickets, titles, _group(tickets, vec, idx, labels, fixed, cfg), new_vectors


def compare() -> dict:
    """Dry run: what grouping the current tickets would give now, next to what is stored – nothing is written."""
    cfg = settings()
    with session_scope() as s:
        docs, bots, tasks, members, arts, labels = _load(s)
        filtered = sum(1 for d in _latest_tickets(s) if NOISE in (d.exclude_reason or ""))
    tickets, _, clusters, _ = _compute(docs, bots, tasks, members, arts, labels, cfg)
    now_of = {tickets[i].key: c["cid"] for c in clusters for i in c["members"]}
    stored_of = {k: m.article_id for k, m in members.items()}

    def agree(of: dict) -> dict:
        tp = fp = fn = tn = 0
        for a, b, label in labels:
            together = a in of and of.get(a) == of.get(b)
            if label == "same":
                tp, fn = tp + together, fn + (not together)
            else:
                fp, tn = fp + together, tn + (not together)
        return {"precision": round(tp / (tp + fp), 3) if tp + fp else None,
                "recall": round(tp / (tp + fn), 3) if tp + fn else None, "labelled": len(labels)}

    stored_sizes = Counter(stored_of.values())
    with_fix = sum(1 for t in tickets if t.doc.resolution)
    by_how = Counter(h[0].split(" 0.")[0] for c in clusters for h in c["how"].values())
    return {
        "tickets": len(tickets), "filtered_out": filtered, "tickets_with_fix": with_fix,
        "now": {"groups": len(clusters), "multi": sum(1 for c in clusters if len(c["members"]) > 1),
                "single": sum(1 for c in clusters if len(c["members"]) == 1), "agreement": agree(now_of),
                "joined_by": dict(by_how.most_common())},
        "stored": {"groups": len(stored_sizes), "multi": sum(1 for n in stored_sizes.values() if n > 1),
                   "single": sum(1 for n in stored_sizes.values() if n == 1), "agreement": agree(stored_of)},
    }


def _regroup(user: str) -> dict:
    cfg = settings()
    _migrate(user)
    with session_scope() as s:
        docs, bots, tasks, members, arts, labels = _load(s)
    if not docs:
        return {"tickets": 0, "articles": 0, "changed_cards": 0}
    tickets, titles, clusters, new_vectors = _compute(docs, bots, tasks, members, arts, labels, cfg)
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
        # Tickets that left the KB (filtered out as not useful) no longer count for their article.
        s.execute(delete(KbMember).where(KbMember.jira_key.not_in([t.key for t in tickets]),
                                         KbMember.locked.is_(False)))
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
                how, score = c["how"].get(i, ("only ticket", 1.0))
                if len(c["members"]) > 1 and how == "only ticket":
                    how = "first ticket of the group"
                best = (score, how)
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
        # Optional quality check: pairs that were put together by meaning (not by an exact signal).
        labelled = {(a2, b2) for a2, b2, _ in labels}
        for c in order:
            joined_by_meaning = [i for i in c["members"] if c["how"].get(i, ("", 1.0))[1] < 1.0]
            first = min(c["members"], key=lambda i: tickets[i].key)
            for i in joined_by_meaning:
                ka, kb = sorted((tickets[first].key, tickets[i].key))
                if ka != kb and (ka, kb) not in labelled:
                    pending_pairs.append({"a": ka, "b": kb, "score": c["how"][i][1], "how": c["how"][i][0],
                                          "together": True})
        pending_pairs.sort(key=lambda p: hashlib.sha1(f"{utcnow():%Y-%m}{p['a']}{p['b']}".encode()).hexdigest())
        row = s.get(ControlSetting, PAIRS_KEY) or ControlSetting(key=PAIRS_KEY)
        row.value, row.updated_by = {"pairs": pending_pairs[:200], "at": utcnow().isoformat()}, user
        s.merge(row)
        total = s.scalar(select(func.count(KbArticle.id))) or 0
        audit(s, user, "kb.articles.regrouped", "kb_articles", "", tickets=len(tickets), articles=total,
              **{k: v for k, v in stats.items()})
    return {"tickets": len(tickets), "articles": int(total), "new_embeddings": new_vectors,
            "by_meaning": len(pending_pairs), **{k: stats[k] for k in ("new", "auto_published", "needs_check",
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
            "conflicts": len(a.conflicts or []), "version": a.version, "proven_runs": a.proven_runs or 0,
            "validated": a.status in ANSWERING and bool(a.proven_runs),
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
        out.update(quality=quality(a, len(ms)), bucket=bucket(a, len(ms)))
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
        idx, f = values.get("ai_cause_used"), a.ai_fix or {}
        causes = f.get("possible_causes") or []
        if isinstance(idx, int) and 0 <= idx < len(causes) and not f.get("cause_used_at") \
                and (a.root_cause or "").strip() == causes[idx].get("cause", "").strip():
            a.ai_fix = {**f, "possible_causes": [dict(x, used=(n == idx)) for n, x in enumerate(causes)],
                        "cause_used_by": user, "cause_used_at": utcnow().isoformat()}
            audit(s, user, "kb.article.ai_cause_used", "kb_article", aid, index=idx, via="draft")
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
    """reject (archive: not useful) | retire (out of date) | reference (keep as L2 context, never answers users) |
    review (take back for review) | confirm (revalidated)."""
    with session_scope() as s:
        a = s.get(KbArticle, aid)
        if a is None:
            raise ArticleError("Article not found")
        if status == "confirm":
            if a.status != "revalidate":
                raise ArticleError("Only an article to revalidate can be confirmed")
            a.status, a.revalidate_reason, a.published_by, a.published_at = "published", "", user, utcnow()
            a.needs_check, a.check_reason = False, ""
        elif status in ("rejected", "retired", "review", "reference"):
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
    """Merge one article into another (kept for the old "Merge into KB-n" box): see kb/merging.py."""
    from genie_ai.kb import merging

    out = merging.merge_many(target, [source], user)
    return {"id": target, "merged": source, "tickets": out["tickets"], "merge_id": out["merge_id"]}


def split(aid: int, keys: list[str], user: str) -> dict:
    """'Not the same problem': the chosen tickets leave together for a new article and never rejoin the others."""
    with session_scope() as s:
        if s.get(KbArticle, aid) is None:
            raise ArticleError("Article not found")
        current = _members(s, aid)
        keys = [k for k in keys if k in current]
        if not keys or len(keys) == len(current):
            raise ArticleError("Choose some, not all, of the article's tickets")
        a = KbArticle(status="review", created_at=utcnow())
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


# ── review queue: three buckets ───────────────────────────────────────────────────────
BUCKETS = ("ready", "fix", "oneoff")
OPEN = ("draft", "review", "revalidate")


def jira_solutions(a: KbArticle) -> list[dict]:
    """Fixes and workarounds from Jira or L2 – an AI suggestion counts only once a real rerun proved it."""
    return [x for x in a.solutions or [] if x.get("text") and (x.get("source") != "AI" or x.get("proven"))]


def quality(a: KbArticle, tickets: int) -> dict:
    """Checklist on each card. must = needed to publish; the rest show what would make the article better."""
    from genie_ai import plain_language

    sols = a.solutions or []
    ut = a.user_text or {}
    user_ok = plain_language.check(ut.get("message", ""), ut.get("steps") or [])["ok"] if ut else None
    items = [
        ("title", "Has a title", bool((a.title or "").strip()), True),
        ("problem", "Problem described", len((a.problem or a.title or "").strip()) >= 15, True),
        ("solution", "Has a workaround or fix", any(x.get("text") for x in sols), True),
        ("cause", "Cause written down", bool((a.root_cause or "").strip()), False),
        ("confirmed", "Cause confirmed", a.rca_status == "confirmed", False),
        ("workaround", "Workaround for the user", any(x.get("kind") == "workaround" for x in sols), False),
        ("from_jira", "Fix comes from Jira or L2 (not only AI)", bool(jira_solutions(a)), False),
        ("evidence", "Seen in 2 or more tickets", tickets >= 2, False),
        ("environment", "Bot known", bool(a.bot), False),
    ]
    if user_ok is not None:
        items.append(("user_text", "User wording is plain", bool(user_ok), False))
    checks = [{"key": k, "label": lab, "ok": ok, "must": must} for k, lab, ok, must in items]
    return {"checks": checks, "score": round(sum(c["ok"] for c in checks) / len(checks), 2),
            "can_approve": all(c["ok"] for c in checks if c["must"])}


def bucket(a: KbArticle, tickets: int) -> str:
    """ready: a cause and a fix from Jira/L2, seen in 2+ tickets or confirmed – L2 reads and publishes.
    fix: cause or fix missing – ask the AI on click, or write it. oneoff: a single ticket that is not ready.
    done: published, reference, retired or rejected – not in the queue."""
    if a.status not in OPEN:
        return "done"
    has_fix, has_cause = bool(jira_solutions(a)), bool((a.root_cause or "").strip())
    if has_fix and has_cause and (tickets >= 2 or a.rca_status == "confirmed") and not a.conflicts:
        return "ready"
    if a.status == "revalidate" or tickets >= 2:
        return "ready" if a.status == "revalidate" else "fix"
    return "oneoff"


def queue(bot: str = "", bucket_: str = "", q: str = "") -> dict:
    """The Review queue: counts per bot and bucket, and the cards of one bot / bucket."""
    with session_scope() as s:
        counts = dict(s.execute(select(KbMember.article_id, func.count()).group_by(KbMember.article_id)).all())
        arts = list(s.scalars(select(KbArticle).where(KbArticle.status.in_(OPEN))))
        info = [(bucket(a, counts.get(a.id, 0)), a) for a in arts]
        per_bot: dict[str, Counter] = {}
        for b, a in info:
            per_bot.setdefault(a.bot or "", Counter())[b] += 1
        bots = [{"bot": k, "buckets": {x: c.get(x, 0) for x in BUCKETS}, "open": sum(c.values())}
                for k, c in sorted(per_bot.items(), key=lambda x: (-sum(x[1].values()), x[0]))]
        totals = {x: sum(c.get(x, 0) for c in per_bot.values()) for x in BUCKETS}
        ql = (q or "").strip().lower()
        hit_keys = set(s.scalars(select(KbMember.article_id).where(func.lower(KbMember.jira_key) == ql))) if ql else set()
        items = []
        for b, a in info:
            if bot and (a.bot or "") != bot or bucket_ and b != bucket_:
                continue
            if ql and not (a.id in hit_keys or ql in (a.title or "").lower() or ql in (a.problem or "").lower()
                           or ql == f"kb-{a.id}"):
                continue
            row = _row(a, counts.get(a.id, 0))
            f = a.ai_fix or {}
            row.update(ai_cause=bool(f.get("possible_causes")) and not f.get("cause_used_at") and not f.get("causes_dismissed_at"),
                       saved=bool(a.edited))
            row.update(bucket=b, quality=quality(a, counts.get(a.id, 0)), ai_draft=bool(a.ai_fix),
                       approve_batch=a.approve_batch, root_cause=(a.root_cause or "")[:300],
                       first_solution=next((x["text"][:300] for x in jira_solutions(a)), ""))
            items.append(row)
        order = {"ready": 0, "fix": 1, "oneoff": 2}
        items.sort(key=lambda r: (order.get(r["bucket"], 9), r["status"] != "revalidate", -r["tickets"], r["id"]))
        return {"bots": bots, "totals": totals, "items": items[:300], "total": len(items)}


def publish_many(ids: list[int], user: str) -> dict:
    """Publish several articles at once: ready ones, and one-offs L2 has reviewed and saved. One batch id: Undo takes
    them all back to review."""
    batch = uuid.uuid4().hex[:12]
    done, skipped = [], []
    with session_scope() as s:
        counts = dict(s.execute(select(KbMember.article_id, func.count()).group_by(KbMember.article_id)).all())
        now = utcnow()
        for aid in dict.fromkeys(ids[:300]):
            a = s.get(KbArticle, aid)
            b = bucket(a, counts.get(aid, 0)) if a is not None else ""
            if a is None or not (b == "ready" or (b == "oneoff" and a.edited)) \
                    or not quality(a, counts.get(aid, 0))["can_approve"]:
                skipped.append(aid)
                continue
            a.status, a.auto_published, a.published_by, a.published_at = "published", False, user, now
            a.needs_check, a.check_reason, a.revalidate_reason = False, "", ""
            a.reviewed_at, a.approve_batch = now, batch
            _version(s, a, user, "published (several)")
            _write_card(s, a, _members(s, aid))
            done.append(aid)
        if not done:
            raise ArticleError("None of these is ready to publish")
        audit(s, user, "kb.articles.published_many", "kb_article", "", batch=batch, articles=done)
    schedule_index(user)
    return {"published": len(done), "skipped": skipped, "batch": batch, "articles": done}


def undo_batch(batch: str, user: str) -> dict:
    with session_scope() as s:
        back = []
        for a in s.scalars(select(KbArticle).where(KbArticle.approve_batch == batch)):
            if a.status == "published":
                a.status, a.published_by, a.published_at = "review", "", None
                _version(s, a, user, "publish undone")
                _write_card(s, a, _members(s, a.id))
                back.append(a.id)
            a.approve_batch = None
        audit(s, user, "kb.articles.publish_undone", "kb_article", "", batch=batch, articles=back)
    if back:
        schedule_index(user)
    return {"batch": batch, "back_to_review": len(back)}


def draft_ids(bot: str = "", bucket_: str = "fix") -> list[int]:
    """Articles for AI drafts: in the 'needs a fix' bucket (or the given one), no saved AI draft yet."""
    with session_scope() as s:
        counts = dict(s.execute(select(KbMember.article_id, func.count()).group_by(KbMember.article_id)).all())
        q = select(KbArticle).where(KbArticle.status.in_(OPEN))
        if bot:
            q = q.where(KbArticle.bot == bot)
        return [a.id for a in s.scalars(q.order_by(KbArticle.id))
                if not a.ai_fix and bucket(a, counts.get(a.id, 0)) == bucket_]


# ── proof from real reruns ────────────────────────────────────────────────────────────
def record_proof(s, kb_key: str, incident_id: int) -> bool:
    """A user's real rerun worked after this article answered (called in the outcome transaction). Simulated and test
    reruns never get here. A published article with a proof is "Validated"."""
    if not (kb_key or "").startswith("KB-") or not kb_key[3:].isdigit():
        return False
    a = s.get(KbArticle, int(kb_key[3:]))
    if a is None:
        return False
    a.proven_runs = (a.proven_runs or 0) + 1
    a.last_proven_at = utcnow()
    audit(s, "genie-ai", "kb.article.proven", "kb_article", a.id, incident_id=incident_id, runs=a.proven_runs)
    return True


def proven_this_month(s) -> int:
    start = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return int(s.scalar(select(func.count(KbArticle.id)).where(KbArticle.last_proven_at >= start)) or 0)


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
        validated = sum(1 for a in pub if a.proven_runs)
        proven_month = proven_this_month(s)
        filtered = sum(1 for d in tickets if NOISE in (d.exclude_reason or ""))
        from genie_ai.kb.ai_fix import cause_stats

        ai_causes = cause_stats(s)
    queue_totals = queue()["totals"]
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
        "validated": validated, "proven_this_month": proven_month, "filtered_out": filtered,
        "queue": queue_totals, "ai_causes": ai_causes,
    }
