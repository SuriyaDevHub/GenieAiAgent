"""Record of every AI call (masked prompt + answer), kept RETENTION_DAYS for audit, then deleted.

The prompt stored here is the text that passed masking and the leak check – i.e. exactly what left the service.
Never raises: auditing must not break triage.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import timedelta

from sqlalchemy import delete

from genie_ai.db import AiCall, session_scope, utcnow

log = logging.getLogger(__name__)
RETENTION_DAYS = 90
MAX_TEXT = 60_000
PROMPTS: dict[str, str] = {}  # purpose -> system prompt, for the read-only Prompts page


def prompt_version(system: str) -> str:
    return "p-" + hashlib.sha256((system or "").encode()).hexdigest()[:8]


def register_prompt(purpose: str, system: str) -> None:
    PROMPTS[purpose] = system


def record(*, purpose: str, model: str, system: str, prompt: str, answer: str = "", ok: bool = True,
           error: str = "", tokens_in: int = 0, tokens_out: int = 0, cost_usd: float = 0.0, latency_ms: int = 0,
           run_id: str = "", incident_id: int | None = None, ref: str = "") -> int | None:
    register_prompt(purpose, system)
    try:
        with session_scope() as s:
            row = AiCall(purpose=purpose[:30], model=(model or "")[:100], run_id=(run_id or "")[:64],
                         incident_id=incident_id, ref=(ref or "")[:100], prompt_version=prompt_version(system),
                         system_prompt=(system or "")[:MAX_TEXT], prompt=(prompt or "")[:MAX_TEXT],
                         answer=(answer or "")[:MAX_TEXT], ok=ok, error=(error or "")[:300], tokens_in=tokens_in or 0,
                         tokens_out=tokens_out or 0, cost_usd=cost_usd or 0.0, latency_ms=latency_ms or 0)
            s.add(row)
            s.flush()
            return row.id
    except Exception as e:  # noqa: BLE001
        log.warning("AI call not recorded: %s", type(e).__name__)
        return None


def link_run(run_id: str, incident_id: int) -> None:
    """Diagnosis calls happen before the incident exists: attach them once it does."""
    if not run_id:
        return
    try:
        with session_scope() as s:
            for row in s.query(AiCall).filter(AiCall.run_id == run_id, AiCall.incident_id.is_(None)):
                row.incident_id = incident_id
    except Exception as e:  # noqa: BLE001
        log.warning("AI call not linked: %s", type(e).__name__)


def purge(now=None) -> int:
    cutoff = (now or utcnow()) - timedelta(days=RETENTION_DAYS)
    with session_scope() as s:
        return s.execute(delete(AiCall).where(AiCall.at < cutoff)).rowcount or 0
