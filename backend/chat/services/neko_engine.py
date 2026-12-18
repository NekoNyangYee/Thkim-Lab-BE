"""NekoEngine02 document routing, validation and candidate selection."""
import json
import operator
import os
import re
from dataclasses import dataclass
from decimal import Decimal, localcontext

from .neko_examples import neutral, examples

POLICY = (
    "한국어 업무 문서 작성·편집 도우미다. 요청한 결과만 출력한다. "
    "사용자가 제공한 사실, 수치, 단위, 주체, 상태와 부정 조건을 정확히 보존한다. "
    "근거 없는 사실, 숫자, 날짜, 기간, 담당자와 실적을 추가하지 않는다. "
    "삭제·변경 지시는 지정한 범위만 반영하고 나머지 조건은 유지한다. "
    "미정·미확인·보류·제안 단계를 구분한다. 요청한 형식, 항목, 키 순서와 자료형을 지킨다."
)
RULES = {
    "general": "요청한 문서만 작성한다.",
    "report": "결과, 한계, 조사 방법을 구분한다. 주체와 행동 방향, 수치와 단위를 보존한다. 추정 원인을 확정하지 않는다.",
    "proposal": "배경, 위험 대응, 효과 평가를 구분한다. 기간·예산·일정은 원문에 있을 때만 쓰며 예상 효과와 확인된 실적을 구분한다.",
    "official": "수신처, 제목, 요청 목적과 회신 항목을 유지한다. 추가 조건을 만들지 않는다.",
    "correction": "잘못된 초안은 제거하고 정정된 사실만 출력한다. 미확인과 부정을 구분한다.",
    "deletion": "지정한 정보만 완전히 제거하고 다른 조건은 보존한다. 삭제 사실을 설명하지 않는다.",
    "migration": "준비, 검증, 원복을 구분한다. 원본을 보존하고 지정 항목을 대조한다. 불일치 시 전환을 중단하고 원본을 계속 사용한다. 임의 삭제·덮어쓰기를 금지한다.",
    "json": "JSON 객체 하나만 출력한다. 원문 스키마의 키 순서와 자료형을 유지한다. 문자열 식별번호, null, false를 구별한다.",
    "arithmetic": "요청한 사칙연산의 결과만 출력한다.",
}
CAPS = {"general": 512, "report": 640, "proposal": 768, "official": 512,
        "correction": 256, "deletion": 256, "migration": 768, "json": 256, "arithmetic": 256}
CAPS = {kind: max(1, int(os.getenv("NEKO_ENGINE_CAP_" + kind.upper(), cap))) for kind, cap in CAPS.items()}
CALC = re.compile(r"\s*(?:계산\s*[:：]?\s*)?(-?\d{1,18}(?:\.\d{1,12})?)\s*([-+*/×÷])\s*(-?\d{1,18}(?:\.\d{1,12})?)\s*=?\s*")
ROUTES = {
    "json": r"(?<![A-Za-z])json(?![A-Za-z])",
    "correction": r"초안.{0,60}(?:고쳐|고치|수정|정정)|정정|바로잡|잘못된|교정",
    "deletion": r"삭제해|삭제하(?!지\s*(?:않|말)|면\s*안)|삭제 요청|빼\s*줘|빼고|지워|지우고|제외해|제거해|제거하(?!지\s*(?:않|말)|면\s*안)",
    "migration": r"원복|이관|롤백|복구 절차|복사.{0,40}검증",
    "official": r"공문|협조 요청|회신.{0,20}요청",
    "proposal": r"제안서|도입안|기획안",
    "report": r"보고|조사|한계",
}
EXAMPLES = {"report": neutral["보고"], "proposal": neutral["제안"], "official": neutral["공문"],
            "migration": neutral["이관"], "deletion": examples["삭제"], "json": examples["JSON"],
            "correction": ("초안은 배송 완료라고 돼 있어. 실제 포장 중이고 출고일 미정. 정정해.",
                           "현재 포장 중이며 출고일은 미정입니다.")}
NUMBER = re.compile(r"(?<![\dA-Za-z])(?:\d+(?:,\d{3})*(?:\.\d+)?|[일이삼사오육칠팔구십한두세네]+(?=\s*(?:개월|주간)))\s*(?:개월|주|시간|분|초|일|년|%|건|명|대|회|권|개|장|원|곳|점|부|GB|MB|kg|km)?", re.I)
STATES = {"미정": r"미정|정해지지 않|미확정", "미확인": r"미확인|확인되지|알 수 없|미상|파악되지",
          "미상": r"미상|미확인|알 수 없|확인되지", "보류": r"보류", "제안 단계": r"제안|검토 중"}
PRICE = r"가격|요금|비용|금액|할인|무료|유료|입장료|참가비|관람료|\d+\s*[천만]?\s*원"
PRICE_DELETION = re.compile(r"(?:" + PRICE + r")[^.!?\n,;]{0,25}(?:" + ROUTES["deletion"] + r")")
QUOTED_DELETION = re.compile(r'["“「](.+?)["”」]\s*(?:만|을|를)?\s*(?:삭제|제거|제외|빼|지워)')


def route(text, mode=None):
    if CALC.fullmatch(text):
        return ("arithmetic",)
    kinds = tuple(kind for kind, pattern in ROUTES.items() if re.search(pattern, text, re.I | re.S))
    if mode == "JSON" and "json" not in kinds:
        kinds = ("json", *kinds)
    return kinds or ("general",)


def calculate(text):
    a, op, b = CALC.fullmatch(text).groups()
    if op in "/÷" and Decimal(b) == 0:
        return "0으로 나눌 수 없습니다."
    with localcontext() as context:
        context.prec = 65
        operation = {"+": operator.add, "-": operator.sub, "*": operator.mul, "×": operator.mul,
                     "/": operator.truediv, "÷": operator.truediv}[op]
        return format(operation(Decimal(a), Decimal(b)), "f")


def numbers(text):
    text = re.sub(r"(?m)^\s*(?:#+\s*)?\d+[.)]\s+", "", text)
    return {re.sub(r"[\s,]", "", match.group()) for match in NUMBER.finditer(text)}


def source_facts(text, kinds):
    # Correction requests often contain an explicitly separated erroneous draft.
    if "correction" in kinds:
        parts = re.split(r"(?:실제로는|실제(?:로|는)?\s*[:：]?\s+|정정된 사실\s*[:：]|실제 사실은)", text, maxsplit=1)
        if len(parts) == 2:
            text = parts[1]
    if "deletion" in kinds:
        if PRICE_DELETION.search(text):
            text = re.sub(r"[^.\n,;]*?(?:가격|요금|비용|금액|할인|무료|유료|\d+\s*[천만]?\s*원)[^.\n,;]*", "", text)
        target = QUOTED_DELETION.search(text)
        if target:
            text = text.replace(target[1], "")
    return text


def system_prompt(text, kinds, issues=()):
    facts = source_facts(text, kinds)
    constraints = [*sorted(numbers(facts)), *(state for state in STATES if state in facts)]
    system = POLICY + "\n" + "\n".join(RULES[kind] for kind in kinds)
    if constraints and "json" not in kinds:
        system += "\n원문에서 확인된 수치·상태 후보: " + ", ".join(constraints)
    if kinds[0] in EXAMPLES:
        question, answer = EXAMPLES[kinds[0]]
        system += "\n작성 예시 (사용자 원문과 무관):\n" + question + "\n" + answer
    if issues:
        system += "\n직전 검증 실패 사유: " + ", ".join(issue.message for issue in issues)
    return system


def cleanup(text, kinds):
    text = text.strip()
    if "json" in kinds:
        match = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n?```", text, re.S | re.I)
        if match:
            return match[1].strip()
        # A single valid object may be wrapped in an introductory or closing sentence.
        start = text.find("{")
        if start >= 0:
            try:
                obj, end = json.JSONDecoder(object_pairs_hook=unique_object, parse_constant=reject_constant).raw_decode(text[start:])
                if type(obj) is dict and "{" not in text[start + end:] and "}" not in text[start + end:]:
                    return text[start:start + end]
            except (ValueError, RecursionError):
                pass
        return text
    if "deletion" in kinds:
        text = re.sub(r"(?m)^\s*(?:요청하신|해당)\s*[^\n.]{0,50}(?:삭제|제외|제거)했습니다[.!]?\s*$", "", text).strip()
    return text.replace("복복된 복사본", "복사본")


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def reject_constant(value):
    raise ValueError("non-JSON constant")


def parse_json(text):
    return json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)


JSON_TYPES = {"string": (str,), "boolean": (bool,), "null": (type(None),), "integer": (int,),
              "number": (int, float), "object": (dict,), "array": (list,)}


def matches_schema(value, schema):
    declared = schema.get("type")
    if declared:
        declared = [declared] if isinstance(declared, str) else declared
        if type(value) not in tuple(kind for name in declared for kind in JSON_TYPES.get(name, ())):
            return False
    if "const" in schema and (type(value) is not type(schema["const"]) or value != schema["const"]):
        return False
    if isinstance(value, dict) and "properties" in schema:
        properties = schema["properties"]
        # The engine contract requires the explicitly listed keys and their order.
        return list(value) == list(properties) and all(matches_schema(value[key], spec) for key, spec in properties.items())
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        return all(matches_schema(item, schema["items"]) for item in value)
    return True


def json_valid(text, request):
    obj = parse_json(text)
    if type(obj) is not dict:
        return False
    for key, value in obj.items():
        assignment = re.search(r'(?<!\w)["`]?' + re.escape(key) + r'["`]?\s*[:=]\s*(null|false|true|"[^"]*"|-?\d+(?:\.\d+)?)', request)
        if assignment:
            expected = json.loads(assignment[1])
            if type(value) is not type(expected) or value != expected:
                return False
    # Explicit JSON object/schema takes precedence over prose key declarations.
    decoder = json.JSONDecoder(object_pairs_hook=unique_object, parse_constant=reject_constant)
    for match in re.finditer(r"\{", request):
        try:
            schema, _ = decoder.raw_decode(request[match.start():])
        except ValueError:
            continue
        if not isinstance(schema, dict) or not schema:
            continue
        if "properties" in schema and isinstance(schema["properties"], dict):
            return matches_schema(obj, schema)
        return list(obj) == list(schema) and all(type(obj[key]) is type(value) for key, value in schema.items())
    plain = request.replace("`", "").replace('"', "")
    keys = re.search(r"\b([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)+)\s*순서", plain)
    if keys and list(obj) != [key.strip() for key in keys[1].split(",")]:
        return False
    if keys:
        type_words = re.findall(r"문자열|불리언|부울|정수|숫자|null|boolean|string|integer|number", plain[keys.end():], re.I)
        types = {"문자열": str, "string": str, "불리언": bool, "부울": bool, "boolean": bool,
                 "정수": int, "integer": int, "숫자": (int, float), "number": (int, float), "null": type(None)}
        if len(type_words) == len(obj):
            for value, word in zip(obj.values(), type_words):
                expected = types[word.lower()]
                if type(value) not in (expected if isinstance(expected, tuple) else (expected,)):
                    return False
    return True


@dataclass(frozen=True)
class Issue:
    code: str
    message: str
    priority: int


def validate(request, kinds, text, truncated=False):
    issues = []
    def flag(code, message, priority):
        issues.append(Issue(code, message, priority))

    if not text.strip():
        flag("empty", "빈 응답", 3)
    if truncated:
        flag("length", "출력 상한 도달, 끝까지 완성", 3)
    if "json" in kinds:
        try:
            valid = json_valid(text, request)
        except (ValueError, RecursionError, TypeError, AttributeError):
            valid = False
        if not valid:
            flag("json_schema", "JSON 문법, 키 순서 및 자료형 확인", 3)
        return issues
    facts = source_facts(request, kinds)
    original, generated = numbers(facts), numbers(text)
    if original - generated:
        flag("missing_number", "원문 수치와 단위 보존", 0)
    if generated - original:
        flag("invented_number", "근거 없는 수치 또는 기간 제거", 1)
    for state, pattern in STATES.items():
        if state in facts and not re.search(pattern, text):
            flag("missing_state", "원문의 미확정 상태 유지", 0)
    if "deletion" in kinds:
        if PRICE_DELETION.search(request) and re.search(PRICE, text):
            flag("deletion_scope", "가격 및 할인 삭제 범위 준수", 2)
        if re.search(r"삭제했|제외했|제거했|삭제하였습니다", text):
            flag("deletion_explanation", "삭제 사실 설명 생략", 4)
        target = QUOTED_DELETION.search(request)
        if target and target[1] in text:
            flag("deletion_target", "지정된 삭제 대상 제거", 2)
    if "migration" in kinds:
        if not re.search(r"원본.{0,30}(?:보존|유지|계속 사용|그대로)", text):
            flag("source_preservation", "원본 보존 명시", 0)
        if not re.search(r"(?:전환|작업).{0,15}(?:중단|중지|멈추)", text) or not re.search(r"원본.{0,20}(?:계속|다시)\s*(?:사용|쓴)|원본.{0,10}복귀", text):
            flag("rollback", "실패 시 전환 중단 및 원본 계속 사용", 2)
        if re.search(r"삭제(?:한다|합니다|하고|하세요)|덮어씁|보존하지 않|유지하지 않", text):
            flag("destructive", "임의 삭제·덮어쓰기 및 보존 거부 금지", 2)
        for item in ("파일명", "건수", "바코드", "길이", "재생 시간", "식별자"):
            if item in request and item not in text:
                flag("verification", "지정 검증 항목 유지", 0)
    if "report" in kinds and "빌려주" in request and not re.search(r"빌려주|빌려준|대여해\s*주", text):
        flag("direction", "대여 주체 및 방향 유지", 0)
    if "proposal" in kinds and re.search(r"제안 단계|검토 중|시행 전|미정", facts):
        if re.search(r"성과를 달성했|효과를 입증했|시행을 완료했|확정되었", text):
            flag("invented_result", "제안 단계와 실제 성과 구분", 1)
    if "correction" in kinds and re.search(r"미확인|미상|모른", request) and re.search(r"거짓|사실이 아|사실과 다", text):
        flag("certainty", "미확인 상태를 거짓으로 단정하지 않기", 2)
    for condition in ("이상", "이하", "미만", "초과", "필수", "금지", "취소"):
        if condition in facts and condition not in text:
            flag("condition", "원문의 필수 조건 및 경계 유지", 2)
    sentences = [sentence.strip() for sentence in re.split(r"[.。\n]", text) if len(sentence.strip()) > 16]
    if len(sentences) != len(set(sentences)):
        flag("repetition", "문장 중복 제거", 5)
    return issues


def risk(issues):
    return tuple(sum(issue.priority == priority for issue in issues) for priority in range(6))
