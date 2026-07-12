from __future__ import annotations

from contextlib import asynccontextmanager
import hmac

from fastapi import FastAPI
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .features.rag.router import router
from .features.agent.router import router as agent_router
from .features.auth import CSRF_COOKIE, authenticate_request, digest, router as auth_router
from .config import PROJECT_ROOT, get_settings
from .database import init_database
from .jobs import worker


settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_database()
    await worker.start()
    yield
    await worker.stop()


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)


@app.middleware("http")
async def security_middleware(request, call_next):
    path = request.url.path
    public = path in {"/api/health", "/api/auth/login"} or not path.startswith("/api/")
    authenticated = None if public else authenticate_request(request)
    if not public and not authenticated:
        return JSONResponse({"detail": "未登录"}, status_code=401)
    if authenticated:
        auth_session, user = authenticated
        request.state.user = user
        password_paths = {"/api/auth/me", "/api/auth/change-password", "/api/auth/logout"}
        if user.must_change_password and path not in password_paths:
            return JSONResponse({"detail": "password_change_required"}, status_code=403)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            csrf_cookie = request.cookies.get(CSRF_COOKIE, "")
            csrf_header = request.headers.get("X-CSRF-Token", "")
            valid_csrf = csrf_cookie and hmac.compare_digest(csrf_cookie, csrf_header)
            if not valid_csrf or not hmac.compare_digest(
                digest(csrf_cookie), auth_session.csrf_hash
            ):
                return JSONResponse({"detail": "CSRF 校验失败"}, status_code=403)
    content_length = request.headers.get("content-length")
    if content_length and int(content_length) > (settings.max_upload_mb + 2) * 1024 * 1024:
        return JSONResponse({"detail": "请求体过大"}, status_code=413)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; object-src 'self'; frame-ancestors 'none'; form-action 'self'; "
        "base-uri 'self'"
    )
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    if settings.public_https:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


app.include_router(auth_router, prefix=settings.api_prefix)
app.include_router(router, prefix=settings.api_prefix)
app.include_router(agent_router, prefix=settings.api_prefix)


frontend_dist = PROJECT_ROOT / "frontend" / "dist"
if frontend_dist.exists():
    assets = frontend_dist / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/{path:path}")
    def serve_frontend(path: str):
        requested = frontend_dist / path
        return FileResponse(requested if requested.is_file() else frontend_dist / "index.html")
