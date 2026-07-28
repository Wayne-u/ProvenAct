from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import subprocess
from datetime import timedelta, timezone

from fastapi import APIRouter, HTTPException, Request, Response
from pwdlib import PasswordHash
from sqlalchemy import delete, func, select

from ...core.config import get_settings
from ...persistence.database import SessionLocal
from ...persistence.models import AuthSession, LoginAttempt, User, utcnow
from .schemas import AuthUserRead, ChangePasswordRequest, LoginRequest

settings = get_settings()
router = APIRouter(prefix="/auth", tags=["auth"])
password_hash = PasswordHash.recommended()
logger = logging.getLogger("local_rag.auth")
SESSION_COOKIE = "rag_session"
CSRF_COOKIE = "rag_csrf"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def bootstrap_admin() -> None:
    with SessionLocal() as session:
        existing = session.scalar(select(User).limit(1))
        if existing:
            if not existing.must_change_password:
                _remove_initial_credentials()
            return
        password = secrets.token_urlsafe(18)
        session.add(
            User(
                username="admin",
                password_hash=password_hash.hash(password),
                is_admin=True,
                must_change_password=True,
            )
        )
        session.commit()
    credential_file = settings.data_dir / "initial-admin.txt"
    credential_file.write_text(f"username=admin\npassword={password}\n", encoding="utf-8")
    if os.name == "nt":
        identity = subprocess.check_output(["whoami"], text=True).strip()
        subprocess.run(
            [
                "icacls",
                str(credential_file),
                "/inheritance:r",
                "/grant:r",
                f"{identity}:(M)",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        os.chmod(credential_file, 0o600)


def _remove_initial_credentials() -> None:
    try:
        (settings.data_dir / "initial-admin.txt").unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Unable to remove obsolete initial administrator credentials: %s", exc)


def _session_from_request(request: Request) -> tuple[AuthSession, User] | None:
    raw = request.cookies.get(SESSION_COOKIE)
    if not raw:
        return None
    with SessionLocal() as session:
        auth_session = session.scalar(
            select(AuthSession).where(AuthSession.token_hash == digest(raw))
        )
        if not auth_session:
            return None
        expires_at = auth_session.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= utcnow():
            session.delete(auth_session)
            session.commit()
            return None
        user = session.get(User, auth_session.user_id)
        if not user:
            return None
        session.expunge(auth_session)
        session.expunge(user)
        return auth_session, user


def authenticate_request(request: Request) -> tuple[AuthSession, User] | None:
    return _session_from_request(request)


def _set_cookies(response: Response, token: str, csrf: str) -> None:
    max_age = settings.auth_session_hours * 3600
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="strict",
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        max_age=max_age,
        httponly=False,
        secure=settings.secure_cookies,
        samesite="strict",
        path="/",
    )


@router.post("/login", response_model=AuthUserRead)
def login(body: LoginRequest, request: Request, response: Response):
    key = digest(
        f"{request.client.host if request.client else 'unknown'}:{body.username.lower()}"
    )
    cutoff = utcnow() - timedelta(minutes=15)
    with SessionLocal() as session:
        session.execute(delete(LoginAttempt).where(LoginAttempt.attempted_at < cutoff))
        session.execute(delete(AuthSession).where(AuthSession.expires_at <= utcnow()))
        failures = session.scalar(
            select(func.count(LoginAttempt.id)).where(LoginAttempt.key_hash == key)
        )
        if failures and failures >= 5:
            session.commit()
            raise HTTPException(429, "登录尝试过多，请 15 分钟后再试")
        user = session.scalar(select(User).where(User.username == body.username))
        valid = bool(user and password_hash.verify(body.password, user.password_hash))
        if not valid:
            session.add(LoginAttempt(key_hash=key))
            session.commit()
            raise HTTPException(401, "用户名或密码错误")
        session.execute(delete(LoginAttempt).where(LoginAttempt.key_hash == key))
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        session.add(
            AuthSession(
                user_id=user.id,
                token_hash=digest(token),
                csrf_hash=digest(csrf),
                expires_at=utcnow() + timedelta(hours=settings.auth_session_hours),
            )
        )
        session.commit()
        result = AuthUserRead.model_validate(user, from_attributes=True)
    _set_cookies(response, token, csrf)
    return result


@router.get("/me", response_model=AuthUserRead)
def me(request: Request):
    authenticated = _session_from_request(request)
    if not authenticated:
        raise HTTPException(401, "未登录")
    return authenticated[1]


@router.post("/change-password", response_model=AuthUserRead)
def change_password(body: ChangePasswordRequest, request: Request):
    authenticated = _session_from_request(request)
    if not authenticated:
        raise HTTPException(401, "未登录")
    auth_session, current_user = authenticated
    with SessionLocal() as session:
        user = session.get(User, current_user.id)
        if not user or not password_hash.verify(body.current_password, user.password_hash):
            raise HTTPException(400, "当前密码错误")
        if hmac.compare_digest(body.current_password, body.new_password):
            raise HTTPException(400, "新密码不能与当前密码相同")
        user.password_hash = password_hash.hash(body.new_password)
        user.must_change_password = False
        session.execute(
            delete(AuthSession).where(
                AuthSession.user_id == user.id, AuthSession.id != auth_session.id
            )
        )
        session.commit()
        result = AuthUserRead.model_validate(user, from_attributes=True)
    _remove_initial_credentials()
    return result


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response):
    raw = request.cookies.get(SESSION_COOKIE)
    if raw:
        with SessionLocal() as session:
            session.execute(delete(AuthSession).where(AuthSession.token_hash == digest(raw)))
            session.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
