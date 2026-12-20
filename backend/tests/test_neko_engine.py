import asyncio
import json
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from chat import settings
from chat.api import socket
from chat.integrations import docs, llm
from chat.main import create_app
from chat.services import neko_engine as engine
from chat.services.generation import GenerationManager
from chat.services.prompts import Mode, classify, output_budget, request_output_budget
from chat.core.model_registry import LUMEN, QUILL, QUILL_RAW, QUILL_LEGACY, canonical_model_id
from chat.core.model_router import resolve, ModelUnavailable
from chat.core.identity import identity_reply


class RulesTest(unittest.TestCase):
    def test_dynamic_output_caps(self):
        cases = {"일반적인 질문에 답해 줘": 512, "문장 교정해": 512, "JSON 객체로 작성해": 768,
                 "보고서 작성": 1024, "제안서 작성": 1536, "자료 이관 절차 작성": 1536,
                 "장문 제안서를 작성해": 2048, "보고서를 3000자 이상 작성해": 2048}
        for question, expected in cases.items():
            self.assertEqual(output_budget(classify(question), question), expected, question)
        history = [{"role": "user", "content": "장문 제안서를 작성해"}, {"role": "assistant", "content": "이전 답변"}]
        self.assertEqual(output_budget(Mode.DOCUMENT, "계속해 줘", history), 2048)
        model = settings.ChatModel(id="neko-4b", name="Neko", base_url="http://general.test/v1", upstream_model="neko-4b")
        messages = [{"role": "user", "content": "장문 제안서 작성"}]
        self.assertEqual(request_output_budget(model, messages, Mode.DOCUMENT, 768), 768)
        self.assertEqual(request_output_budget(model, messages, Mode.DOCUMENT, 384), 384)
        self.assertEqual(request_output_budget(model, messages, Mode.DOCUMENT, None), 2048)
        self.assertEqual(request_output_budget(model, [{"role": "user", "content": "보고서를 200토큰 이내로 작성해"}], Mode.DOCUMENT, None), 200)
        self.assertGreater(llm.request_timeout_seconds(model, messages, Mode.DOCUMENT, None), 600)

    def test_compact_prompt_preserves_document_constraints(self):
        for question, kind in [("실제 포장 중이고 출고일 미정. 정정해.", "correction"),
                               ("가격 5,000원. 예약 필수. 가격만 삭제해.", "deletion"),
                               ("id, active 순서로 JSON 객체 작성", "json")]:
            compact = engine.system_prompt(question, (kind,))
            full = engine.system_prompt(question, (kind,), compact=False)
            self.assertNotIn("작성 예시", compact)
            self.assertIn("작성 예시", full)
            self.assertLess(len(compact), len(full))
        self.assertIn("작성 예시", engine.system_prompt("보고서 상세 작성", ("report",)))

    def test_short_request_uses_fact_preserving_prompt_without_changing_document_examples(self):
        request = "장비 30대 도입은 검토 중이며 예산은 미정이야. 한 문장으로 정리해."
        full = engine.system_prompt(request, ("general",))
        short = engine.system_prompt(request, ("general",), short_requested=True)
        self.assertLess(len(short), len(full))
        for term in ("30대", "미정", "검토", "필수", "부정", "문장 수"):
            self.assertIn(term, short)
        self.assertEqual(engine.system_prompt(request, ("general",), compact=False, short_requested=True), full)
        for question, kind in [("결과와 한계를 포함한 보고서 작성", "report"),
                               ("배경, 위험 대응, 효과 평가를 포함한 제안서 작성", "proposal"),
                               ("자료 이관 절차 작성", "migration")]:
            policy = engine.system_prompt(question, (kind,))
            self.assertIn("작성 예시", policy)
            self.assertIn("필수 내용은 충분히", policy)

    def test_routes(self):
        cases = {"보고서 작성": "report", "제안서 작성": "proposal", "공문 작성": "official",
                 "초안을 정정해": "correction", "가격을 삭제해": "deletion", "자료 이관 및 원복": "migration",
                 "JSON으로 출력": "json", "2 × 3": "arithmetic", "안내문 작성": "general"}
        for question, kind in cases.items():
            self.assertEqual(engine.route(question)[0], kind)
        self.assertEqual(engine.route("보고서의 가격을 삭제해 JSON으로 출력"), ("json", "deletion", "report"))
        self.assertEqual(engine.calculate("2 × 3"), "6")

    def test_engine032_document_profiles(self):
        for question, kind in (("결과와 한계를 포함한 보고서를 작성해", "report"),
                               ("장비 도입 제안서를 작성해", "proposal"),
                               ("자료 이관 절차를 작성해", "migration")):
            self.assertTrue(engine.document02_path((kind,), classify(question)))
            policy = engine.system_prompt(question, (kind,), document02=True)
            self.assertTrue(policy.startswith(engine.DOCUMENT02_POLICY))
            self.assertIn("작성 예시", policy)
        self.assertFalse(engine.document02_path(("report",), Mode.EDIT))
        self.assertFalse(engine.document02_path(("json", "report"), Mode.JSON))
        self.assertFalse(engine.document02_path(("general",), Mode.SHORT))

    def test_scoped_states_and_unrelated_price(self):
        proposal = "장비 도입 검토 중. 예산 미정. 제안서 작성."
        wrong = "장비 도입 검토 중. 일정 미정."
        codes = [issue.code for issue in engine.validate(proposal, ("proposal",), wrong)]
        self.assertIn("missing_scoped_state", codes)
        self.assertIn("invented_schedule_state", codes)
        answer = "장비 도입 검토 중. 예산 및 시행 일정은 미정입니다."
        self.assertEqual(engine.cleanup(answer, ("proposal",), proposal), "장비 도입 검토 중. 예산은 미정입니다.")
        self.assertEqual(engine.cleanup(answer, ("proposal",), proposal + " 시행 일정 미정."), answer)
        report = "반품 원인 미확인. 보고서 작성."
        self.assertIn("missing_scoped_state", [i.code for i in engine.validate(report, ("report",), "조사 상태 미확인.")])
        self.assertFalse(engine.validate(report, ("report",), "원인은 아직 확인되지 않았습니다."))
        answer = "원인은 아직 확인되지 않았습니다.\n※ 조사 상태: 현재 확인되지 않음. 이후 추가 조사 필요."
        self.assertEqual(engine.cleanup(answer, ("report",), report), "원인은 아직 확인되지 않았습니다.")
        self.assertEqual(engine.cleanup(answer, ("report",), report + " 조사 상태: 미확인."), answer)
        answer = "원인 미확인입니다. 원인 조사가 진행 중이며, 추가 정보 없이 정확한 원인을 파악하기 어렵습니다."
        self.assertEqual(engine.cleanup(answer, ("report",), report), "원인 미확인입니다. 추가 정보 없이 정확한 원인을 파악하기 어렵습니다.")
        self.assertEqual(engine.cleanup(answer, ("report",), report + " 원인 조사가 진행 중이다."), answer)
        report = "원인 미확인. 조사는 완료되지 않았다. 보고서 작성."
        self.assertFalse(engine.validate(report, ("report",), "원인 미확인. 조사는 미완료 상태입니다."))
        self.assertIn("invented_investigation_status", [i.code for i in engine.validate(report, ("report",), "원인 미확인. 조사는 완료되었습니다.")])
        report = "인수인계 점검 결과 18개 중 2개 누락. 원인 미확인. 결과와 한계를 포함한 보고서 작성."
        answer = "결과: 18개 중 2개 누락. 한계: 원인 미확인. 현재까지 조사된 정보에 따르면 관리 부재가 가능성이 있습니다. 원인을 재조명할 계획입니다."
        codes = [i.code for i in engine.validate(report, ("report",), answer)]
        self.assertIn("invented_cause", codes)
        self.assertIn("invented_investigation_status", codes)
        answer = "결과: 18개 중 2개 누락. 한계: 원인은 현재까지 확인되지 않았고, 추가적인 조사나 내부 기록 검토를 통해 정확한 원인을 파악하기 어렵습니다. 이후에 관련 부서와 협의를 통해 원인을 재조사할 예정입니다."
        cleaned = engine.cleanup(answer, ("report",), report)
        self.assertEqual(cleaned, "결과: 18개 중 2개 누락. 한계: 원인은 현재까지 확인되지 않았습니다.")
        self.assertFalse(engine.validate(report, ("report",), cleaned))
        deletion = "참가비 5,000원. 지원금 30만원. 사전 신청 필수. 가격만 빼고 작성해."
        self.assertFalse(engine.validate(deletion, ("deletion",), "지원금 30만원. 사전 신청 필수."))
        self.assertTrue(engine.validate(deletion, ("deletion",), "사전 신청 필수."))
        correction = "초안은 검사 합격이라고 적혀 있다. 실제 검사 결과 미확정이며 재검사는 2월 12일이다. 두 문장 이내로 정정해."
        answer = "초안은 검사 합격이라고 적혀 있지만, 실제 검사 결과는 미확정이며 재검사는 2월 12일이다."
        self.assertEqual(engine.cleanup(answer, ("correction",), correction), "실제 검사 결과는 미확정이며 재검사는 2월 12일이다.")
        self.assertEqual(engine.cleanup(answer, ("correction",), correction + " 초안과 비교해."), answer)

    def test_numbers_and_proposal(self):
        question = "접수 24건 중 5건 반품. 사유 미확인. 보고서 작성"
        prompt_text = engine.system_prompt(question, ("report",))
        self.assertIn("24건", prompt_text)
        self.assertNotIn("17건", prompt_text)
        self.assertNotIn("4건을 다시", prompt_text)
        self.assertFalse(engine.validate(question, ("report",), "24건 중 5건 반품. 사유 미확인."))
        self.assertTrue(engine.validate(question, ("report",), "24건 중 5명 반품. 사유 미확인."))
        self.assertTrue(engine.validate("제안서 작성", ("proposal",), "1개월 운영한다."))
        self.assertFalse(engine.validate("4주간 유지하는 제안서", ("proposal",), "4주간 유지한다."))
        self.assertFalse(engine.validate("접수 24건을 기록했다. 보고서를 3000자 이상 작성해.",
                                         ("report",), "접수된 건수는 24건입니다."))
        self.assertTrue(engine.validate("규정은 3000자 이상 작성 필수. 보고서 작성해.",
                                        ("report",), "규정은 작성 필수입니다."))
        self.assertTrue(engine.validate("토요일 14시 진행. 공지문 작성", ("general",), "토요일 14 진행."))
        self.assertIn("boundary", [issue.code for issue in engine.validate("장비 30대 이상, 예산 50만원 이하. 보고해.",
                                                                            ("report",), "장비 30대 이하, 예산 50만원 이상.")])
        self.assertIn("missing_section", [issue.code for issue in engine.validate(
            "배경, 위험 대응, 효과 평가를 포함한 제안서 작성", ("proposal",), "배경을 설명합니다.")])

    def test_json(self):
        request = 'id, active, owner 순서로 문자열, 불리언, null JSON. id: "0031", active: false, owner: null'
        self.assertFalse(engine.validate(request, ("json",), '{"id":"0031","active":false,"owner":null}'))
        self.assertTrue(engine.validate(request, ("json",), '{"id":31,"active":false,"owner":null}'))
        self.assertTrue(engine.validate(request, ("json",), '{"id":"0031","active":0,"owner":null}'))
        self.assertTrue(engine.validate(request, ("json",), '{"id":"0031","active":false,"owner":"unknown"}'))
        reordered = engine.cleanup('```json\n{"owner":null,"active":false,"id":"0031"}\n```', ("json",), request)
        self.assertEqual(list(json.loads(reordered)), ["id", "active", "owner"])
        self.assertFalse(engine.validate(request, ("json",), reordered))
        wrong = engine.cleanup('{"owner":null,"active":0,"id":"0031"}', ("json",), request)
        self.assertTrue(engine.validate(request, ("json",), wrong))
        self.assertTrue(engine.validate(request, ("json",), '{"id":"0031","active":false,"owner":null,"owner":null}'))
        self.assertFalse(engine.validate('owner: "Kim" JSON', ("json",), '{"owner":"Kim"}'))
        request = 'id, active, owner 순서로 JSON 객체를 작성해. id는 문자열 0031, active는 false, owner는 null.'
        self.assertFalse(engine.validate(request, ("json",), '{"id":"0031","active":false,"owner":null}'))
        self.assertTrue(engine.validate(request, ("json",), '{"id":31,"active":false,"owner":null}'))
        self.assertTrue(engine.validate(request, ("json",), '{"id":"0031","active":0,"owner":null}'))

    def test_deletion_migration(self):
        question = "금요일 진행. 예약 필수. 가격 5000원. 가격을 삭제해."
        self.assertFalse(engine.validate(question, ("deletion",), "금요일 진행. 예약 필수."))
        self.assertTrue(engine.validate(question, ("deletion",), "금요일 진행. 가격 5000원."))
        question = "토요일 14시 진행, 참가비 5,000원이고 사전 신청 필수. 폭설 시 취소. 가격만 빼고 공지해."
        self.assertFalse(engine.validate(question, ("deletion",), "토요일 14시 진행. 사전 신청 필수. 폭설 시 취소."))
        self.assertTrue(engine.validate(question, ("deletion",), "토요일 진행. 사전 신청 필수. 폭설 시 취소."))
        repaired = engine.cleanup("토요일 14시 진행. 사전 신청이 필요하며, 폭설 시 취소됩니다.", ("deletion",), question)
        self.assertIn("사전 신청이 필수이며", repaired)
        self.assertFalse(engine.validate(question, ("deletion",), repaired))
        self.assertEqual(engine.cleanup("사전 신청이 필요합니다.", ("deletion",), "사전 신청 필수 아님."), "사전 신청이 필요합니다.")
        question = "자료 이관. 파일명 검증. 원본 보존. 불일치 시 전환 중단 및 원복."
        self.assertFalse(engine.validate(question, ("migration",), "원본 보존. 파일명 검증. 전환 중단 후 원본 계속 사용."))
        self.assertTrue(engine.validate(question, ("migration",), "원본을 삭제한다."))
        procedure = "자료 이관 절차를 작성해. 파일명 검증, 원본 보존, 불일치 시 전환 중단 및 원복을 포함해."
        answer = "원본을 보존하고 파일명을 검증한다. 불일치 시 전환 중단 후 원본을 계속 사용한다. 이관 일정은 미정입니다."
        self.assertIn("migration_copy", [i.code for i in engine.validate(procedure, ("migration",), answer)])
        self.assertIn("invented_schedule_state", [i.code for i in engine.validate(procedure, ("migration",), answer)])
        answer = "원본을 보존하고 복사본을 만든 다음 파일명을 검증한다. 불일치 시 전환 중단 후 원본을 계속 사용한다."
        self.assertFalse(engine.validate(procedure, ("migration",), answer))
        self.assertFalse(engine.validate(procedure, ("migration",), answer.replace("복사본을 만든", "복사본을 생성한")))
        self.assertFalse(engine.validate(procedure, ("migration",), answer.replace("원본을 계속 사용한다", "원본 사용을 유지한다")))
        self.assertTrue(engine.validate(procedure, ("migration",), answer.replace("원본을 계속 사용한다", "원본 사용을 유지하지 않는다")))
        self.assertIn("invented_owner_state", [i.code for i in engine.validate(procedure, ("migration",), answer + " 담당자는 미정입니다.")])
        self.assertEqual(engine.cleanup(answer + "\n직전 검증 실패 사유: 근거 없는 수치 또는 기간 제거", ("migration",), procedure), answer)

    def test_report_investigation_status_and_proposal_period(self):
        question = "접수 24건 중 5건 반품. 원인 미확인. 결과와 한계를 포함한 보고서를 작성해."
        response = "결과: 24건 중 5건 반품. 한계: 원인 미확인. 원인 조사 및 추가 분석은 제안 단계입니다."
        self.assertIn("invented_investigation_status", [issue.code for issue in engine.validate(question, ("report",), response)])
        self.assertFalse(engine.validate(question, ("report",), "결과: 24건 중 5건 반품. 한계: 원인 미확인."))
        self.assertIn("invented_investigation_status", [i.code for i in engine.validate(question, ("report",), "결과: 24건 중 5건 반품. 한계: 원인 미확인. 조사 상태: 현재 확인되지 않음.")])
        self.assertFalse(engine.validate(question + " 추가 분석은 제안 단계이다.", ("report",), response))
        proposal = "장비 도입은 검토 중이고 예산은 미정이다. 배경, 위험 대응, 효과 평가를 포함한 제안서를 작성해."
        answer = "배경: 검토 중, 예산 미정. 위험 대응: 검증한다. 효과 평가: 3개월 간 측정한다."
        self.assertIn("invented_number", [issue.code for issue in engine.validate(proposal, ("proposal",), answer)])
        self.assertFalse(engine.validate(proposal + " 평가 기간은 3개월이다.", ("proposal",), answer))
        data_answer = "배경: 검토 중, 예산 미정. 위험 대응: 검증한다. 효과 평가: 3개월 간의 운영 데이터를 비교한다."
        self.assertNotIn("3개월", engine.cleanup(data_answer, ("proposal",), proposal))
        self.assertEqual(engine.cleanup(data_answer, ("proposal",), proposal + " 평가 기간은 3개월이다."), data_answer)
        self.assertIn("invented_investigation_status", [issue.code for issue in engine.validate(proposal, ("proposal",), data_answer + " 관련 조사가 진행 중이다.")])
        self.assertIn("invented_schedule_state", [issue.code for issue in engine.validate(proposal, ("proposal",), answer + " 시행 일정은 미정이다.")])


class InferenceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.model = settings.ChatModel(id="neko-docs", name="Docs", base_url="http://docs.test/v1",
                                        upstream_model="docs08", context_size=8192)
        self.calls = []
        self.responses = []
        self.registered = True
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.handle))
        self.mock = patch.object(docs.httpx, "AsyncClient", return_value=self.client)
        self.mock.start()
        self.addCleanup(self.mock.stop)

    async def handle(self, request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "docs08" if self.registered else "neko-4b"}]})
        if request.url.path.endswith("/lora-adapters"):
            return httpx.Response(200, json=[{"id": 0, "path": "/models/docs08-lora.gguf", "scale": 0}])
        payload = json.loads(request.content)
        self.calls.append(payload)
        answer, tokens = self.responses.pop(0)
        return httpx.Response(200, json={"choices": [{"message": {"content": answer}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 100, "completion_tokens": tokens}})

    async def generate(self, text, max_tokens=768, model=None):
        return await docs.generate_docs([{"role": "user", "content": text}], max_tokens, model or self.model, None)

    async def test_retry_and_selection(self):
        self.responses = [("4주간 유지한다. 1개월 추가한다.", 30), ("5주간 유지한다.", 20)]
        result = await self.generate("4주간 유지하는 제안서")
        self.assertEqual(result.text, "4주간 유지한다. 1개월 추가한다.")
        self.assertEqual(len(self.calls), 2)
        self.assertIn("직전 검증 실패", self.calls[1]["messages"][0]["content"])
        self.assertLessEqual(self.calls[1]["max_tokens"], 738)

    async def test_engine032_route_uses_legacy_document_prompt_and_safe_repair(self):
        with patch.object(settings, "THION_ENGINE_VERSION", "03.2"):
            self.responses = [("결과: 24건 중 5건 반품. 한계: 원인 미확인.", 28)]
            answer = await self.generate("접수 24건 중 5건 반품. 원인 미확인. 결과와 한계를 포함한 보고서 작성.")
            self.assertEqual(answer.issues, [])
            self.assertTrue(self.calls[-1]["messages"][0]["content"].startswith(engine.DOCUMENT02_POLICY))
            docs.httpx.AsyncClient.return_value = type(self.client)(transport=httpx.MockTransport(self.handle))
            self.responses = [("장비 도입 검토 중. 예산 및 시행 일정은 미정입니다.", 22)]
            answer = await self.generate("장비 도입 검토 중. 예산 미정. 제안서 작성.")
            self.assertEqual(answer.issues, [])
            self.assertNotIn("일정", answer.text)
            self.assertEqual(len(self.calls), 2)
            docs.httpx.AsyncClient.return_value = type(self.client)(transport=httpx.MockTransport(self.handle))
            self.responses = [("현재 포장 중이며 출고일 미정입니다.", 15)]
            await self.generate("배송 완료라는 초안을 정정해. 실제 포장 중이며 출고일 미정이다.")
            self.assertTrue(self.calls[-1]["messages"][0]["content"].startswith(engine.COMPACT_POLICIES["correction"]))

    async def test_budget_blocks_retry(self):
        self.responses = [("1개월 추가한다.", 240)]
        await self.generate("제안서", max_tokens=256)
        self.assertEqual(len(self.calls), 1)

    async def test_length_only_never_retries(self):
        async def handle(request):
            if request.url.path.endswith("/models"):
                return await self.handle(request)
            payload = json.loads(request.content)
            self.calls.append(payload)
            return httpx.Response(200, json={"choices": [{"message": {"content": "업무를 제안합니다."}, "finish_reason": "length"}],
                                             "usage": {"prompt_tokens": 100, "completion_tokens": payload["max_tokens"]}})
        self.client._transport = httpx.MockTransport(handle)
        result = await self.generate("제안서", max_tokens=None)
        self.assertTrue(result.truncated)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["max_tokens"], 1536)

    async def test_json_order_repair_avoids_regeneration(self):
        self.responses = [('{"owner":null,"active":false,"id":"0031"}', 20)]
        result = await self.generate('id, active, owner 순서로 JSON 객체 작성. id는 문자열 0031, active는 false, owner는 null.')
        self.assertEqual(list(json.loads(result.text)), ["id", "active", "owner"])
        self.assertEqual(result.issues, [])
        self.assertEqual(len(self.calls), 1)

    async def test_retry_requires_enough_remaining_tokens(self):
        self.responses = [("근거 없이 5개월 운영한다.", 700)]
        await self.generate("제안서", max_tokens=768)
        self.assertEqual(len(self.calls), 1)

    async def test_raw(self):
        self.responses = [("1개월 추가한다.", 10)]
        result = await self.generate("제안서", model=self.model.model_copy(update={"id": "thion-quill-1.1-raw", "engine": "raw"}))
        self.assertEqual(result.text, "1개월 추가한다.")
        self.assertEqual(self.calls[0]["model"], "docs08")
        self.assertEqual(self.calls[0]["messages"][0]["content"], "")

    async def test_disabled(self):
        self.responses = [("1개월 추가한다.", 10)]
        with patch.object(settings, "THION_ENGINE_ENABLED", False):
            await self.generate("제안서")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["messages"][0]["content"], "")

    async def test_unregistered(self):
        self.registered = False
        with self.assertRaises(docs.ModelUnavailable):
            await self.generate("제안서")
        self.assertFalse(self.calls)

    async def test_shared_adapter(self):
        self.responses = [("운영을 제안한다.", 10)]
        model = self.model.model_copy(update={"lora_adapter_id": 0, "lora_adapter_path": "/models/docs08-lora.gguf",
                                               "lora_adapter_scale": 1})
        await self.generate("제안서", model=model)
        self.assertEqual(self.calls[0]["lora"], [{"id": 0, "scale": 1}])

    async def test_wrong_shared_adapter(self):
        model = self.model.model_copy(update={"lora_adapter_id": 0, "lora_adapter_path": "/models/other.gguf",
                                               "lora_adapter_scale": 1})
        with self.assertRaises(docs.ModelUnavailable):
            await self.generate("제안서", model=model)
        self.assertFalse(self.calls)

    async def test_llamacpp_buffers_stream_with_request_adapter(self):
        async def handle(request):
            if request.url.path.endswith("/props"):
                return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 4096}})
            if request.url.path.endswith("/apply-template"):
                return httpx.Response(200, json={"prompt": "test"})
            if request.url.path.endswith("/tokenize"):
                return httpx.Response(200, json={"tokens": [1, 2]})
            if request.url.path.endswith("/chat/completions"):
                self.calls.append(json.loads(request.content))
                events = [{"choices": [{"delta": {"content": "운영을 제안한다."}, "finish_reason": "stop"}]},
                          {"choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 5,
                                                    "prompt_tokens_details": {"cached_tokens": 1}},
                           "timings": {"cache_n": 1, "prompt_n": 1, "prompt_ms": 12.5}}]
                return httpx.Response(200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n")
            return await self.handle(request)
        self.client._transport = httpx.MockTransport(handle)
        model = self.model.model_copy(update={"provider": "llamacpp", "lora_adapter_id": 0,
                                              "lora_adapter_path": "/models/docs08-lora.gguf", "lora_adapter_scale": 1})
        with patch.object(docs.logger, "info") as log:
            result = await self.generate("제안서", model=model)
        metrics = json.loads(log.call_args.args[1])["attempts"][0]
        self.assertEqual(metrics["cached_tokens"], 1)
        self.assertEqual(metrics["prompt_eval_tokens"], 1)
        self.assertEqual(metrics["prompt_eval_ms"], 12.5)
        self.assertIsNotNone(metrics["first_token_ms"])
        self.assertEqual(result.text, "운영을 제안한다.")
        self.assertEqual(self.calls[0]["lora"], [{"id": 0, "scale": 1}])
        self.assertTrue(self.calls[0]["stream"])
        self.assertFalse(self.calls[0]["cache_prompt"])
        self.assertFalse(self.calls[0]["ignore_eos"])

    async def test_context_limit_history_and_actual_remainder(self):
        calls = []
        async def handle(request):
            calls.append(request.url.path)
            if request.url.path.endswith("/props"):
                return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 4096}})
            payload = json.loads(request.content)
            if request.url.path.endswith("/apply-template"):
                return httpx.Response(200, json={"prompt": "".join(m["content"] for m in payload["messages"])})
            return httpx.Response(200, json={"tokens": [1] * len(payload["content"])})
        self.client._transport = httpx.MockTransport(handle)
        async with self.client as client:
            provider = llm.LlamaCppProvider(client, self.model.model_copy(update={"provider": "llamacpp"}))
            messages = [{"role": "user", "content": "a" * 1500}, {"role": "assistant", "content": "b" * 1000},
                        {"role": "user", "content": "c" * 500}]
            context, budget = await llm.fit_context(provider, messages, "s" * 100, 3072)
            self.assertEqual(context[1:], messages)
            self.assertEqual(budget, 4096 - 3116)
            self.assertEqual(await provider.context_limit(), 4096)
            self.assertEqual(calls.count("/props"), 1)

    def test_shared_model_settings(self):
        with patch.dict("os.environ", {"LLM_URL": "http://docs.test/v1", "LLM_PROVIDER": "llamacpp",
                                      "NEKO_DOCS_URL": "http://docs.test/v1", "NEKO_DOCS_PROVIDER": "llamacpp",
                                      "NEKO_DOCS_LORA_ID": "0", "NEKO_DOCS_LORA_PATH": "/models/docs08-lora.gguf"}):
            models = settings.load_models()
        self.assertEqual(models["thion-lumen-1.0"].lora_parameters, {"lora": [{"id": 0, "scale": 0}]})
        self.assertEqual(models["thion-quill-1.1"].lora_parameters, {"lora": [{"id": 0, "scale": 1}]})
        self.assertEqual(models["thion-quill-1.1-raw"].lora_parameters, models["thion-quill-1.1"].lora_parameters)

    async def test_final_only(self):
        self.responses = [("1개월 추가한다.", 10), ("운영을 제안한다.", 10)]
        manager = GenerationManager()
        with patch("chat.services.generation.chats.save_reply") as save:
            job = manager.start(1, "chat", "local", "request", [{"role": "user", "content": "제안서"}],
                                768, self.model, Mode.DOCUMENT, False)
            events = [event async for event in job.events()]
            self.assertEqual([event["text"] for event in events if event["type"] == "delta"], ["운영을 제안한다."])
            save.assert_called_once_with("chat", "운영을 제안한다.", replace=False, truncated=False)

    async def test_cancel_regeneration(self):
        entered = asyncio.Event()
        async def held(request):
            if request.url.path.endswith("/models") or not self.calls:
                return await self.handle(request)
            entered.set()
            await asyncio.Future()
        self.client._transport = httpx.MockTransport(held)
        self.responses = [("1개월 추가한다.", 10)]
        manager = GenerationManager()
        with patch("chat.services.generation.chats.save_reply") as save:
            job = manager.start(1, "chat", "local", "request", [{"role": "user", "content": "제안서"}],
                                768, self.model, Mode.DOCUMENT, False)
            await asyncio.wait_for(entered.wait(), 2)
            job.stop()
            await job.task
            self.assertEqual(job.text, "")
            save.assert_not_called()


class GeneralRegressionTest(unittest.IsolatedAsyncioTestCase):
    async def test_docs_cache_isolated_and_local_calculation_invalidates_scope(self):
        reuse = []
        async def generate(messages, max_tokens, model, mode, request_id, cache_prompt):
            reuse.append(cache_prompt)
            return docs.Candidate("완료", False, [], used_upstream=messages[-1]["content"] != "2 × 3")
        manager = GenerationManager()
        model = settings.ChatModel(id="neko-docs", name="Docs", base_url="http://docs.test/v1",
                                   upstream_model="docs08", provider="llamacpp")
        with patch("chat.services.generation.generate_docs", generate), patch("chat.services.generation.chats.save_reply"):
            for account, chat, question in [(1, "a", "보고서"), (1, "a", "보고서"),
                                            (1, "a", "2 × 3"), (1, "a", "보고서"),
                                            (2, "a", "보고서"), (None, None, "보고서")]:
                job = manager.start(account, chat, "local", None, [{"role": "user", "content": question}],
                                    768, model, Mode.DOCUMENT, False)
                await job.task
        self.assertEqual(reuse, [False, True, True, False, False, False])

    async def test_prompt_cache_isolated_by_account_chat_and_model(self):
        reuse = []
        async def stream(messages, max_tokens, model, mode, cache_prompt):
            reuse.append(cache_prompt)
            yield "안녕하세요"
        manager = GenerationManager()
        model = settings.ChatModel(id="neko-4b", name="General", base_url="http://general.test/v1",
                                   upstream_model="neko-4b", provider="llamacpp")
        another = model.model_copy(update={"id": "another"})
        with patch("chat.services.generation.stream_reply", stream), patch("chat.services.generation.chats.save_reply"):
            for account, chat, selected in [(1, "a", model), (1, "a", model), (1, "b", model),
                                            (2, "a", model), (None, None, model), (1, "a", model),
                                            (1, "a", another), (1, "a", another)]:
                job = manager.start(account, chat, "local", None, [{"role": "user", "content": "안녕"}],
                                    256, selected, Mode.GENERAL, False)
                await job.task
        self.assertEqual(reuse, [False, True, False, False, False, False, False, True])

    async def test_quiet_policy_only_for_standalone_intro(self):
        calls = []
        async def handle(request):
            calls.append(json.loads(request.content))
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"안녕하세요."},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
        original = httpx.AsyncClient
        model = settings.ChatModel(id="neko-4b", name="General", base_url="http://general.test/v1",
                                   upstream_model="neko-4b", system_prompt="모델 설정 지시")
        intro = {"role": "user", "content": "안녕! 너는 어떤 일을 도와줄 수 있어?"}
        with patch.object(llm.httpx, "AsyncClient", side_effect=lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs)):
            for messages, mode in [([intro], Mode.GENERAL),
                                   ([{"role": "user", "content": "이전 질문"}, {"role": "assistant", "content": "답변"}, intro], Mode.GENERAL),
                                   ([{"role": "user", "content": "보고서를 작성해"}], Mode.DOCUMENT)]:
                self.assertEqual("".join([delta async for delta in llm.stream_reply(messages, 768, model, mode)]), "안녕하세요.")
        self.assertIn("두 가지를 한 문장으로", calls[0]["messages"][0]["content"])
        self.assertIn("모델 설정 지시", calls[0]["messages"][0]["content"])
        self.assertNotIn("두 가지를 한 문장으로", calls[1]["messages"][0]["content"])
        self.assertIn("이전 질문", [message["content"] for message in calls[1]["messages"]])
        self.assertIn("모든 필수 항목", calls[2]["messages"][0]["content"])

    async def test_general_stream_unchanged(self):
        async def stream(*args):
            yield "안녕"
            yield "하세요"
        with patch("chat.services.generation.stream_reply", stream):
            manager = GenerationManager()
            model = settings.ChatModel(id="neko-4b", name="General", base_url="http://general.test/v1",
                                       upstream_model="neko-4b")
            job = manager.start(None, None, "local", None, [{"role": "user", "content": "안녕"}],
                                256, model, Mode.GENERAL, False)
            events = [event async for event in job.events()]
            self.assertEqual("".join(event["text"] for event in events if event["type"] == "delta"), "안녕하세요")
            self.assertEqual(events[-1], {"type": "done"})


class SocketCompatibilityTest(unittest.TestCase):
    def test_registry_legacy_aliases_dynamic_adapters_and_identity(self):
        with patch.dict("os.environ", {"THION_MODEL_URL": "http://pi.test/v1", "LLM_URL": "http://old.test/v1",
                                      "THION_DOCS_URL": "http://pi.test/v1", "THION_DOCS_PROVIDER": "llamacpp",
                                      "THION_DOCS_LORA_ID": "0", "THION_DOCS_LORA_PATH": "/models/docs08.gguf",
                                      "THION_ENGINE_VERSION": "03.2"}, clear=True):
            models = settings.load_models()
        self.assertEqual(canonical_model_id("neko-4b"), LUMEN)
        self.assertEqual(canonical_model_id("neko-docs"), QUILL)
        self.assertEqual(canonical_model_id("neko-docs-raw"), QUILL_RAW)
        self.assertNotIn(QUILL_LEGACY, models)
        registration = ([{"id": "docs08", "aliases": ["neko-4b"]}], [{"id": 7, "path": "/models/docs08.gguf"}, {"id": 9, "path": "/models/docs09.gguf"}])
        self.assertEqual(resolve(models[LUMEN], registration).lora_parameters, {"lora": [{"id": 7, "scale": 0}, {"id": 9, "scale": 0}]})
        self.assertEqual(resolve(models[QUILL], registration).lora_parameters, {"lora": [{"id": 7, "scale": 1}, {"id": 9, "scale": 0}]})
        self.assertFalse(models[QUILL_RAW].allowed("user"))
        self.assertTrue(models[QUILL_RAW].allowed("admin"))
        self.assertFalse(models[QUILL_RAW].document_engine)
        self.assertEqual(models[QUILL].engine_version, "03.2")
        self.assertNotIn("base_url", models[QUILL].public_metadata())
        self.assertIn("THION(티온)", identity_reply("너 이름 뭐야?", models[LUMEN]))
        self.assertIn("Qwen3", identity_reply("기반 모델 뭐야?", models[LUMEN]))
        with self.assertRaises(ModelUnavailable):
            resolve(models[QUILL], (registration[0], []))
        with patch.dict("os.environ", {"THION_DOCS_URL": "http://pi.test/v1", "THION_DOCS_PROVIDER": "llamacpp", "THION_ENGINE_VERSION": "04.0"}, clear=True):
            self.assertFalse(settings.load_models()[QUILL].allowed())

    def test_guest_unregistered_and_raw_hidden(self):
        model = settings.ChatModel(id="neko-docs", name="Docs", base_url="http://docs.test/v1",
                                   upstream_model="docs08")
        raw = model.model_copy(update={"id": "thion-quill-1.1-raw", "engine": "raw", "internal": True, "visibility": "admin"})
        models = {model.id: model, raw.id: raw}
        with patch("chat.main.init_db"), patch("chat.main.CHAT_MODELS", models), patch(
            "chat.main.available_catalog", return_value=[]
        ), patch.object(socket, "CHAT_MODELS", models), patch.object(
            socket, "resolve_available", side_effect=docs.ModelUnavailable
        ), patch.object(socket.accounts, "session_account", return_value=None), TestClient(
            create_app(), headers={"origin": "http://localhost:5173"}
        ) as client:
            self.assertEqual(client.get("/api/models").json()["models"], [])
            for model_id in models:
                with client.websocket_connect("/api/chat") as ws:
                    ws.send_json({"content": "제안서", "model_id": model_id})
                    self.assertEqual(ws.receive_json()["type"], "error")


if __name__ == "__main__":
    unittest.main()
