from fastapi import HTTPException
from starlette.requests import HTTPConnection

from ..repositories import accounts
from ..services.generation import GenerationManager
from ..settings import COOKIE, ORIGINS


def require_account(request: HTTPConnection):
    account = accounts.session_account(request.cookies.get(COOKIE))
    if account is None:
        raise HTTPException(401, "로그인이 필요해요.")
    return account


def require_origin(request: HTTPConnection):
    if request.headers.get("origin") not in ORIGINS:
        raise HTTPException(403, "허용되지 않은 요청이에요.")


def get_generations(request: HTTPConnection) -> GenerationManager:
    return request.app.state.generations
