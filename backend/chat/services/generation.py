import asyncio
import logging

from ..integrations.llm import stream_reply
from ..repositories import chats
from ..settings import ChatModel

logger = logging.getLogger(__name__)


class Generation:
    def __init__(self, account_id, chat_id):
        self.account_id = account_id
        self.chat_id = chat_id
        self.text = ""
        self.terminal = None
        self.changed = asyncio.Event()
        self.task = None
        self.started = False
        self.stopping = False

    def publish(self, event):
        if event["type"] == "delta":
            self.text += event["text"]
        else:
            self.terminal = event
        previous = self.changed
        self.changed = asyncio.Event()
        previous.set()

    def stop(self):
        if self.stopping:
            return
        self.stopping = True
        if self.started and self.task:
            self.task.cancel()

    async def events(self):
        position = 0
        while True:
            changed = self.changed
            text, terminal = self.text, self.terminal
            # Each connection reads from its own cursor. A new watcher receives the full reply so far.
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

    def find(self, account_id, chat_id):
        generation = self.active
        if generation and generation.account_id == account_id and generation.chat_id == chat_id:
            return generation
        return None

    def start(self, account_id, chat_id, messages, max_tokens, model: ChatModel):
        generation = Generation(account_id, chat_id)
        self.active = generation
        generation.task = asyncio.create_task(self._run(generation, messages, max_tokens, model))
        return generation

    async def shutdown(self):
        generation = self.active
        if generation:
            generation.stop()
            if generation.task:
                await generation.task

    async def _run(self, generation, messages, max_tokens, model: ChatModel):
        generation.started = True
        result = {"type": "done"}
        try:
            if generation.stopping:
                raise asyncio.CancelledError
            async for delta in stream_reply(messages, max_tokens, model):
                generation.publish({"type": "delta", "text": delta})
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("Model stream failed (%s)", type(exc).__name__)
            result = {"type": "error", "message": "모델 응답을 끝까지 받지 못했어요. 다시 시도해 주세요."}
        finally:
            try:
                if generation.chat_id and generation.text.strip():
                    chats.save_reply(generation.chat_id, generation.text)
            except Exception:
                logger.exception("Could not save model reply")
                result = {"type": "error", "message": "답변을 저장하지 못했어요."}
            generation.publish(result)
            self.active = None
