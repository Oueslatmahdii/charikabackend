"""LLM (large language model): reads the question + sources, writes the answer."""

import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal, Protocol

import httpx

from app.ai.errors import AIUnavailableError
from app.core.config import settings


@dataclass(frozen=True)
class ChatMessage:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class LLMResult:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    seconds: float


class LLMProvider(Protocol):
    model: str

    async def generate(
        self, messages: list[ChatMessage], *, temperature: float = 0.1, max_tokens: int = 700
    ) -> LLMResult: ...

    def stream(
        self, messages: list[ChatMessage], *, temperature: float = 0.1, max_tokens: int = 700
    ) -> AsyncIterator[str]:
        """The answer piece by piece, as it is written (for the chat, Phase 10)."""
        ...


class OllamaLLM:
    """Local model through Ollama's /api/chat."""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        timeout: float = 120.0,
        context_tokens: int = 4096,
        keep_alive: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._timeout = timeout
        self._context = context_tokens
        self._keep_alive = keep_alive
        self._transport = transport

    def _payload(self, messages: list[ChatMessage], temperature: float, max_tokens: int, stream: bool) -> dict:
        return {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": stream,
            # Low temperature: factual answers from the sources, not creativity.
            "options": {"temperature": temperature, "num_predict": max_tokens, "num_ctx": self._context},
        } | ({"keep_alive": self._keep_alive} if self._keep_alive else {})

    async def generate(
        self, messages: list[ChatMessage], *, temperature: float = 0.1, max_tokens: int = 700
    ) -> LLMResult:
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                response = await client.post(
                    f"{self.base_url}/api/chat",
                    json=self._payload(messages, temperature, max_tokens, stream=False),
                )
                response.raise_for_status()
        except httpx.HTTPError as error:
            raise AIUnavailableError(f"Language model unavailable: {error}") from error
        data = response.json()
        return LLMResult(
            text=(data.get("message") or {}).get("content", "").strip(),
            model=self.model,
            prompt_tokens=data.get("prompt_eval_count", 0),
            completion_tokens=data.get("eval_count", 0),
            seconds=round(time.perf_counter() - started, 2),
        )

    async def stream(
        self, messages: list[ChatMessage], *, temperature: float = 0.1, max_tokens: int = 700
    ) -> AsyncIterator[str]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                async with client.stream(
                    "POST",
                    f"{self.base_url}/api/chat",
                    json=self._payload(messages, temperature, max_tokens, stream=True),
                ) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():  # one JSON object per line
                        if not line.strip():
                            continue
                        chunk = json.loads(line)
                        if piece := (chunk.get("message") or {}).get("content"):
                            yield piece
                        if chunk.get("done"):
                            break
        except httpx.HTTPError as error:
            raise AIUnavailableError(f"Language model unavailable: {error}") from error


def get_llm_provider(model: str | None = None) -> LLMProvider:
    return OllamaLLM(
        settings.ollama_url,
        model or settings.llm_model,
        timeout=settings.llm_timeout_seconds,
        context_tokens=settings.llm_context_tokens,
        keep_alive=settings.ollama_keep_alive,
    )
