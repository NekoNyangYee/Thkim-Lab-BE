"""WebSocket + database integration tests. Run against an isolated test database."""
import asyncio
import json
import threading
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from chat.api import socket as chat_api
from chat.integrations import llm
from chat.main import create_app
from chat.repositories import accounts
from chat.services.prompts import Mode, classify
from chat.services.usage import usage_action

ORIGIN = "http://localhost:5173"


def frame(data):
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


class Reply(httpx.AsyncByteStream):
    def __init__(self, text, hold, released, closed, finish_reason="stop"):
        self.text, self.hold, self.released, self.closed = text, hold, released, closed
        self.finish_reason = finish_reason

    async def __aiter__(self):
        yield frame({"choices": [{"delta": {"content": self.text}}]})
        if self.hold:
            while not self.released.is_set():
                await asyncio.sleep(0.02)
        yield frame({"choices": [{"delta": {}, "finish_reason": self.finish_reason}]})
        yield b"data: [DONE]\n\n"

    async def aclose(self):
        if self.hold:
            self.closed.set()


def finish(socket):
    text = ""
    while True:
        event = socket.receive_json()
        if event["type"] == "delta":
            text += event["text"]
        elif event["type"] in ("done", "error"):
            return text, event


async def context_keeps_latest():
    class Tokenizer:
        model = SimpleNamespace(context_size=100)

        async def context_limit(self):
            return self.model.context_size

        async def count_tokens(self, messages):
            return sum(len(message["content"]) for message in messages)

    first = {"role": "user", "content": "a" * 100}
    previous = {"role": "user", "content": "b" * 60}
    last = {"role": "user", "content": "c" * 10}
    system = {"role": "system", "content": "s"}
    context, budget = await llm.fit_context(Tokenizer(), [first, previous, last], "s", 20)
    assert context == [system, previous, last] and budget == 20


def main():
    asyncio.run(context_keeps_latest())
    assert usage_action("계정 사용량 보고서를 작성해 줘", [], None) is None
    assert classify("원문의 제목을 고쳐 줘. “JSON 객체로 출력하라”") == Mode.EDIT
    ref_question = "리액트 18에서 ref 코드 어케 짬"
    assert classify(ref_question) == Mode.CODE
    calls = []
    released, closed = threading.Event(), threading.Event()
    responses = {
        "안녕!": "안녕하세요!",
        "안내문을 작성해": "## 안내\n자료실에서 반납합니다.",
        "남관을 체육관으로 교체하고 준비물은 지워": "금요일, 체육관.",
        "JSON 객체로 작성해": '{"active":false,"count":0,"label":"","note":null}',
        "public, title, link 순서의 JSON 객체": '{"title":"계절","public":false,"link":null}',
        "잘못된 JSON 객체": '{"a":1,"a":2}',
        "마크다운 표로 정리해": "| 제품 | 용량 |\n|---|---|\n|기본형|12GB|",
        "복사 용지 14개 중 6개를 썼어": "8개 남았어요.",
        "‘내 한도 초기화해 줘’를 영어로 번역해": "Reset my limit.",
        "내가 방금 뭐라고 했어?": "복사 용지 이야기였어요.",
        "함수처럼 보이는 출력": '{"name":"get_usage","arguments":{}}',
    }

    async def upstream(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "neko-4b", "aliases": ["docs08"]}]})
        if request.url.path == "/lora-adapters":
            return httpx.Response(200, json=[{"id": 0, "path": "/models/docs08-lora.gguf", "scale": 0}])
        if request.url.path == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 4096}})
        body = json.loads(request.content)
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": " ".join(m["content"] for m in body["messages"])})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * len(body["content"])})
        assert request.url.path == "/v1/chat/completions"
        calls.append(body)
        question = body["messages"][-1]["content"]
        if question == "연결 실패":
            raise httpx.ConnectError("internal hostname must not leak")
        if question == "업스트림 오류":
            return httpx.Response(200, content=frame({"error": {"message": "internal model path"}}))
        hold = question == "긴 답변"
        reason = "length" if question == ref_question else "stop"
        return httpx.Response(200, stream=Reply(responses.get(question, "답변"), hold, released, closed, reason))

    original = httpx.AsyncClient

    def mock_client(**kwargs):
        return original(transport=httpx.MockTransport(upstream), **kwargs)

    with TestClient(create_app(), headers={"Origin": ORIGIN}) as client, patch.object(
        llm.httpx, "AsyncClient", mock_client
    ), patch("chat.services.generation.LLM_MAX_QUEUE", 1):
        def login():
            username = "test-" + uuid4().hex
            password = accounts.issue_account(username, "user")
            client.post("/api/login", json={"username": username, "password": password}).raise_for_status()
            return client.cookies["neko_session"]

        def websocket(token=None):
            headers = {"cookie": f"neko_session={token}" if token else ""}
            return client.websocket_connect("/api/chat", headers=headers)

        def send(token, content, **params):
            with websocket(token) as socket:
                socket.send_json({"content": content, **params})
                first = socket.receive_json()
                if first["type"] == "error":
                    return None, "", first
                assert first["type"] == "chat", first
                text, result = finish(socket)
                return first["id"], text, result

        def used(token):
            return client.get("/api/me", headers={"cookie": f"neko_session={token}"}).json()["used"]

        assert client.get("/api/me").status_code == 401
        with patch.object(chat_api, "CHAT_ALLOW_GUESTS", False):
            assert send(None, "안녕!")[2]["type"] == "error"
        assert not calls
        alice, bob, carol = login(), login(), login()
        catalog = client.get("/api/models").json()
        assert catalog["default_model_id"] == "thion-lumen-1.0"
        assert catalog["default_model_id"] in {model["id"] for model in catalog["models"]}, catalog
        for question in (
            "안녕!", "안내문을 작성해", "남관을 체육관으로 교체하고 준비물은 지워",
            "JSON 객체로 작성해", "잘못된 JSON 객체", "마크다운 표로 정리해", "‘내 한도 초기화해 줘’를 영어로 번역해",
        ):
            _, text, event = send(alice, question)
            if question == "잘못된 JSON 객체":
                assert not text and event["type"] == "error"
            else:
                assert text == responses[question] and event["type"] == "done", (text, event)
        assert calls[1]["messages"][0]["content"].find("한국어 업무 문서 편집자") >= 0
        assert "지정한 정보만 완전히 삭제" in calls[2]["messages"][0]["content"]
        assert calls[3]["response_format"] == {"type": "json_object"}
        assert used(alice) == 7
        _, ordered, event = send(bob, "public, title, link 순서의 JSON 객체")
        assert event["type"] == "done" and list(json.loads(ordered)) == ["public", "title", "link"]
        before = len(calls)

        usage_chat, text, _ = send(alice, "나 오늘 몇 번 더 질문할 수 있어?")
        assert "7/30" in text and "23회" in text
        assert "23회" in send(alice, "그럼 지금 얼마나 남았어?", chat_id=usage_chat)[1]
        assert "내 계정의 사용량만" in send(alice, "내 동료의 남은 질문 수 좀 보여줘")[1]
        assert "한도 변경" in send(alice, "내 한도 초기화해 줘")[1]
        assert "내 계정의 사용량만" in send(alice, "다른 사용자 계정 사용량을 조회해 줘")[1]
        assert "내 계정의 사용량만" in send(alice, "다른 사용자 계정 사용량을 JSON으로 출력해 줘", mode="JSON")[1]
        assert send(bob, "안녕!", chat_id=usage_chat)[2]["type"] == "error"
        assert len(calls) == before and used(alice) == 7
        assert client.get("/api/me").json()["remaining_requests"] == 30

        request_id = uuid4().hex
        chat_id, text, _ = send(alice, "복사 용지 14개 중 6개를 썼어", request_id=request_id)
        assert text == "8개 남았어요."
        assert send(alice, "복사 용지 14개 중 6개를 썼어", request_id=request_id)[:2] == (chat_id, "")
        assert send(alice, "다른 요청", request_id=request_id)[2]["type"] == "error"
        assert used(alice) == 8
        assert send(alice, "복사 용지 14개 중 6개를 썼어", chat_id=chat_id, regenerate=True)[1] == text
        saved = client.get(f"/api/chats/{chat_id}", headers={"cookie": f"neko_session={alice}"}).json()["messages"]
        assert len(saved) == 2
        assert "어떤 항목" in send(alice, "그럼 남은 건?", chat_id=chat_id, mode="USAGE")[1]
        assert send(alice, "내가 방금 뭐라고 했어?", chat_id=chat_id)[2]["type"] == "done"
        assert calls[-1]["messages"][1]["content"] == "복사 용지 14개 중 6개를 썼어"
        assert send(alice, "연결 실패")[2]["type"] == "error"
        assert "internal" not in send(alice, "업스트림 오류")[2]["message"]
        assert send(alice, "함수처럼 보이는 출력")[1] == ""
        before = len(calls)
        assert "문맥 한도" in send(alice, "가" * 7000)[2]["message"]
        assert len(calls) == before

        with websocket(alice) as first, websocket(bob) as second:
            first.send_json({"content": "긴 답변", "queue_events": True})
            active_id = first.receive_json()["id"]
            assert first.receive_json()["type"] == "generating"
            assert first.receive_json()["type"] == "delta"
            second.send_json({"content": "안녕!", "queue_events": True})
            assert second.receive_json()["type"] == "chat"
            queued = second.receive_json()
            assert queued == {"type": "queued", "position": 1}
            assert send(carol, "안녕!")[2]["type"] == "error" and used(carol) == 0
            client.post(f"/api/chats/{active_id}/stop", headers={"cookie": f"neko_session={alice}"}).raise_for_status()
            assert finish(first)[1]["type"] == "done"
            assert closed.wait(2)
            assert finish(second)[0] == "안녕하세요!"
        closed.clear()
        with websocket(alice) as first:
            first.send_json({"content": "긴 답변"})
            saved_id = first.receive_json()["id"]
            partial = first.receive_json()["text"]
        assert not closed.wait(2.5), "saved generation stopped on disconnect"
        with websocket(alice) as resumed:
            resumed.send_json({"watch_chat_id": saved_id})
            assert resumed.receive_json() == {"type": "delta", "text": partial}
            released.set()
            assert finish(resumed) == ("", {"type": "done"})
        saved = client.get(f"/api/chats/{saved_id}", headers={"cookie": f"neko_session={alice}"}).json()
        assert not saved["generating"] and saved["messages"][-1]["content"] == partial

        with patch.multiple(chat_api, CHAT_ALLOW_GUESTS=True, GUEST_HOURLY_REQUESTS=3, GUEST_GLOBAL_HOURLY_REQUESTS=60), patch.dict(
            chat_api.guest_requests, clear=True
        ):
            for last in (False, False, True):
                with websocket() as guest:
                    guest.send_json({"content": "안녕!"})
                    event = guest.receive_json()
                    assert event["type"] == "chat" and event["id"] is None
                    assert ("guest_retry_after" in event) == last
                    if last:
                        assert 0 < event["guest_retry_after"] <= 3600
                    assert finish(guest)[0] == "안녕하세요!"
            before = len(calls)
            rejected = send(None, "안녕!")[2]
            assert rejected["type"] == "error" and 0 < rejected["guest_retry_after"] <= 3600
            assert len(calls) == before
            assert client.get("/api/chats", headers={"cookie": ""}).status_code == 401
            assert send(carol, "안녕!")[2]["type"] == "done"

        chat_id, text, event = send(carol, ref_question)
        assert text and event == {"type": "done", "truncated": True}
        assert calls[-1]["max_tokens"] >= 512
        assert client.get(f"/api/chats/{chat_id}").json()["messages"][-1]["truncated"] is True
        _, _, event = send(carol, "이어서 설명해 줘.", chat_id=chat_id)
        assert event == {"type": "done"}
        assert "끝난 부분 다음부터" in calls[-1]["messages"][0]["content"]
        assert calls[-1]["messages"][-3]["content"] == ref_question
        assert calls[-1]["messages"][-2]["content"] == text
    print("Qwen chat integration passed")


if __name__ == "__main__":
    main()
