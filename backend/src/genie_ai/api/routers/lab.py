"""Log Lab: try masking and parsing on a pasted or uploaded bot log. Nothing is stored."""

from __future__ import annotations

from dataclasses import asdict
from importlib import resources

from fastapi import APIRouter, Depends, File, Form, UploadFile

from genie_ai.api.deps import User, current_user
from genie_ai.api.schemas import ParseIn, TextIn
from genie_ai.config import get_settings
from genie_ai.intake.log_text import decode_log
from genie_ai.masking.masker import LeakGate, get_masker
from genie_ai.parsing.log_parser import parse_log

router = APIRouter(prefix="/lab", tags=["log-lab"])
MAX_LOG_BYTES = 5 * 1024 * 1024


def _analyse(text: str, markers: list[str] | None) -> dict:
    settings = get_settings()
    masker = get_masker()
    masked = masker.mask(text)
    leaks = LeakGate(masker).scan(masked.text)
    result = parse_log(masked.text, settings.library_namespaces,
                       markers if markers is not None else settings.write_step_markers)
    runs = []
    for r in result.runs:
        runs.append({
            "index": r.index, "start_line": r.start_line, "bot": r.bot, "version": r.version, "role": r.role,
            "records": len(r.records), "errors": len(r.errors), "last_step": r.last_step,
            "write_step_reached": r.write_step_reached, "breadcrumbs": r.breadcrumbs,
            "groups": [asdict(g) for g in r.groups],
            "log": [{"line": rec.line_no, "ts": rec.ts, "level": rec.level, "text": rec.full_text}
                    for rec in r.records],
        })
    return {
        "masked_text": masked.text,
        "masking_counts": masked.counts,
        "leak_findings": [f.__dict__ for f in leaks],
        "records": result.records,
        "unparsed_lines": result.unparsed_lines,
        "runs": runs,
    }


@router.post("/analyse")
def analyse(body: ParseIn, _: User = Depends(current_user)) -> dict:
    return _analyse(body.text, body.write_step_markers)


@router.post("/analyse-file")
async def analyse_file(file: UploadFile = File(...), write_step_markers: str = Form(""),
                       _: User = Depends(current_user)) -> dict:
    data = await file.read(MAX_LOG_BYTES + 1)
    if len(data) > MAX_LOG_BYTES:
        from fastapi import HTTPException
        raise HTTPException(413, "Log file larger than 5 MB")
    markers = [m.strip() for m in write_step_markers.split(",") if m.strip()] or None
    return _analyse(decode_log(data), markers)


@router.post("/mask")
def mask(body: TextIn, _: User = Depends(current_user)) -> dict:
    r = get_masker().mask(body.text)
    return {"masked_text": r.text, "masking_counts": r.counts}


@router.get("/sample")
def sample(_: User = Depends(current_user)) -> dict:
    text = resources.files("genie_ai.samples").joinpath("genie_sample.log").read_text(encoding="utf-8")
    return {"text": text}
