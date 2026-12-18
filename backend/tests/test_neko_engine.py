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
from chat.services.prompts import Mode


class RulesTest(unittest.TestCase):
    def test_routes(self):
        cases = {"보고서 작성": "report", "제안서 작성": "proposal", "공문 작성": "official",
                 "초안을 정정해": "correction", "가격을 삭제해": "deletion", "자료 이관 및 원복": "migration",
                 "JSON으로 출력": "json", "2 × 3": "arithmetic", "안내문 작성": "general"}
        for question, kind in cases.items():
            self.assertEqual(engine.route(question)[0], kind)
        self.assertEqual(engine.route("보고서의 가격을 삭제해 JSON으로 출력"), ("json", "deletion", "report"))
        self.assertEqual(engine.calculate("2 × 3"), "6")

    def test_numbers_and_proposal(self):
        question = "접수 24건 중 5건 반품. 사유 미확인. 보고서 작성"
        self.assertFalse(engine.validate(question, ("report",), "24건 중 5건 반품. 사유 미확인."))
        self.assertTrue(engine.validate(question, ("report",), "24건 중 5명 반품. 사유 미확인."))
        self.assertTrue(engine.validate("제안서 작성", ("proposal",), "1개월 운영한다."))
        self.assertFalse(engine.validate("4주간 유지하는 제안서", ("proposal",), "4주간 유지한다."))

    def test_json(self):
        request = 'id, active, owner 순서로 문자열, 불리언, null JSON. id: "0031", active: false, owner: null'
        self.assertFalse(engine.validate(request, ("json",), '{"id":"0031","active":false,"owner":null}'))
        self.assertTrue(engine.validate(request, ("json",), '{"id":31,"active":false,"owner":null}'))
        self.assertTrue(engine.validate(request, ("json",), '{"id":"0031","active":0,"owner":null}'))
        self.assertTrue(engine.validate(request, ("json",), '{"id":"0031","active":false,"owner":null,"owner":null}'))
        self.assertFalse(engine.validate('owner: "Kim" JSON', ("json",), '{"owner":"Kim"}'))

    def test_deletion_migration(self):
        question = "금요일 진행. 예약 필수. 가격 5000원. 가격을 삭제해."
        self.assertFalse(engine.validate(question, ("deletion",), "금요일 진행. 예약 필수."))
        self.assertTrue(engine.validate(question, ("deletion",), "금요일 진행. 가격 5000원."))
        question = "자료 이관. 파일명 검증. 원본 보존. 불일치 시 전환 중단 및 원복."
        self.assertFalse(engine.validate(question, ("migration",), "원본 보존. 파일명 검증. 전환 중단 후 원본 계속 사용."))
        self.assertTrue(engine.validate(question, ("migration",), "원본을 삭제한다."))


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

    async def test_budget_blocks_retry(self):
        self.responses = [("1개월 추가한다.", 240)]
        await self.generate("제안서", max_tokens=256)
        self.assertEqual(len(self.calls), 1)

    async def test_raw(self):
        self.responses = [("1개월 추가한다.", 10)]
        result = await self.generate("제안서", model=self.model.model_copy(update={"id": "neko-docs-raw"}))
        self.assertEqual(result.text, "1개월 추가한다.")
        self.assertEqual(self.calls[0]["model"], "docs08")
        self.assertEqual(self.calls[0]["messages"][0]["content"], "")

    async def test_disabled(self):
        self.responses = [("1개월 추가한다.", 10)]
        with patch.object(settings, "NEKO_ENGINE_ENABLED", False):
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

    def test_shared_model_settings(self):
        with patch.object(settings, "LLM_URL", "http://docs.test/v1"), patch.dict("os.environ", {"LLM_PROVIDER": "llamacpp",
                                      "NEKO_DOCS_URL": "http://docs.test/v1", "NEKO_DOCS_PROVIDER": "llamacpp",
                                      "NEKO_DOCS_LORA_ID": "0", "NEKO_DOCS_LORA_PATH": "/models/docs08-lora.gguf"}):
            models = settings.load_models()
        self.assertEqual(models["neko-4b"].lora_parameters, {"lora": [{"id": 0, "scale": 0}]})
        self.assertEqual(models["neko-docs"].lora_parameters, {"lora": [{"id": 0, "scale": 1}]})
        self.assertEqual(models["neko-docs-raw"].lora_parameters, models["neko-docs"].lora_parameters)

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
    def test_guest_unregistered_and_raw_hidden(self):
        model = settings.ChatModel(id="neko-docs", name="Docs", base_url="http://docs.test/v1",
                                   upstream_model="docs08")
        raw = model.model_copy(update={"id": "neko-docs-raw", "internal": True})
        models = {model.id: model, raw.id: raw}
        with patch("chat.main.init_db"), patch("chat.main.CHAT_MODELS", models), patch(
            "chat.main.available", return_value=False
        ), patch.object(socket, "CHAT_MODELS", models), patch.object(
            socket, "available", return_value=False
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
