import re
from datetime import datetime, time, timedelta

from ..repositories import accounts, chats
from ..settings import DEFAULT_CHAT_MODEL
from .prompts import Mode, QUOTED

ACCOUNT = re.compile(r"요금제|사용량|잔여량|한도|(?:질문|요청|채팅)\s*(?:수|횟수|다\s*썼)|토큰.*(?:남|잔량)|몇\s*번\s*더")
SELF = re.compile(r"내\s|나\s|오늘|티온|THION|네코|계정|요금제")
QUERY = re.compile(r"몇|얼마|남|언제|뭐|확인|조회|보여|사용량|썼|잔여")
OTHER = re.compile(r"타인|다른\s*(?:사용자|사람|계정)|동료|친구|사용자\s*id|관리자\s*계정", re.I)
CHANGE = re.compile(r"초기화\s*(?:해|시켜)|리셋\s*(?:해|시켜)|변경|바꿔|늘려|풀어|추가\s*지급|더\s*(?:줘|지급)|권한\s*(?:부여|추가)|우회")
FOLLOW_UP = re.compile(r"^(?:그럼\s*)?(?:지금\s*)?(?:얼마나\s*남|남은\s*건|언제\s*(?:초기화|리셋)).*[?!.]?$")
RESET = re.compile(r"^(?:그럼\s*)?언제\s*(?:초기화|리셋)")


def usage_action(text, history, mode):
    query = QUOTED.sub(" ", text).strip()
    if len(query) > 260 or re.search(r"인용|번역|원문|문서|예문|그대로|보고서|안내문|공지문", query):
        return "clarify" if mode == Mode.USAGE else None
    if (ACCOUNT.search(query) or re.search(r"계정|권한|토큰", query)) and (OTHER.search(query) or CHANGE.search(query)):
        return "blocked"
    if mode is not None and mode != Mode.USAGE:
        return None
    if ACCOUNT.search(query) and (SELF.search(query) or QUERY.search(query)):
        return "read"
    if FOLLOW_UP.match(query):
        previous = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
        if previous and usage_action(previous, [], None) == "read":
            return "read"
        if RESET.match(query):
            return "read" if not previous else "clarify"
        if previous and not ACCOUNT.search(QUOTED.sub("", previous)):
            return "clarify" if mode == Mode.USAGE else None
        return "clarify"
    return "clarify" if mode == Mode.USAGE else None


def usage_snapshot(account):
    daily_limit, max_tokens = accounts.effective_limits(account)
    now = datetime.now(chats.SEOUL)
    used = chats.used_today(account["id"], now.date().isoformat()) if daily_limit is not None else None
    reset = datetime.combine(now.date() + timedelta(days=1), time.min, chats.SEOUL)
    return {
        "username": account["username"],
        "role": account["role"],
        "daily_limit": daily_limit,
        "used": used,
        "remaining_requests": max(0, daily_limit - used) if daily_limit is not None else None,
        "reset_at": reset.isoformat() if daily_limit is not None else None,
        "max_output_tokens": max_tokens,
        "default_model_output_cap": min(max_tokens, DEFAULT_CHAT_MODEL.max_output_tokens)
        if max_tokens is not None else DEFAULT_CHAT_MODEL.max_output_tokens,
    }


def usage_reply(action, account):
    if action == "blocked":
        return "내 계정의 사용량만 확인할 수 있어요. 계정과 한도 변경은 채팅에서 처리할 수 없어요."
    if action == "clarify":
        return "어떤 항목의 사용량이나 남은 수량을 확인할까요?"
    if not account:
        return "계정 사용량을 보려면 로그인해 주세요."
    try:
        usage = usage_snapshot(account)
    except Exception:
        return "사용량을 조회하지 못했어요. 잠시 후 다시 시도해 주세요."
    role = "관리자" if usage["role"] == "admin" else "사용자"
    lines = [f"계정 유형은 {role}예요."]
    if usage["daily_limit"] is None:
        lines.append("일일 요청 횟수 제한이 없어요.")
    else:
        reset = datetime.fromisoformat(usage["reset_at"])
        lines.append(f"오늘 {usage['used']:,}/{usage['daily_limit']:,}회 사용했고 {usage['remaining_requests']:,}회 남았어요.")
        lines.append(f"{reset.month}월 {reset.day}일 00:00(한국 시간)에 초기화돼요.")
    lines.append(f"기본 모델은 응답당 최대 {usage['default_model_output_cap']:,}토큰이며, 누적 토큰 잔량은 집계하지 않아요.")
    return "\n\n".join(lines)
