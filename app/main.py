"""FastAPI application entrypoint for Avaya Contract Checker."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import build_router
from app.auth.session_store import SessionStore
from app.config_loader import load_config
from app.engine.orchestrator import ContractCheckOrchestrator


def create_app() -> FastAPI:
    config = load_config()
    sessions = SessionStore(
        idle_ttl_seconds=int(config.policy.get("session_idle_ttl_seconds", 1800)),
    )
    orchestrator = ContractCheckOrchestrator(config)
    secure_cookie = os.environ.get("CONTRACT_CHECKER_INSECURE_COOKIE", "0") != "1"

    app = FastAPI(
        title="Avaya Contract & Entitlement Checker",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
    )

    @app.middleware("http")
    async def add_security_headers(request, call_next):
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    app.include_router(
        build_router(config, sessions, orchestrator, secure_cookie=secure_cookie)
    )

    static_dir = Path(__file__).resolve().parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/")
    def index():
        return FileResponse(str(static_dir / "index.html"))

    @app.get("/help")
    def help_page():
        return FileResponse(str(static_dir / "help.html"))

    return app


app = create_app()
