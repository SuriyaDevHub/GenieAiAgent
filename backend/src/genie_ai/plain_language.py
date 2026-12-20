"""Business-friendly L1 resolution: one fixed layout and a free, rule-based plain-language check.

Genie Bot users work in Business Ops, not IT. Every message they get follows the same four parts:
  1. What happened      – one sentence, no technical words
  2. Whose problem      – "Nothing is wrong on your side" / "Something on your side needs a quick fix" / …
  3. What to do         – up to 3 short steps
  4. What happens next  – rerun, wait, or Genie support takes over

The check never calls the AI. It flags technical words (with a plain alternative), long sentences and too many steps.
L2 can add allowed words (application names users know) and extra technical words in the console (ControlSetting).
"""

from __future__ import annotations

import re

from genie_ai.db import ControlSetting, audit, session_scope

KEY = "plain_language"
MAX_WORDS = 20
MAX_STEPS = 3
MAX_MESSAGE = 300

# technical word → plain alternative ("" = just leave it out / say it in plain words)
TERMS: dict[str, str] = {
    "exception": "error",
    "stack trace": "",
    "stacktrace": "",
    "null reference": "",
    "nullreference": "",
    "null": "empty",
    "api": "system",
    "http": "",
    "endpoint": "system",
    "server": "system",
    "service unavailable": "not available",
    "timeout": "did not respond in time",
    "timed out": "did not respond in time",
    "time-out": "did not respond in time",
    "com error": "Excel error",
    "interop": "",
    "dll": "",
    "registry": "",
    "cache": "",
    "script": "",
    "thread": "",
    "process id": "",
    "pid": "",
    "kill": "close",
    "debug": "",
    "log file": "",
    "logs": "",
    "config": "settings",
    "configuration": "settings",
    "credential": "login",
    "credentials": "login",
    "authentication": "login",
    "authorization": "access",
    "token": "login",
    "ssl": "",
    "tls": "",
    "certificate": "",
    "vpn": "company network connection",
    "proxy": "company network",
    "dns": "",
    "port": "",
    "localhost": "",
    "selenium": "",
    "webdriver": "",
    "chromedriver": "",
    "xpath": "",
    "selector": "",
    "element not found": "could not find a button or field on the screen",
    "deadlock": "",
    "sql": "",
    "database": "system",
    "query": "",
    "payload": "",
    "json": "",
    "xml": "",
    "parse": "read",
    "parsing": "reading",
    "serialize": "",
    "instance": "",
    "object reference": "",
    "runtime": "",
    "compile": "",
    "deploy": "update",
    "hotfix": "fix",
    "patch": "fix",
    "rca": "cause",
    "root cause": "cause",
    "l2": "Genie support",
    "l1": "",
    "jira": "ticket",
    "incident": "problem",
    "signature": "",
    "regex": "",
}
CODE_RE = re.compile(r"(\b[A-Z][a-z]+(?:\.[A-Z][A-Za-z]+){1,}\b|\b0x[0-9a-f]+\b|\bline \d+\b|\.cs\b|\(\d{3}\)|\bHTTP ?\d{3}\b"
                     r"|\b[45]\d\d\b(?= error| status| response)|[A-Za-z]:\\|<[A-Z_]+_\d+>)")
SENT_RE = re.compile(r"(?<=[.!?])\s+")
# Genie Pulse already has the log, the error and the run details and tells Genie support itself, so a user is never
# asked to report the problem, contact anyone, raise a ticket or send details. (An optional comment on the ticket
# request is offered by the "What happens next" text, not as a step.)
ASK_RE = re.compile(
    r"\breport (?:this|it|the (?:issue|problem|error|failure))\b"
    r"|\breport\b.{0,40}\bto (?:the )?(?:genie|support|it|helpdesk|help desk|service desk|team)\b"
    r"|\b(?:contact|call|e-?mail|message|inform|notify|reach out to|get in touch with|escalate to)\b.{0,30}"
    r"\b(?:support|helpdesk|help desk|service desk|it team|the team|genie team|l2|administrator|admin)\b"
    r"|\b(?:raise|log|open|create|submit|file)\b (?:a |an |the )?(?:new )?(?:support )?(?:ticket|incident|request|case)\b"
    r"|\b(?:provide|send|share|attach|forward|include|give|supply)\b.{0,40}"
    r"\b(?:details?|logs?|screenshots?|input|steps|information|info|error messages?|files?)\b"
    r"|\bsteps (?:leading to|to reproduce)\b", re.I)
DEFAULT_ALLOWED = ["ICON", "Fidessa", "Excel", "Outlook", "Chrome", "Edge", "Windows", "GenieGuard", "Genie",
                   "Bloomberg", "Pricing service", "Citrix", "SAP", "Bloomberg Terminal"]

OWNER_TEXT = {
    "EXTERNAL_DEPENDENCY": "Nothing is wrong on your side – a system the bot uses is not working.",
    "ENVIRONMENT": "Something on your PC needs a quick fix.",
    "ACCESS": "Your login or access needs a quick fix.",
    "DATA": "Something in your input needs a quick fix.",
    "BOT_DEFECT": "Nothing is wrong on your side – the Genie team needs to fix the bot.",
    "UNKNOWN": "Genie support will look into it.",
}


def _settings() -> dict:
    try:
        with session_scope() as s:
            row = s.get(ControlSetting, KEY)
            return dict(row.value or {}) if row is not None else {}
    except Exception:  # noqa: BLE001 – no database (unit tests): defaults
        return {}


def allowed_words() -> list[str]:
    v = _settings().get("allowed")
    return list(v) if isinstance(v, list) else list(DEFAULT_ALLOWED)


def extra_terms() -> dict[str, str]:
    v = _settings().get("terms")
    return {str(k).lower(): str(x) for k, x in v.items()} if isinstance(v, dict) else {}


def get_config() -> dict:
    return {"allowed": allowed_words(), "terms": extra_terms(), "builtin_terms": TERMS,
            "max_words": MAX_WORDS, "max_steps": MAX_STEPS}


def set_config(*, allowed: list[str] | None, terms: dict[str, str] | None, actor: str) -> dict:
    def clean_list(xs):
        out = []
        for x in xs or []:
            x = str(x).strip()[:60]
            if x and x.lower() not in {o.lower() for o in out}:
                out.append(x)
        return out[:100]

    value = _settings()
    if allowed is not None:
        value["allowed"] = clean_list(allowed)
    if terms is not None:
        value["terms"] = {str(k).strip().lower()[:60]: str(v).strip()[:80] for k, v in list(terms.items())[:100]
                          if str(k).strip() and len(str(k).strip()) >= 2}
    with session_scope() as s:
        row = s.get(ControlSetting, KEY)
        if row is None:
            s.add(ControlSetting(key=KEY, value=value, updated_by=actor))
        else:
            row.value, row.updated_by = value, actor
        audit(s, actor, "plain_language.changed", "control", KEY, allowed=len(value.get("allowed", [])),
              terms=len(value.get("terms", {})))
    return get_config()


def _term_hits(text: str, terms: dict[str, str], allowed: list[str]) -> list[dict]:
    low = text.lower()
    for a in allowed:  # words users know are never flagged
        low = re.sub(rf"\b{re.escape(a.lower())}\b", " ", low)
    hits, seen = [], set()
    for word in sorted(terms, key=len, reverse=True):
        if re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", low):
            if any(word in s for s in seen):  # "stack trace" already covers "trace"
                continue
            seen.add(word)
            hint = f"Avoid '{word}'" + (f" – say '{terms[word]}'" if terms[word] else " – describe it in everyday words")
            hits.append({"kind": "word", "word": word, "suggest": terms[word], "hint": hint})
    return hits


def check(message: str = "", steps: list[str] | None = None, *, allowed: list[str] | None = None,
          terms: dict[str, str] | None = None) -> dict:
    """Free plain-language check. ok = nothing a Business Ops user would stumble on."""
    steps = [s for s in (steps or []) if s and s.strip()]
    allowed = allowed_words() if allowed is None else allowed
    terms = {**TERMS, **(extra_terms() if terms is None else terms)}
    text = " ".join([message, *steps])
    hints = _term_hits(text, terms, allowed)
    for part in [*SENT_RE.split(message.strip()), *steps]:
        if part and ASK_RE.search(part):
            hints.append({"kind": "ask", "word": part[:40], "suggest": "",
                          "hint": f"'{part[:60]}' asks the user to report or send something – Genie Pulse already "
                                  "has the details and tells Genie support itself. Leave it out."})
    stripped = text
    for a in allowed:
        stripped = re.sub(rf"\b{re.escape(a)}\b", " ", stripped)
    for m in {m.group(0) for m in CODE_RE.finditer(stripped)}:
        hints.append({"kind": "code", "word": m, "suggest": "",
                      "hint": f"'{m}' looks like code, a file path or an error number – leave it out"})
    for part in [*SENT_RE.split(message.strip()), *steps]:
        n = len(part.split())
        if n > MAX_WORDS:
            hints.append({"kind": "long", "word": part[:40], "suggest": "",
                          "hint": f"Sentence of {n} words – keep it under {MAX_WORDS}"})
    if len(steps) > MAX_STEPS:
        hints.append({"kind": "steps", "word": "", "suggest": "", "hint": f"{len(steps)} steps – keep it to {MAX_STEPS}"})
    if len(message) > MAX_MESSAGE:
        hints.append({"kind": "long", "word": "", "suggest": "",
                      "hint": f"Message of {len(message)} characters – keep it under {MAX_MESSAGE}"})
    return {"ok": not hints, "hints": hints}


def strip_asks(message: str, steps: list[str]) -> tuple[str, list[str], int]:
    """Drop sentences and steps that ask the user to report the problem or send details. Returns the rest + count."""
    sents = [x for x in SENT_RE.split((message or "").strip()) if x]
    keep = [x for x in sents if not ASK_RE.search(x)]
    kept_steps = [x for x in (steps or []) if not ASK_RE.search(x)]
    return " ".join(keep), kept_steps, (len(sents) - len(keep)) + (len(steps or []) - len(kept_steps))


def owner_text(category: str) -> str:
    return OWNER_TEXT.get(category, OWNER_TEXT["UNKNOWN"])


def next_text(*, category: str, source: str, rerun_safe: bool, write_step: bool, ticket: bool) -> str:
    if source == "dependency":  # a declared outage: users are emailed when it ends
        return "No need to raise a ticket. You will be told when the system is back – then rerun the task."
    if category == "EXTERNAL_DEPENDENCY":
        return "Rerun the task a little later. If it fails again, you can raise a ticket from this window."
    if write_step:
        return ("Some records may already have been created. Check them before you rerun, "
                "or ask Genie support to check for you.")
    if category in ("BOT_DEFECT", "UNKNOWN") or ticket:
        return ("Genie support is looking into it. You will get an email when it is fixed. "
                "Want to add something, like how urgent it is? Raise a ticket and add a comment – this is optional.")
    return "Rerun the task. If it fails again, you can raise a ticket from this window."


SUPPORT_CATEGORIES = ("BOT_DEFECT", "UNKNOWN")  # only Genie support can fix these
DONT_RUN = "Don't run this task again until you get the email saying it is fixed"
_TOLD = ("raised", "linked", "already_on", "requested")
_DEFAULT_STARTS = ("Nothing to do", "Click Raise ticket", "Click Add me", "")


def ticket_aware(doc: dict) -> dict:
    """Steps and "what happens next" must match the real ticket state – never "Genie support has been told" or
    "you will get an email" before there is a ticket the user is on. Our own default steps are rewritten; L2's
    workaround steps are kept. Changes `doc` in place and returns it."""
    cat, t = doc.get("category", "UNKNOWN"), dict(doc.get("ticket") or {})
    if cat not in SUPPORT_CATEGORIES or doc.get("source") == "dependency" or doc.get("state") == "FIX_READY" \
            or doc.get("known_issue", {}).get("testing"):
        return doc
    key, state = t.get("key") or "", t.get("state") or ""
    defect = cat == "BOT_DEFECT"
    if state in _TOLD or t.get("auto_submit"):
        first = (f"Nothing to do – Genie support has your ticket {key}" if key and state != "requested" else
                 "Nothing to do – a ticket has been raised for Genie support")
        nxt = "You will get an email when it is fixed." + (" You can keep running your other tasks." if defect else "")
    elif state == "already_raised" and key:
        first = f"Click Add me to {key} – that is all you need to do"
        nxt = (f"Genie support is already working on {key}. Once you are added, you will get an email when it is "
               "fixed.")
    else:
        first = ("Click Raise ticket so Genie support fixes the bot and emails you when it is done" if defect else
                 "Click Raise ticket so Genie support can find the cause and email you when it is fixed")
        nxt = ("Genie support can see this failure, but a ticket is what gets it "
               + ("fixed" if defect else "looked into") + " and gets you an email when it is done. "
               "You can add how urgent it is when you raise it.")
    steps = list(doc.get("user_steps") or [])
    if not steps or str(steps[0]).startswith(_DEFAULT_STARTS[:3]):
        doc.setdefault("answer_steps", list(doc.get("user_steps") or []))  # the general answer, for learning
        steps = [first] + ([DONT_RUN] if defect else [])
    doc["user_steps"] = steps[:MAX_STEPS]
    view = dict(doc.get("user_view") or {})
    if view:
        view["steps"], view["next"] = doc["user_steps"], nxt
        doc["user_view"] = view
    return doc


def user_view(d: dict, *, write_step: bool = False) -> dict:
    """The four-part layout from a decision / status document."""
    return {
        "what": d.get("message", ""),
        "who": owner_text(d.get("category", "UNKNOWN")),
        "steps": list(d.get("user_steps") or [])[:MAX_STEPS],
        "next": next_text(category=d.get("category", "UNKNOWN"), source=d.get("source", ""),
                          rerun_safe=bool((d.get("rerun") or {}).get("safe")), write_step=write_step,
                          ticket=bool((d.get("ticket") or {}).get("prepared"))),
    }

