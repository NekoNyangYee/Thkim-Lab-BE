import asyncio
import time

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.responses import JSONResponse

from ..repositories import accounts
from ..repositories import chats as chat_repository
from ..settings import COOKIE, DAILY_REQUESTS, SECURE_COOKIE, SESSION_SECONDS, USER_MAX_TOKENS
from .dependencies import require_origin
from .schemas import Login

router = APIRouter()
login_slots = asyncio.Semaphore(2)
login_attempts = {}


@router.post("/api/login")
async def login(data: Login, request: Request, response: Response):
    require_origin(request)
    # Uvicorn trusts forwarding headers only from the local Funnel proxy.
    client_ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    for address, (expiry, _) in list(login_attempts.items()):
        if expiry <= now:
            del login_attempts[address]
    expiry, attempts = login_attempts.get(client_ip, (now + 60, 0))
    if attempts >= 10 or login_slots.locked():
        raise HTTPException(429, "잠시 후 다시 로그인해 주세요.")
    login_attempts[client_ip] = (expiry, attempts + 1)
    async with login_slots:
        token = await asyncio.to_thread(accounts.login, data.username.strip().lower(), data.password)
    if token is None:
        raise HTTPException(401, "아이디나 비밀번호를 확인해 주세요.")
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        secure=SECURE_COOKIE, samesite="strict", path="/api")
    return {"ok": True}


@router.post("/api/logout")
def logout(request: Request, response: Response):
    require_origin(request)
    accounts.logout(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/api", secure=SECURE_COOKIE, httponly=True, samesite="strict")
    return {"ok": True}


@router.get("/api/me")
def me(request: Request):
    account = accounts.session_account(request.cookies.get(COOKIE))
    if account is None:
        response = JSONResponse({"detail": "로그인이 필요해요."}, status_code=401)
        if request.cookies.get(COOKIE):
            response.delete_cookie(COOKIE, path="/api", secure=SECURE_COOKIE, httponly=True, samesite="strict")
        return response
    user = account["role"] == "user"
    return {
        "username": account["username"],
        "role": account["role"],
        "daily_limit": DAILY_REQUESTS if user else None,
        "used": chat_repository.used_today(account["id"]) if user else None,
        "max_output_tokens": USER_MAX_TOKENS if user else None,
    }
