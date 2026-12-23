"""FastAPI application entrypoint for Avaya Contract Checker."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import Cookie, FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import SESSION_COOKIE_NAME, build_router
from app.auth.session_store import SessionStore
from app.config_loader import load_config
from app.engine.orchestrator import ContractCheckOrchestrator
from app.usage_store import UsageStore


def _load_dotenv_defaults(project_root: Path) -> None:
    """Populate missing env vars from a local .env file when running outside Docker."""
    env_file = project_root / ".env"
    if not env_file.is_file():
        return
    try:
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            key = k.strip()
            val = v.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
    except OSError:
        pass


def _parse_admin_handles(raw: str) -> set[str]:
    out: set[str] = set()
    for part in (raw or "").split(","):
        cleaned = part.strip().upper()
        if "\\" in cleaned:
            cleaned = cleaned.split("\\", 1)[1].strip()
        if cleaned:
            out.add(cleaned)
    return out


def create_app() -> FastAPI:
    project_root = Path(__file__).resolve().parent.parent
    _load_dotenv_defaults(project_root)

    config = load_config()
    sessions = SessionStore(
        idle_ttl_seconds=int(config.policy.get("session_idle_ttl_seconds", 1800)),
    )
    orchestrator = ContractCheckOrchestrator(config)
    secure_cookie = os.environ.get("CONTRACT_CHECKER_INSECURE_COOKIE", "0") != "1"
    admin_handles = _parse_admin_handles(os.environ.get("CONTRACT_CHECKER_ADMIN_HANDLES", ""))
    usage_db_path = Path(
        os.environ.get("CONTRACT_CHECKER_USAGE_DB", str(project_root / "data" / "usage.db"))
    )
    usage_store = UsageStore(usage_db_path)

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
        build_router(
            config,
            sessions,
            orchestrator,
            secure_cookie=secure_cookie,
            usage_store=usage_store,
            admin_handles=admin_handles,
        )
    )

    static_dir = Path(__file__).resolve().parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/")
    def index():
        return FileResponse(str(static_dir / "index.html"))

    @app.get("/help")
    def help_page():
        return FileResponse(str(static_dir / "help.html"))

    @app.get("/admin")
    def admin_page(avaya_cc_sid: str | None = Cookie(default=None)):
        sess = sessions.get(avaya_cc_sid)
        if sess is None:
            return RedirectResponse(url="/", status_code=302)
        if sess.handle.strip().upper() not in admin_handles:
            raise HTTPException(status_code=403, detail="Admin access required.")
        return FileResponse(str(static_dir / "admin.html"))

    return app


app = create_app()
