from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from pymysql.err import IntegrityError

from ..repositories import accounts, admin
from ..settings import (
    DAILY_REQUESTS,
    GUEST_GLOBAL_HOURLY_REQUESTS,
    GUEST_HOURLY_REQUESTS,
    GUEST_MAX_TOKENS,
    USER_MAX_TOKENS,
)
from .dependencies import require_account, require_origin


def require_admin(request: Request, response: Response):
    if require_account(request)["role"] != "admin":
        raise HTTPException(403, "관리자만 사용할 수 있어요.")
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
write_dependencies = [Depends(require_origin)]


class CreateUser(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(pattern=accounts.USERNAME_PATTERN, min_length=2, max_length=40)


class AccountUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(default=True, strict=True)
    daily_request_limit: int | None = Field(default=None, ge=1, le=10_000, strict=True)
    output_token_limit: int | None = Field(default=None, ge=1, le=32_768, strict=True)


@router.get("/accounts")
def list_accounts(q: str = Query("", max_length=40), limit: int | None = Query(None, ge=1, le=100),
                  offset: int = Query(0, ge=0)):
    rows, total, day = admin.list_accounts(q.strip().lower(), limit, offset)
    return {"accounts": rows, "total": total, "limit": limit, "offset": offset, "day": day}


@router.get("/limits")
def limits():
    return {
        "user": {"daily_limit": DAILY_REQUESTS, "max_output_tokens": USER_MAX_TOKENS, "timezone": "Asia/Seoul"},
        "guest": {
            "hourly_limit": GUEST_HOURLY_REQUESTS,
            "global_hourly_limit": GUEST_GLOBAL_HOURLY_REQUESTS,
            "max_output_tokens": GUEST_MAX_TOKENS,
        },
    }


@router.post("/accounts", status_code=201, dependencies=write_dependencies)
def create_user(data: CreateUser):
    try:
        password = accounts.issue_account(data.username, "user")
    except IntegrityError as error:
        if error.args[0] != 1062:
            raise
        raise HTTPException(409, "이미 사용 중인 아이디예요.") from error
    return {"username": data.username, "role": "user", "password": password}


@router.patch("/accounts/{account_id}", dependencies=write_dependencies)
def update_account(account_id: int, data: AccountUpdate):
    changes = data.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "변경할 항목을 입력해 주세요.")
    try:
        admin.update_account(account_id, changes)
    except LookupError as error:
        raise HTTPException(404, "계정을 찾을 수 없어요.") from error
    except PermissionError as error:
        raise HTTPException(403, "관리자 계정은 이 기능으로 변경할 수 없어요.") from error
    return {"ok": True}


@router.post("/accounts/{account_id}/revoke-sessions", dependencies=write_dependencies)
def revoke_sessions(account_id: int):
    try:
        revoked = admin.revoke_sessions(account_id)
    except LookupError as error:
        raise HTTPException(404, "계정을 찾을 수 없어요.") from error
    except PermissionError as error:
        raise HTTPException(403, "관리자 계정은 이 기능으로 변경할 수 없어요.") from error
    return {"ok": True, "revoked_sessions": revoked}
