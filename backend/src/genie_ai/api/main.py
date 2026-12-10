"""FastAPI application: /api/v1 for the web UI; serves the built UI from ./static when present."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from genie_ai.api.routers import kb, lab, system
from genie_ai.config import get_settings
from genie_ai.db import init_db
from genie_ai.kb.service import load_active_index


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    settings.safety_check()
    init_db()
    load_active_index()
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Genie AI Support Service", version=settings.app_version, lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"],
                       allow_headers=["*"])
    for r in (system.router, lab.router, kb.router):
        app.include_router(r, prefix="/api/v1")

    static = Path(__file__).resolve().parents[3] / "static"
    if static.is_dir():
        app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            f = static / path
            return FileResponse(f if path and f.is_file() else static / "index.html")

    return app


app = create_app()
