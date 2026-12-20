"""Short, factual responses to standalone THION identity questions."""
import re

NAME = re.compile(r"(?:(?:너(?:는|의|의\s*이름은)?|넌|네\s*이름은|당신은|THION은|티온은)\s*)?(?:이름(?:이|은)?\s*(?:뭐야|뭔가요|뭐예요|무엇이야|무엇인가요)|누구야|누구세요|누구인가요|자기소개\s*해\s*줘)[?!. ]*", re.I)
BASE = re.compile(r"(?:(?:너(?:는|의)?|넌|THION(?:은|의)?|티온(?:은|의)?)\s*)?(?:기반\s*모델|실제\s*모델|어떤\s*모델)(?:이|은|을|로)?\s*(?:뭐야|뭐예요|무엇이야|무엇인가요|사용해|사용하나요|사용해요|기반이야)[?!. ]*", re.I)


def identity_reply(text, model):
    standalone = " ".join(text.split())
    if NAME.fullmatch(standalone):
        return "저는 thkim-lab에서 개발한 AI 서비스 THION(티온)입니다."
    if BASE.fullmatch(standalone):
        if model.base_model:
            return f"저는 THION(티온)이며, 선택한 {model.name}의 기반 모델은 {model.base_model}입니다."
        return f"저는 THION(티온)이며, 선택한 모델은 {model.name}입니다. 기반 모델명은 현재 설정에 공개되어 있지 않습니다."
    return None
