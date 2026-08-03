from __future__ import annotations

import hmac
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .core.config import PROJECT_ROOT, get_settings
from .features.auth.service import (
    CSRF_COOKIE,
    authenticate_request,
    digest,
)
from .features.auth.service import (
    router as auth_router,
)
from .features.chat.api.router import router as chat_router
from .features.files.router import router as files_router
from .features.network.router import router as network_router
from .features.projects.router import router as project_router
from .features.projects.workspace_routes import router as workspace_router
from .features.rag.router import router as rag_router
from .features.rag.runtime import rag_runtime
from .features.skills.router import router as skill_router
from .features.skills.loader import load_bundled_skills
from .features.tasks.registry import task_registry
from .features.tasks.router import router as task_router
from .persistence.database import init_database
from .runtime.worker import worker
from .version import APP_VERSION

settings = get_settings()
logger = logging.getLogger("provenact.api")


def _error(message: str, status: int, code: str, request_id: str | None = None) -> JSONResponse:
    detail = {"code": code, "message": message}
    if request_id:
        detail["request_id"] = request_id
    return JSONResponse({"detail": detail}, status_code=status)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_database()
    load_bundled_skills()
    await task_registry.start()
    if settings.background_worker_enabled:
        await worker.start()
    if settings.rag_auto_start:
        rag_runtime.start_background()
    try:
        yield
    finally:
        await rag_runtime.stop()
        if settings.background_worker_enabled:
            await worker.stop()
        await task_registry.stop()


app = FastAPI(
    title=settings.app_name,
    version=APP_VERSION,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    message = exc.detail if isinstance(exc.detail, str) else exc.detail.get("message", "请求失败")
    code = exc.detail.get("code", f"http_{exc.status_code}") if isinstance(exc.detail, dict) else f"http_{exc.status_code}"
    return _error(message, exc.status_code, code, getattr(request.state, "request_id", None))


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, _exc: RequestValidationError):
    return _error("请求参数无效", 422, "validation_error", getattr(request.state, "request_id", None))


@app.exception_handler(Exception)
async def internal_error(request: Request, exc: Exception):
    request_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    logger.exception("Unhandled request error [%s]", request_id, exc_info=exc)
    return _error("服务器处理失败", 500, "internal_error", request_id)


@app.middleware("http")
async def security_middleware(request, call_next):
    request.state.request_id = uuid.uuid4().hex
    if settings.origin_token and not hmac.compare_digest(
        request.headers.get("X-Origin-Token", ""), settings.origin_token
    ):
        return _error("入口验证失败", 403, "invalid_origin", request.state.request_id)
    path = request.url.path
    public = path in {"/api/health", "/api/auth/login"} or not path.startswith("/api/")
    authenticated = None if public else authenticate_request(request)
    if not public and not authenticated:
        return _error("未登录", 401, "not_authenticated", request.state.request_id)
    if authenticated:
        auth_session, user = authenticated
        request.state.user = user
        password_paths = {"/api/auth/me", "/api/auth/change-password", "/api/auth/logout"}
        if user.must_change_password and path not in password_paths:
            return _error("password_change_required", 403, "password_change_required", request.state.request_id)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            csrf_cookie = request.cookies.get(CSRF_COOKIE, "")
            csrf_header = request.headers.get("X-CSRF-Token", "")
            valid_csrf = csrf_cookie and hmac.compare_digest(csrf_cookie, csrf_header)
            if not valid_csrf or not hmac.compare_digest(
                digest(csrf_cookie), auth_session.csrf_hash
            ):
                return _error("CSRF 校验失败", 403, "csrf_failed", request.state.request_id)
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            request_size = int(content_length)
        except ValueError:
            return _error("Content-Length 无效", 400, "invalid_content_length", request.state.request_id)
        if request_size > (settings.import_max_mb + 2) * 1024 * 1024:
            return _error("请求体过大", 413, "request_too_large", request.state.request_id)
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "font-src 'self' data:; "
        "connect-src 'self'; object-src 'self'; frame-ancestors 'none'; form-action 'self'; "
        "base-uri 'self'"
    )
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    if settings.public_https:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


app.include_router(auth_router, prefix=settings.api_prefix)
app.include_router(rag_router, prefix=settings.api_prefix)
app.include_router(chat_router, prefix=settings.api_prefix)
app.include_router(files_router, prefix=settings.api_prefix)
app.include_router(network_router, prefix=settings.api_prefix)
app.include_router(workspace_router, prefix=settings.api_prefix)
app.include_router(project_router, prefix=settings.api_prefix)
app.include_router(skill_router, prefix=settings.api_prefix)
app.include_router(task_router, prefix=settings.api_prefix)


frontend_dist = PROJECT_ROOT / "frontend" / "dist"
if frontend_dist.exists():
    assets = frontend_dist / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/{path:path}")
    def serve_frontend(path: str):
        if path.startswith(f"{settings.api_prefix.strip('/')}/"):
            raise HTTPException(404, "接口不存在")
        root = frontend_dist.resolve()
        requested = (root / path).resolve()
        if requested != root and root not in requested.parents:
            raise HTTPException(404, "页面不存在")
        return FileResponse(requested if requested.is_file() else frontend_dist / "index.html")
