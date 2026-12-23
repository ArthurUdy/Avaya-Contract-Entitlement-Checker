"""FastAPI routes for authentication, catalogs, SR/Site loading, and deterministic contract checks."""
from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import APIRouter, Cookie, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from app.auth.ntlm_client import ReportAuthError, ReportClient, ReportFetchError
from app.auth.session_store import SessionStore, UserSession
from app.config_loader import AppConfig
from app.engine.orchestrator import ContractCheckOrchestrator
from app.usage_store import UsageStore

SESSION_COOKIE_NAME = "avaya_cc_sid"


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=256)


class ContractCheckRequest(BaseModel):
    sr_number: str = Field(..., min_length=3, max_length=32)
    product_id: str | None = Field(default=None, max_length=64)
    service_type_id: str | None = Field(default=None, max_length=64)
    delivery_mode: str | None = Field(default=None, max_length=32)


class SiteCheckRequest(BaseModel):
    site_fl: str = Field(..., min_length=6, max_length=16)
    product_id: str = Field(..., min_length=1, max_length=64)
    service_type_id: str | None = Field(default=None, max_length=64)
    delivery_mode: str | None = Field(default=None, max_length=32)


class _LoginRateLimiter:
    """Protect corporate AD accounts from repeated failed attempts per client IP."""

    def __init__(self, max_failures: int = 5, window_seconds: int = 300) -> None:
        self._max = max_failures
        self._window = window_seconds
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}

    def check_allowed(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            hits = [t for t in self._failures.get(key, []) if (now - t) < self._window]
            self._failures[key] = hits
            if len(hits) >= self._max:
                raise HTTPException(
                    status_code=429,
                    detail="Too many failed login attempts. Wait 5 minutes to avoid AD lockout.",
                )

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            hits = [t for t in self._failures.get(key, []) if (now - t) < self._window]
            hits.append(now)
            self._failures[key] = hits

    def clear(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


def build_router(
    config: AppConfig,
    sessions: SessionStore,
    orchestrator: ContractCheckOrchestrator,
    *,
    secure_cookie: bool = True,
    usage_store: UsageStore | None = None,
    admin_handles: set[str] | None = None,
) -> APIRouter:
    router = APIRouter()
    limiter = _LoginRateLimiter()
    admins = {h.strip().upper() for h in (admin_handles or set()) if h.strip()}

    def is_admin(handle: str | None) -> bool:
        return bool(handle and handle.strip().upper() in admins)

    def require_session(sid: str | None) -> UserSession:
        sess = sessions.get(sid)
        if sess is None:
            raise HTTPException(status_code=401, detail="Session expired. Please sign in again.")
        return sess

    def require_admin(sid: str | None) -> UserSession:
        sess = require_session(sid)
        if not is_admin(sess.handle):
            raise HTTPException(status_code=403, detail="Admin access required.")
        return sess

    def safe_record(**kwargs: Any) -> None:
        if usage_store is None:
            return
        try:
            usage_store.record_event(**kwargs)
        except Exception:
            pass

    @router.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "active_sessions": sessions.active_count(),
            "products_count": len(config.products),
            "service_types_count": len(config.service_types),
            "grace_period_calendar_months": config.policy.get("grace_period_calendar_months", 2),
        }

    @router.get("/api/me")
    def me(avaya_cc_sid: str | None = Cookie(default=None)) -> dict[str, Any]:
        sess = sessions.get(avaya_cc_sid)
        if sess is None:
            return {"authenticated": False}
        return {
            "authenticated": True,
            "handle": sess.handle,
            "display_name": sess.display_name,
            "is_admin": is_admin(sess.handle),
        }

    @router.post("/api/login")
    def login(payload: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
        client_ip = request.client.host if request.client else "unknown"
        rate_key = f"{client_ip}:{payload.username.strip().upper()}"
        limiter.check_allowed(rate_key)

        client = ReportClient(
            payload.username.strip(),
            payload.password,
            timeout_seconds=int(config.policy.get("report_timeout_seconds", 60)),
            max_concurrency=int(config.policy.get("report_max_concurrency", 3)),
        )
        try:
            info = client.verify_login()
        except ReportAuthError as exc:
            client.clear_secrets()
            limiter.record_failure(rate_key)
            raise HTTPException(
                status_code=401,
                detail="Authentication rejected by report.avaya.com. Check Global Handle & password.",
            ) from exc
        except ReportFetchError as exc:
            client.clear_secrets()
            raise HTTPException(status_code=502, detail=f"Failed to connect to report.avaya.com: {exc}") from exc

        limiter.clear(rate_key)
        sess = sessions.create(info["handle"], info["display_name"], client)
        safe_record(
            handle=sess.handle,
            display_name=sess.display_name,
            action="login",
            client_ip=client_ip,
        )
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=sess.token,
            httponly=True,
            secure=secure_cookie,
            samesite="lax",
            path="/",
        )
        return {
            "authenticated": True,
            "handle": sess.handle,
            "display_name": sess.display_name,
            "is_admin": is_admin(sess.handle),
        }

    @router.post("/api/logout")
    def logout(response: Response, avaya_cc_sid: str | None = Cookie(default=None)) -> dict[str, Any]:
        sessions.delete(avaya_cc_sid)
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return {"authenticated": False}

    @router.get("/api/catalogs")
    def catalogs(avaya_cc_sid: str | None = Cookie(default=None)) -> dict[str, Any]:
        require_session(avaya_cc_sid)
        return {
            "products": [
                {
                    "id": p["id"],
                    "label": p["label"],
                    "category": p.get("category", "Other"),
                    "aliases": p.get("aliases", []),
                }
                for p in config.products
            ],
            "service_types": [
                {
                    "id": s["id"],
                    "label": s["label"],
                    "category": s.get("category", "Other"),
                    "description": s.get("description", ""),
                    "default_delivery_mode": s.get("default_delivery_mode", "remote"),
                    "required_capabilities": s.get("required_capabilities", []),
                    "typically_out_of_scope_on_standard_maint": bool(
                        s.get("typically_out_of_scope_on_standard_maint", False)
                    ),
                }
                for s in config.service_types
            ],
            "delivery_modes": config.delivery_modes,
            "policy": {
                "grace_period_calendar_months": config.policy.get("grace_period_calendar_months", 2),
                "grace_period_applies_to_all_services": config.policy.get("grace_period_applies_to_all_services", True),
            },
        }

    @router.get("/api/sr/{sr_number}")
    def get_sr(sr_number: str, avaya_cc_sid: str | None = Cookie(default=None)) -> dict[str, Any]:
        sess = require_session(avaya_cc_sid)
        try:
            sr = orchestrator.load_sr(sess.client, sr_number)
            return {"sr": sr.to_dict()}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ReportAuthError as exc:
            sessions.delete(avaya_cc_sid)
            raise HTTPException(status_code=401, detail="report.avaya.com session expired. Sign in again.") from exc
        except ReportFetchError as exc:
            raise HTTPException(status_code=502, detail=f"report.avaya.com request failed: {exc}") from exc

    @router.post("/api/check")
    def check_contract(
        payload: ContractCheckRequest,
        request: Request,
        avaya_cc_sid: str | None = Cookie(default=None),
    ) -> dict[str, Any]:
        sess = require_session(avaya_cc_sid)
        if payload.product_id and payload.product_id != "sr_default" and payload.product_id not in config.products_by_id:
            raise HTTPException(status_code=400, detail=f"Invalid product option: {payload.product_id}")
        if payload.service_type_id and payload.service_type_id not in config.service_types_by_id:
            raise HTTPException(status_code=400, detail=f"Invalid service type option: {payload.service_type_id}")
        if payload.delivery_mode and payload.delivery_mode not in config.delivery_modes_by_id:
            raise HTTPException(status_code=400, detail=f"Invalid delivery mode option: {payload.delivery_mode}")

        t0 = time.monotonic()
        client_ip = request.client.host if request.client else ""
        try:
            result = orchestrator.check_contract(
                sess.client,
                payload.sr_number,
                product_id=payload.product_id,
                service_type_id=payload.service_type_id,
                delivery_mode=payload.delivery_mode,
            )
            dur_ms = int((time.monotonic() - t0) * 1000)
            safe_record(
                handle=sess.handle,
                display_name=sess.display_name,
                action="check_sr",
                lookup_type="sr",
                sr_number=result.sr_number,
                site_fl=result.site_fl,
                account_name=(result.sr or {}).get("account_name", ""),
                product_id=result.selected_product_id,
                product_label=result.selected_product_label,
                service_type=result.selected_service_type_label,
                delivery_mode=result.selected_delivery_mode,
                verdict=result.verdict,
                billable_flag=((result.sr or {}).get("billable") or "N").strip().upper(),
                duration_ms=dur_ms,
                client_ip=client_ip,
            )
            return result.to_dict()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ReportAuthError as exc:
            sessions.delete(avaya_cc_sid)
            raise HTTPException(status_code=401, detail="report.avaya.com session expired. Sign in again.") from exc
        except ReportFetchError as exc:
            raise HTTPException(status_code=502, detail=f"report.avaya.com request failed: {exc}") from exc

    @router.get("/api/site/{site_fl}")
    def get_site(site_fl: str, avaya_cc_sid: str | None = Cookie(default=None)) -> dict[str, Any]:
        sess = require_session(avaya_cc_sid)
        try:
            return orchestrator.load_site(sess.client, site_fl)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ReportAuthError as exc:
            sessions.delete(avaya_cc_sid)
            raise HTTPException(status_code=401, detail="report.avaya.com session expired. Sign in again.") from exc
        except ReportFetchError as exc:
            raise HTTPException(status_code=502, detail=f"report.avaya.com request failed: {exc}") from exc

    @router.post("/api/check-site")
    def check_site(
        payload: SiteCheckRequest,
        request: Request,
        avaya_cc_sid: str | None = Cookie(default=None),
    ) -> dict[str, Any]:
        sess = require_session(avaya_cc_sid)
        if payload.product_id not in config.products_by_id:
            raise HTTPException(status_code=400, detail=f"Invalid product option: {payload.product_id}")
        if payload.service_type_id and payload.service_type_id not in config.service_types_by_id:
            raise HTTPException(status_code=400, detail=f"Invalid service type option: {payload.service_type_id}")
        if payload.delivery_mode and payload.delivery_mode not in config.delivery_modes_by_id:
            raise HTTPException(status_code=400, detail=f"Invalid delivery mode option: {payload.delivery_mode}")
        t0 = time.monotonic()
        client_ip = request.client.host if request.client else ""
        try:
            result = orchestrator.check_site(
                sess.client,
                payload.site_fl,
                product_id=payload.product_id,
                service_type_id=payload.service_type_id,
                delivery_mode=payload.delivery_mode,
            )
            dur_ms = int((time.monotonic() - t0) * 1000)
            safe_record(
                handle=sess.handle,
                display_name=sess.display_name,
                action="check_site",
                lookup_type="site",
                sr_number="",
                site_fl=result.site_fl,
                account_name=(result.sr or {}).get("account_name", ""),
                product_id=result.selected_product_id,
                product_label=result.selected_product_label,
                service_type=result.selected_service_type_label,
                delivery_mode=result.selected_delivery_mode,
                verdict=result.verdict,
                billable_flag=((result.sr or {}).get("billable") or "N").strip().upper(),
                duration_ms=dur_ms,
                client_ip=client_ip,
            )
            return result.to_dict()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ReportAuthError as exc:
            sessions.delete(avaya_cc_sid)
            raise HTTPException(status_code=401, detail="report.avaya.com session expired. Sign in again.") from exc
        except ReportFetchError as exc:
            raise HTTPException(status_code=502, detail=f"report.avaya.com request failed: {exc}") from exc

    @router.get("/api/admin/usage")
    def admin_usage(
        days: int = Query(default=30, ge=0, le=3650),
        handle: str = Query(default="", max_length=64),
        search: str = Query(default="", max_length=128),
        billable: str = Query(default="", max_length=8),
        exclude_admins: bool = Query(default=False),
        limit: int = Query(default=200, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
        avaya_cc_sid: str | None = Cookie(default=None),
    ) -> dict[str, Any]:
        require_admin(avaya_cc_sid)
        if usage_store is None:
            raise HTTPException(status_code=503, detail="Usage analytics store is not enabled.")
        return usage_store.get_dashboard(
            days=days,
            handle=handle,
            search=search,
            billable=billable,
            exclude_handles=admins if exclude_admins else None,
            limit=limit,
            offset=offset,
            active_sessions=sessions.active_count(),
        )

    @router.get("/api/admin/usage/export.csv")
    def admin_usage_export(
        days: int = Query(default=30, ge=0, le=3650),
        handle: str = Query(default="", max_length=64),
        search: str = Query(default="", max_length=128),
        billable: str = Query(default="", max_length=8),
        exclude_admins: bool = Query(default=False),
        avaya_cc_sid: str | None = Cookie(default=None),
    ) -> Response:
        require_admin(avaya_cc_sid)
        if usage_store is None:
            raise HTTPException(status_code=503, detail="Usage analytics store is not enabled.")
        csv_body = usage_store.export_csv(
            days=days,
            handle=handle,
            search=search,
            billable=billable,
            exclude_handles=admins if exclude_admins else None,
        )
        return PlainTextResponse(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="avaya-contract-checker-usage.csv"'},
        )

    return router
