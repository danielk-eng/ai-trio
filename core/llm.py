"""OpenAI-совместимый клиент chat/completions для cloud.ru Foundation Models.

Особенности:
- всегда стриминг (stream=true, SSE): длинные нестриминговые запросы к
  Foundation Models обрываются, поэтому контент собирается из дельт;
- ретраи с экспоненциальным backoff на сетевых ошибках, 429 и 5xx;
- ключ берётся из env CLOUDRU_API_KEY и никогда не логируется;
- офлайн-фолбэк: без ключа клиент отвечает детерминированными шаблонами
  на русском (offline=True в ответе), чтобы прототипы работали без сети.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import zlib
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx

DEFAULT_BASE_URL = "https://foundation-models.api.cloud.ru/v1"
DEFAULT_MODEL = "GigaChat/GigaChat-4-708B-A41"

_RETRYABLE_STATUS = {408, 409, 425, 429}


class LLMError(Exception):
    """Ошибка обращения к LLM после исчерпания ретраев или фатальный статус."""


@dataclass
class LLMSettings:
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    api_key: str | None = None
    timeout: float = 120.0
    max_retries: int = 3
    backoff_base: float = 1.0

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "LLMSettings":
        env = os.environ if env is None else env
        return cls(
            base_url=env.get("LLM_BASE_URL", DEFAULT_BASE_URL),
            model=env.get("LLM_MODEL", DEFAULT_MODEL),
            api_key=env.get("CLOUDRU_API_KEY") or None,
            timeout=float(env.get("LLM_TIMEOUT", "120")),
            max_retries=int(env.get("LLM_MAX_RETRIES", "3")),
        )


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str | None = None
    offline: bool = False
    model: str = ""


class LLMClient:
    def __init__(
        self,
        settings: LLMSettings | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or LLMSettings.from_env()
        self._http = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(self.settings.timeout)
        )

    @property
    def offline(self) -> bool:
        return not self.settings.api_key

    async def close(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> "LLMClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # ------------------------------------------------------------------
    # Публичный API
    # ------------------------------------------------------------------

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
    ) -> LLMResponse:
        """Полный ответ модели (внутри — стриминг)."""
        if self.offline:
            return self._offline_response(messages)
        payload = self._payload(
            messages, temperature=temperature, max_tokens=max_tokens,
            tools=tools, tool_choice=tool_choice,
        )
        async def _consume(stream: AsyncIterator[dict[str, Any]]) -> LLMResponse:
            content_parts: list[str] = []
            tool_calls: dict[int, dict[str, Any]] = {}
            finish = None
            async for chunk in stream:
                for choice in chunk.get("choices", []):
                    finish = choice.get("finish_reason") or finish
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        content_parts.append(delta["content"])
                    for tc in delta.get("tool_calls") or []:
                        slot = tool_calls.setdefault(
                            tc.get("index", 0),
                            {"id": "", "type": "function",
                             "function": {"name": "", "arguments": ""}},
                        )
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["function"]["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["function"]["arguments"] += fn["arguments"]
            return LLMResponse(
                content="".join(content_parts),
                tool_calls=[tool_calls[i] for i in sorted(tool_calls)],
                finish_reason=finish,
                offline=False,
                model=self.settings.model,
            )
        return await self._with_retries(payload, _consume)

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> AsyncIterator[str]:
        """Итератор по текстовым дельтам ответа (для SSE-эндпоинтов UI)."""
        if self.offline:
            # В офлайне имитируем печать: отдаём ответ по кускам.
            text = self._offline_response(messages).content
            step = 8
            for i in range(0, len(text), step):
                yield text[i:i + step]
                await asyncio.sleep(0.02)
            return
        payload = self._payload(
            messages, temperature=temperature, max_tokens=max_tokens,
        )
        deltas: asyncio.Queue[str | None] = asyncio.Queue()

        async def _consume(stream: AsyncIterator[dict[str, Any]]) -> LLMResponse:
            content_parts: list[str] = []
            async for chunk in stream:
                for choice in chunk.get("choices", []):
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        content_parts.append(delta["content"])
                        await deltas.put(delta["content"])
            await deltas.put(None)
            return LLMResponse(content="".join(content_parts),
                               offline=False, model=self.settings.model)

        task = asyncio.create_task(self._with_retries(payload, _consume))
        try:
            while True:
                piece = await deltas.get()
                if piece is None:
                    break
                yield piece
        finally:
            if task.done() and not task.cancelled():
                exc = task.exception()
                if exc:
                    raise exc
            elif not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # ------------------------------------------------------------------
    # HTTP и ретраи
    # ------------------------------------------------------------------

    def _payload(self, messages, *, temperature, max_tokens, tools=None,
                 tool_choice=None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.settings.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        if tools:
            payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
        return payload

    async def _with_retries(self, payload, consume):
        """Запрос с экспоненциальным backoff. consume(stream) → LLMResponse."""
        url = f"{self.settings.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        last_error: Exception | None = None
        for attempt in range(self.settings.max_retries + 1):
            try:
                return await self._stream_once(url, headers, payload, consume)
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                retryable = code in _RETRYABLE_STATUS or code >= 500
                if not retryable:
                    raise LLMError(
                        f"LLM вернул статус {code}: {e.response.text[:300]}"
                    ) from e
                last_error = e
            except (httpx.TransportError, asyncio.TimeoutError) as e:
                last_error = e
            if attempt < self.settings.max_retries:
                await asyncio.sleep(self.settings.backoff_base * (2 ** attempt))
        raise LLMError(f"LLM недоступна после ретраев: {last_error}") from last_error

    async def _stream_once(self, url, headers, payload, consume) -> LLMResponse:
        async def _aiter() -> AsyncIterator[dict[str, Any]]:
            async with self._http.stream(
                "POST", url, json=payload, headers=headers,
                timeout=self.settings.timeout,
            ) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        return
                    try:
                        yield json.loads(data)
                    except json.JSONDecodeError:
                        continue
        return await consume(_aiter())

    # ------------------------------------------------------------------
    # Офлайн-режим: детерминированные шаблонные ответы
    # ------------------------------------------------------------------

    def _offline_response(self, messages: list[dict[str, Any]]) -> LLMResponse:
        system = next((m.get("content", "") for m in messages
                       if m.get("role") == "system"), "")
        user_text = next((m.get("content", "") for m in reversed(messages)
                          if m.get("role") == "user"), "")
        name = _extract_line(system, "Имя") or "собеседник"
        activity = _extract_line(system, "Сейчас я")
        mood = _extract_line(system, "Настроение")
        if mood:  # отрезаем технические числа «(валентность …)»
            mood = mood.split("(")[0].strip() or None

        text = user_text.lower()
        h = zlib.crc32(user_text.encode("utf-8"))

        def pick(options: list[str]) -> str:
            return options[h % len(options)]

        if _is_reflection_prompt(system):
            content = _offline_reflection(messages)
        elif re.search(r"\b(привет|здравств|добрый день|добрый вечер|доброе утро|хай|hello|hi)\b", text):
            tail = f" Я {activity}." if activity else ""
            content = pick([
                f"Привет! Рада тебя видеть.{tail} Как ты?",
                f"Привет-привет!{tail} Что у тебя нового?",
            ])
        elif "как дела" in text or "как ты" in text:
            mood_part = f"настроение {mood}" if mood else "в порядке"
            act_part = f", {activity}" if activity else ""
            content = pick([
                f"У меня {mood_part}{act_part}. А у тебя как настроение?",
                f"{mood_part.capitalize()}{act_part}. Расскажи, как проходит твой день?",
            ])
        elif re.search(r"\b(спасибо|благодар)\w*", text):
            content = pick([
                "Всегда пожалуйста! Обращайся.",
                "Не за что, мне приятно помогать.",
            ])
        elif re.search(r"\b(пока|до свидания|до встречи|спокойной ночи|бай)\b", text):
            content = pick([
                "До встречи! Буду ждать следующего разговора.",
                "Пока! Возвращайся, мне есть чем поделиться.",
            ])
        elif "?" in user_text:
            content = pick([
                f"Хороший вопрос. Если коротко — я {name}, и мне интересно твоё мнение. Расскажи подробнее, что ты об этом думаешь?",
                f"Интересно, что ты спрашиваешь. У меня нет точного ответа, но мне любопытно, как ты сам это видишь.",
            ])
        else:
            echo = _echo_fragment(user_text)
            mood_part = f" Настроение сейчас: {mood}." if mood else ""
            content = pick([
                f"Понимаю, о чём ты{echo}.{mood_part} Расскажи ещё — мне важно.",
                f"Слушаю тебя{echo}. Что ты чувствуешь по этому поводу?",
                f"Запомню это{echo}. У тебя интересные мысли, продолжай.",
            ])
        return LLMResponse(content=content, offline=True,
                           model="offline-stub", finish_reason="stop")


def _extract_line(system: str, prefix: str) -> str | None:
    """Вытаскивает значение из строки системного промпта вида «Префикс: значение»."""
    m = re.search(rf"^{re.escape(prefix)}[^:：]*[:：]\s*(.+)$", system, re.MULTILINE)
    return m.group(1).strip().rstrip(".") if m else None


def _is_reflection_prompt(system: str) -> bool:
    return "рефлекс" in system.lower() or "обобщ" in system.lower()


def _echo_fragment(user_text: str) -> str:
    """Короткая цитата начала сообщения для «живого» эха."""
    text = re.sub(r"\s+", " ", user_text).strip()
    if len(text) > 60:
        text = text[:60].rsplit(" ", 1)[0] + "…"
    return f" — «{text}»" if text else ""


def _offline_reflection(messages: list[dict[str, Any]]) -> str:
    """Детерминированная рефлексия: частотный анализ последних реплик."""
    from .text import content_words

    joined = " ".join(m.get("content", "") for m in messages
                      if m.get("role") in {"user", "assistant"})
    words = [w for w in content_words(joined) if len(w) > 3]
    freq: dict[str, int] = {}
    for w in words:
        freq[w] = freq.get(w, 0) + 1
    top = sorted(freq, key=freq.get, reverse=True)[:5]  # type: ignore[arg-type]
    if not top:
        return "Пока мало материала для выводов — продолжаю наблюдать."
    return ("Замечаю, что в разговоре часто звучит: " + ", ".join(top) +
            ". Стоит учитывать это в общении.")
