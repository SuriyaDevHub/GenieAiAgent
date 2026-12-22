"""Service health (the parts of this service) and dependency health (what it connects to) – kept separate.

Checked every CHECK_EVERY_S by the integration worker; samples are kept 48 hours for the 24-hour uptime figure.
Cheap checks only: an S3 listing of an empty prefix, a cached sign-in, Jira "myself", an Exchange sign-in.
The GPT and embedding models are NEVER called just to check them – they are judged from real use (ai_calls).
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta

from sqlalchemy import delete, func, select

from genie_ai.config import get_settings
from genie_ai.db import AiCall, AuditLog, HealthSample, Incident, Notification, session_scope, utcnow

log = logging.getLogger(__name__)
CHECK_EVERY_S = 300
KEEP_HOURS = 48
_lock = threading.Lock()
_last = 0.0

COMPONENTS = [
    ("intake_poller", "Intake poller", "Reads new bot logs from S3"),
    ("worker", "Integration worker", "Jira tickets, Jira sync, emails"),
    ("masker", "PII masker", "Masks personal data before anything is stored or sent"),
    ("triage", "Triage engine", "Outage → known issue → answer → rule → KB → AI"),
    ("kb_index", "Knowledge index", "FAISS vector index of past tickets"),
    ("outbox", "Notifications", "Email outbox"),
]
DEPENDENCIES = [
    ("s3_service", "AWS S3 – service bucket", "incidents, status, index snapshots"),
    ("s3_logs", "AWS S3 – bot log bucket", "bot log folders"),
    ("ai_signin", "AI platform sign-in", "OpenAM token for the AI gateway"),
    ("llm", "GPT (AI platform)", "judged from real calls only"),
    ("embeddings", "Embeddings (AI platform)", "judged from real use only"),
    ("jira", "Jira (gojira)", "ticket creation and sync"),
    ("email", "Exchange (shared mailbox)", "emails"),
    ("genie_auth", "Genie Auth", "passkeys"),
    ("sso", "SSO sign-in", "console login"),
]
LABELS = {k: (n, d) for k, n, d in COMPONENTS + DEPENDENCIES}
KIND = {**{k: "component" for k, _, _ in COMPONENTS}, **{k: "dependency" for k, _, _ in DEPENDENCIES}}


def _timed(fn):
    t0 = time.perf_counter()
    status, detail = fn()
    return status, detail, round((time.perf_counter() - t0) * 1000)


# ── components ────────────────────────────────────────────────────────────────────────
def _poller():
    from genie_ai.intake.poller import poller

    st = poller.status
    s = get_settings()
    if not st.get("running"):
        return ("off", "not running – logs are fetched by hand (Log intake → Fetch logs)") if not s.intake_enabled \
            else ("down", "enabled but not running")
    if st.get("last_error"):
        return "warn", f"last poll failed: {st['last_error'][:150]}"
    return "ok", f"last poll {st.get('last_poll') or '–'}"


def _worker():
    from genie_ai.integrations.worker import worker

    st = worker.status
    if not st.get("running"):
        return "off", "not running – no Jira, e-mail or intake configured"
    if st.get("last_error"):
        return "warn", st["last_error"][:150]
    return "ok", f"last run {st.get('last_run') or '–'}"


def _masker():
    from genie_ai.masking.masker import get_masker

    probe = "user jane.doe@example.com booked ISIN US0378331005 for employee 90000001 on host 10.1.2.3"
    out = get_masker().mask(probe).text
    leaked = [x for x in ("jane.doe@example.com", "US0378331005", "90000001", "10.1.2.3") if x in out]
    return ("down", f"self-test failed: {len(leaked)} value(s) not masked") if leaked else ("ok", "self-test passed")


def _triage():
    since = utcnow() - timedelta(hours=24)
    with session_scope() as s:
        n, avg = s.execute(select(func.count(Incident.id), func.avg(Incident.duration_ms))
                           .where(Incident.created_at >= since)).one()
    return "ok", f"{n} run(s) triaged in 24 h" + (f" · avg {round(avg or 0)} ms" if n else "")


def _kb():
    from genie_ai.kb.vector_index import active_index

    if not active_index.loaded:
        return "warn", "no index loaded – KB answers are skipped (build one in Knowledge base)"
    return "ok", f"index v{getattr(active_index, 'version', '?')} loaded"


def _outbox():
    since = utcnow() - timedelta(hours=24)
    with session_scope() as s:
        failed = s.scalar(select(func.count(Notification.id)).where(Notification.status == "failed",
                                                                    Notification.created_at >= since)) or 0
        queued = s.scalar(select(func.count(Notification.id)).where(Notification.status == "queued")) or 0
    if failed:
        return "warn", f"{failed} email(s) failed in 24 h · {queued} queued"
    return "ok", f"{queued} queued"


# ── dependencies ──────────────────────────────────────────────────────────────────────
def _s3(log_bucket: bool):
    s = get_settings()
    if s.storage_backend != "s3":
        return "off", f"local storage ({s.storage_backend})"
    from genie_ai.connectors.storage import get_log_store, get_store

    if log_bucket and not (s.s3_log_bucket or s.s3_bucket):
        return "warn", "log bucket not known yet (passkey not loaded)"
    store = get_log_store(s) if log_bucket else get_store(s)
    prefix = (s.intake_log_prefix if log_bucket else "") + "~genie-health-check/"
    store.list(prefix)  # an empty listing still proves the bucket, keys and network
    return "ok", "listing works"


def _ai_signin():
    s = get_settings()
    if s.llm_provider == "none" and s.embedding_provider in ("none", "local_hash"):
        return "off", "AI platform not used"
    if s.ai_auth_mode == "none":
        return "ok", "no sign-in needed"
    from genie_ai.connectors.ai_auth import get_ai_auth

    get_ai_auth(s).headers(s.llm_model)  # cached token: only signs in again when it has expired
    return "ok", "token valid"


def _from_use(purposes: tuple[str, ...], what: str):
    since = utcnow() - timedelta(hours=24)
    with session_scope() as s:
        rows = s.execute(select(AiCall.ok, AiCall.at).where(AiCall.purpose.in_(purposes), AiCall.at >= since)
                         .order_by(AiCall.at.desc()).limit(200)).all()
    if not rows:
        return "off", f"no {what} calls in 24 h – not checked separately"
    bad = sum(1 for ok, _ in rows if not ok)
    last_ok = next((at for ok, at in rows if ok), None)
    if rows[0][0] is False and bad >= 3:
        return "down", f"last {bad} of {len(rows)} call(s) failed"
    if bad:
        return "warn", f"{bad} of {len(rows)} call(s) failed in 24 h"
    return "ok", f"{len(rows)} call(s) OK in 24 h" + (f" · last {last_ok:%H:%M}" if last_ok else "")


def _llm():
    s = get_settings()
    if s.llm_provider == "none":
        return "off", "AI diagnosis switched off"
    return _from_use(("diagnosis", "l2_suggestion", "kb_fix"), "GPT")


def _embeddings():
    s = get_settings()
    if s.embedding_provider in ("none", "local_hash"):
        return "off", f"provider {s.embedding_provider} (no AI platform)"
    from genie_ai.kb.vector_index import active_index

    if active_index.loaded:
        return "ok", "index loaded; searched with the same model"
    return "warn", "no index loaded yet"


def _jira():
    s = get_settings()
    if not s.jira_enabled:
        return "off", "Jira switched off"
    from genie_ai.connectors.jira import JiraClient

    me = JiraClient().myself()
    return "ok", f"signed in as {me.get('name') or me.get('displayName') or 'service account'}"


def _email():
    s = get_settings()
    if s.notify_provider != "ews":
        return "off", f"provider {s.notify_provider} (not sent)"
    from genie_ai.connectors import ews_mail

    ews_mail.check_signin()
    return "ok", "signed in to the shared mailbox"


def _genie_auth():
    from genie_ai import secrets

    st = secrets.status()
    if st["source"] != "genie_auth":
        return "off", "secrets come from the service environment"
    bad = [x["setting"] for x in st["secrets"] if x["state"] == "error"]
    waiting = [x["setting"] for x in st["secrets"] if x["state"] not in ("ok", "error")]
    if bad:
        return "down", f"{len(bad)} passkey(s) failed: {', '.join(bad[:4])}"
    if waiting:
        return "warn", f"{len(waiting)} passkey(s) not loaded yet (waiting for a sign-in)"
    return "ok", f"{len(st['secrets'])} passkey(s) loaded"


def _sso():
    s = get_settings()
    if s.auth_mode != "login":
        return "off", f"sign-in mode {s.auth_mode}"
    since = utcnow() - timedelta(hours=24)
    with session_scope() as db:
        ok = db.scalar(select(func.max(AuditLog.at)).where(AuditLog.action == "auth.login", AuditLog.at >= since))
        down = db.scalar(select(func.max(AuditLog.at)).where(AuditLog.action == "auth.sso_unavailable",
                                                             AuditLog.at >= since))
    if down and (not ok or down > ok):
        return "down", f"sign-in service unavailable at {down:%H:%M}"
    return ("ok", f"last sign-in {ok:%H:%M}") if ok else ("off", "no sign-in in 24 h")


OUTSIDE = {"s3_service", "s3_logs", "ai_signin", "llm", "embeddings", "jira", "email", "genie_auth"}
CHECKS = {"intake_poller": _poller, "worker": _worker, "masker": _masker, "triage": _triage, "kb_index": _kb,
          "outbox": _outbox, "s3_service": lambda: _s3(False), "s3_logs": lambda: _s3(True), "ai_signin": _ai_signin,
          "llm": _llm, "embeddings": _embeddings, "jira": _jira, "email": _email, "genie_auth": _genie_auth,
          "sso": _sso}


def run_checks(force: bool = False) -> dict:
    """Run every check (at most every CHECK_EVERY_S unless forced) and store one sample each."""
    global _last
    with _lock:
        if not force and time.monotonic() - _last < CHECK_EVERY_S and _last:
            return {"skipped": True}
        _last = time.monotonic()
    out = {}
    samples = []
    from genie_ai import secrets

    waiting = secrets.waiting_for_sign_in()
    for name, fn in CHECKS.items():
        if waiting and name in OUTSIDE:  # no credentials yet: not a failure, nothing is called
            out[name] = "unknown"
            samples.append(HealthSample(kind=KIND[name], name=name, status="unknown",
                                        detail="Waiting for the first console sign-in – not checked yet", latency_ms=None))
            continue
        try:
            status, detail, ms = _timed(fn)
        except Exception as e:  # noqa: BLE001 – a failed check is the result, never an error page
            status, detail, ms = "down", f"{type(e).__name__}: {str(e)[:200]}", None
        out[name] = status
        samples.append(HealthSample(kind=KIND[name], name=name, status=status, detail=detail[:300], latency_ms=ms))
    with session_scope() as s:
        s.add_all(samples)
        s.execute(delete(HealthSample).where(HealthSample.at < utcnow() - timedelta(hours=KEEP_HOURS)))
    return out


def snapshot() -> dict:
    """Latest status per check plus 24-hour uptime, for the health pages and the top bar."""
    since = utcnow() - timedelta(hours=24)
    with session_scope() as s:
        rows = s.execute(select(HealthSample).where(HealthSample.at >= since).order_by(HealthSample.at)).scalars().all()
        latest: dict[str, HealthSample] = {}
        counts: dict[str, list[int]] = {}
        history: dict[str, list[dict]] = {}
        for r in rows:
            latest[r.name] = r
            c = counts.setdefault(r.name, [0, 0])
            if r.status != "off":
                c[1] += 1
                c[0] += r.status == "ok"
            history.setdefault(r.name, []).append({"at": r.at.isoformat(), "status": r.status})
        items = []
        for name, (label, purpose) in LABELS.items():
            r = latest.get(name)
            ok, total = counts.get(name, [0, 0])
            items.append({"name": name, "kind": KIND[name], "label": label, "purpose": purpose,
                          "status": r.status if r else "unknown", "detail": r.detail if r else "not checked yet",
                          "latency_ms": r.latency_ms if r else None, "checked_at": r.at.isoformat() if r else None,
                          "uptime_24h": round(ok / total * 100, 1) if total else None,
                          "history": history.get(name, [])[-48:]})
    comp = [i for i in items if i["kind"] == "component"]
    deps = [i for i in items if i["kind"] == "dependency"]

    def overall(xs):
        st = {x["status"] for x in xs}
        return ("down" if "down" in st else "warn" if "warn" in st else "ok" if "ok" in st
                else "off" if st == {"off"} else "unknown")

    return {"service": overall(comp), "dependencies": overall(deps), "components": comp, "connections": deps,
            "degraded": [x["label"] for x in deps if x["status"] in ("warn", "down")]}
