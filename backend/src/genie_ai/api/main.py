"""FastAPI application: /api/v1 for the web UI; serves the built UI from ./static when present."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from genie_ai import contract_check, secrets
from genie_ai.api.deps import authorize
from genie_ai.api.routers import (
    admin_db,
    bots,
    console,
    correlation,
    dashboard,
    findings,
    integrations,
    kb,
    kb_articles,
    known,
    lab,
    learning,
    long_runs,
    monitor,
    ops,
    pilot,
    plain,
    pulse,
    rules,
    sim_pc,
    system,
    users,
)
from genie_ai.api.routers import auth as auth_router
from genie_ai.config import get_settings
from genie_ai.db import init_db
from genie_ai.intake.poller import poller
from genie_ai.integrations.worker import worker
from genie_ai.kb.service import load_active_index
from genie_ai.triage.knowledge import get_knowledge


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    settings.safety_check()
    problems = contract_check.check()  # own connector files must match what the core calls
    if problems:
        raise RuntimeError("Connector contract not met (python -m genie_ai.contract_check): " + "; ".join(problems))
    init_db()
    try:
        from genie_ai.intake.lifecycle import repair_false_fix_failed, repair_stale_pending

        repair_false_fix_failed()
        repair_stale_pending()  # several pending incidents of one user + task: keep only the latest
    except Exception:  # noqa: BLE001 – a repair must never stop the service
        pass
    try:  # failures that came back after their ticket was closed but were treated as new ones
        from genie_ai.known_issues import activate_proposed, repair_missed_regressions

        repair_missed_regressions()
        activate_proposed()  # issues no longer wait for L2's confirmation
    except Exception:  # noqa: BLE001 – a repair must never stop the service
        pass
    try:  # AI diffs copied into L2 notes before Dec 2026 – keep the words only
        from genie_ai.code_findings import repair_diff_in_notes

        repair_diff_in_notes()
    except Exception:  # noqa: BLE001 – a repair must never stop the service
        pass
    secrets.restore_login_psid()  # login_user PSID mode: reuse the newest active console session after a restart
    waiting = secrets.waiting_for_sign_in(settings)  # login_user PSID mode, nobody signed in yet: no outside calls
    if not waiting:
        load_active_index()  # otherwise the poller loads it after the first sign-in
    get_knowledge(settings)  # fail fast on a broken rules.yaml
    if settings.intake_enabled and not waiting:
        try:  # GenieGuard reads pilot mode + kill switch from this file; refresh it on every start
            from genie_ai.intake.processor import publish_dependencies

            publish_dependencies()
        except Exception:  # noqa: BLE001 – S3 down at start: the next status change publishes it
            pass
        poller.start()
    if settings.intake_enabled or settings.jira_enabled or settings.notify_provider == "ews":
        worker.start()  # Jira tickets, emails, Jira status sync – also when logs are only fetched by hand
    yield
    poller.stop()
    worker.stop()


class ViewerZone:
    """Takes the console's chosen time zone (X-Genie-TZ) so per-day charts count days in that zone."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            from genie_ai import timezones

            tz = next((v.decode("latin-1") for k, v in scope.get("headers") or [] if k == b"x-genie-tz"), "")
            timezones.set_viewer(tz)
        await self.app(scope, receive, send)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Genie AI Support Service", version=settings.app_version, lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"],
                       allow_headers=["*"])
    app.add_middleware(ViewerZone)
    app.include_router(system.health_router, prefix="/api/v1")
    app.include_router(auth_router.router, prefix="/api/v1")  # login page; /auth/me and logout check the session
    app.include_router(sim_pc.door, prefix="/api/v1")  # PC simulator (DEV/UAT): simulator key, not a console session
    signed_in = [Depends(authorize)]  # every console endpoint: signed-in user (+ role check in login mode)
    for r in (system.router, lab.router, kb.router, ops.router, integrations.router, dashboard.router, pilot.router,
              users.router, bots.router, known.router, rules.router, console.router, learning.router, admin_db.router, pulse.router,
              findings.router, plain.router, kb_articles.router, correlation.router,
              long_runs.router, monitor.router, sim_pc.router):
        app.include_router(r, prefix="/api/v1", dependencies=signed_in)

    static = settings.static_dir
    if static.is_dir():
        app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            f = static / path
            return FileResponse(f if path and f.is_file() else static / "index.html")

    return app


app = create_app()
