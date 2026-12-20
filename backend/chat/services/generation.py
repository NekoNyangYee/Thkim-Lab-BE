import asyncio
import logging
import time
from collections import deque
from contextlib import aclosing

import httpx

from ..integrations.llm import InputTooLong, OutputLimitReached, request_timeout_seconds, stream_reply
from ..integrations.docs import ModelUnavailable, generate_docs
from ..repositories import chats
from ..settings import LLM_MAX_QUEUE, THION_ENGINE_ENABLED, THION_ENGINE_MAX_RETRIES

logger = logging.getLogger(__name__)


class Generation:
    def __init__(self, manager, account_id, chat_id, address, request_id, work):
        self.manager = manager
        self.account_id = account_id
        self.chat_id = chat_id
        self.address = address
        self.request_id = request_id
        self.work = work
        self.text = ""
        self.terminal = None
        self.state = {"type": "queued", "position": 1}
        self.changed = asyncio.Event()
        self.task = None
        self.started = False
        self.stopping = False
        self.watchers = 0
        self.disconnect_timer = None
        self.queued_at = time.monotonic()

    def notify(self):
        previous = self.changed
        self.changed = asyncio.Event()
        previous.set()

    def set_state(self, state):
        self.state = state
        self.notify()

    def stop(self):
        if self.stopping or self.terminal:
            return
        self.stopping = True
        if self in self.manager.pending:
            self.manager.pending.remove(self)
            self.finish({"type": "done"})
            self.manager.update_queue()
        elif self.started:
            self.task.cancel()

    def finish(self, result):
        self.terminal = result
        if self.disconnect_timer:
            self.disconnect_timer.cancel()
        self.notify()

    def attach(self):
        self.watchers += 1
        if self.disconnect_timer:
            self.disconnect_timer.cancel()
            self.disconnect_timer = None

    def detach(self):
        self.watchers -= 1
        if not self.watchers and not self.terminal:
            self.disconnect_timer = asyncio.get_running_loop().call_later(2 if self.account_id else 0, self.stop)

    async def events(self):
        position = 0
        state = None
        while True:
            changed = self.changed
            text, terminal = self.text, self.terminal
            if state != self.state and not terminal:
                state = self.state
                yield state
            if len(text) > position:
                yield {"type": "delta", "text": text[position:]}
                position = len(text)
            if terminal is not None:
                yield terminal
                return
            await changed.wait()


class GenerationManager:
    def __init__(self):
        self.active: Generation | None = None
        self.pending = deque()
        self.closing = False
        self.last_cache_scope = None

    def jobs(self):
        if self.active:
            yield self.active
        yield from self.pending

    def find(self, account_id, chat_id):
        return next((job for job in self.jobs() if job.account_id == account_id and job.chat_id == chat_id), None)

    def busy(self, account_id, address):
        return any(job.account_id == account_id and (account_id is not None or job.address == address) for job in self.jobs())

    def full(self):
        return self.closing or (self.active is not None and len(self.pending) >= LLM_MAX_QUEUE)

    def start(self, account_id, chat_id, address, request_id, messages, max_tokens, model, mode, regenerate):
        generation = Generation(self, account_id, chat_id, address, request_id,
                                (messages, max_tokens, model, mode, regenerate))
        self.pending.append(generation)
        self.advance()
        return generation

    def update_queue(self):
        for index, job in enumerate(self.pending, 1):
            job.set_state({"type": "queued", "position": index})

    def advance(self):
        if not self.closing and self.active is None and self.pending:
            self.active = self.pending.popleft()
            self.active.set_state({"type": "generating"})
            self.active.task = asyncio.create_task(self._run(self.active))
        self.update_queue()

    async def shutdown(self):
        self.closing = True
        for generation in list(self.jobs()):
            generation.stop()
        if self.active:
            await self.active.task

    async def _run(self, generation):
        generation.started = True
        started_at = time.monotonic()
        first_visible_ms = None
        messages, max_tokens, model, mode, regenerate = generation.work
        result = {"type": "done"}
        completed = False
        truncated = False
        # The llama.cpp server has one shared slot. Reuse only a completed request
        # from the same authenticated conversation and model through this queue.
        cache_scope = (generation.account_id, generation.chat_id, model.id) if (
            generation.account_id is not None and generation.chat_id and model.provider == "llamacpp"
        ) else None
        cache_prompt = cache_scope is not None and self.last_cache_scope == cache_scope
        self.last_cache_scope = None
        try:
            if generation.stopping:
                return
            retries = THION_ENGINE_MAX_RETRIES if model.document_engine and THION_ENGINE_ENABLED else 0
            timeout = request_timeout_seconds(model, messages, mode, max_tokens, retries)
            async with asyncio.timeout(timeout):
                if model.buffered_document:
                    candidate = await generate_docs(messages, max_tokens, model, mode, generation.request_id, cache_prompt)
                    if not candidate.used_upstream:
                        cache_scope = None
                    generation.text = candidate.text
                    if generation.text.strip():
                        first_visible_ms = round((time.monotonic() - started_at) * 1000)
                    truncated = candidate.truncated
                    if truncated:
                        result["truncated"] = True
                    generation.notify()
                else:
                    async with aclosing(stream_reply(messages, max_tokens, model, mode, cache_prompt)) as upstream:
                        async for delta in upstream:
                            generation.text += delta
                            if first_visible_ms is None and generation.text.strip():
                                first_visible_ms = round((time.monotonic() - started_at) * 1000)
                            generation.notify()
            completed = True
        except OutputLimitReached:
            truncated = True
            completed = True
            result["truncated"] = True
        except asyncio.CancelledError:
            pass
        except ModelUnavailable:
            result = {"type": "error", "message": "문서 모델이 추론 서버에 등록되어 있지 않거나 연결할 수 없어요."}
        except (httpx.ConnectError, httpx.ConnectTimeout):
            logger.warning("Model connection unavailable (model=%s request_id=%s)", model.id, generation.request_id)
            result = {"type": "error", "message": "선택한 모델의 추론 서버에 연결하지 못했어요. 모델 서버 상태를 확인해 주세요."}
        except (httpx.ReadTimeout, TimeoutError):
            logger.warning("Model response timed out (model=%s request_id=%s)", model.id, generation.request_id)
            result = {"type": "error", "message": "모델 응답 시간이 초과됐어요. 잠시 후 다시 시도해 주세요."}
        except InputTooLong:
            result = {"type": "error", "message": "입력이 모델의 문맥 한도를 넘었어요. 문서를 여러 부분으로 나눠 보내 주세요."}
        except Exception as exc:
            logger.warning("Model stream failed (%s)", type(exc).__name__)
            result = {"type": "error", "message": "모델 응답을 완료하지 못했어요. 잠시 후 다시 시도해 주세요."}
        finally:
            logger.info("generation_timing request_id=%s model=%s queue_ms=%s first_visible_ms=%s processing_ms=%s completed=%s",
                        generation.request_id, model.id, round((started_at - generation.queued_at) * 1000),
                        first_visible_ms, round((time.monotonic() - started_at) * 1000), completed)
            if completed and not generation.stopping:
                self.last_cache_scope = cache_scope
            try:
                if generation.chat_id and generation.text.strip() and (completed or not regenerate):
                    chats.save_reply(generation.chat_id, generation.text, replace=regenerate, truncated=truncated)
            except Exception:
                logger.exception("Could not save model reply")
                result = {"type": "error", "message": "응답을 저장하지 못했어요."}
            generation.finish(result)
            self.active = None
            self.advance()
