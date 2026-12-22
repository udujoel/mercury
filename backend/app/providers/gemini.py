"""
Live LLMProvider implementation backed by the Gemini API.

Structurally satisfies `app.core.providers.LLMProvider` (a runtime_checkable
Protocol) — no explicit inheritance required, just matching methods.

Get a key at https://aistudio.google.com/app/apikey, then put it in
backend/.env as:

    GEMINI_API_KEY=your-key-here

Never invent or hardcode a key. If GEMINI_API_KEY is unset, __init__ raises
immediately with that instruction rather than making a doomed network call.

**Why REST rather than the SDK.** `google-generativeai` is unmaintained and
cannot express a thinking level, and that setting is what separates a script
from a summary: every run from 2 December 2026 used zero thinking tokens and
briefings fell from 7.7 minutes to 3.4 (ROADMAP task 64).
`gemini_research.py` already talks to the same endpoint this way.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re

import httpx

from app.core.config import get_settings
from app.core.providers import ContentBlocked

logger = logging.getLogger(__name__)

# Free-tier AI Studio keys get 429 (rate limit) and occasionally 503
# (model overloaded) responses. Retry with exponential backoff rather than
# failing the whole generation run over a transient blip.
MAX_ATTEMPTS = 5
BASE_DELAY_S = 1.5

# The four adjustable harm categories, turned down as far as the API allows.
#
# Mercury reads the news to an adult who asked for it. A wire report of a
# strike on a train is DANGEROUS_CONTENT to a filter tuned for a general
# audience, and a briefing that silently omits the day's largest story
# because of it is not the product. So the categories that CAN be turned
# down are turned down.
#
# What this does not do — and the reason it is not the fix on its own — is
# stop `PROHIBITED_CONTENT`. That is a separate block reason with no
# corresponding harm category, so no threshold here reaches it, and it is what
# the 2026-09-15 failure was. This narrows the opening; `ContentBlocked` plus
# the caller's degradation is what survives what gets through it.
_SAFETY_SETTINGS = {
    "HARM_CATEGORY_HARASSMENT": "BLOCK_NONE",
    "HARM_CATEGORY_HATE_SPEECH": "BLOCK_NONE",
    "HARM_CATEGORY_SEXUALLY_EXPLICIT": "BLOCK_NONE",
    "HARM_CATEGORY_DANGEROUS_CONTENT": "BLOCK_NONE",
}


_BASE = "https://generativelanguage.googleapis.com/v1beta/models/{model}"

# Thinking plus a 1,000-word script can take well over a minute.
_TIMEOUT_S = 240.0

# The API's way of saying "no block reason", which is not a block.
_UNSPECIFIED = "BLOCK_REASON_UNSPECIFIED"


class GeminiAPIError(RuntimeError):
    """A non-200 answer. The status leads the message because `census` and
    the Actions log quote it to tell a spend cap from a wiring defect."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"{status} {message}")
        self.status = status


def _error_from(response: httpx.Response) -> GeminiAPIError:
    try:
        message = response.json()["error"]["message"]
    except Exception:
        message = response.reason_phrase or "no message"
    return GeminiAPIError(response.status_code, str(message)[:500])


def _text_of(data: dict) -> str:
    """The answer's text, or `ContentBlocked` when there is none.

    The check is on PARTS, not on the finish reason. A candidate can finish
    with STOP and carry no text at all (a model that spent its whole budget
    thinking does exactly that), and one that finished with OTHER can carry
    perfectly usable text. So: no text means a refusal, whatever reason is
    attached, and the reason is reported rather than interpreted.
    """
    block_reason = (data.get("promptFeedback") or {}).get("blockReason")
    if block_reason and block_reason != _UNSPECIFIED:
        raise ContentBlocked(block_reason, stage="prompt")

    candidates = data.get("candidates") or []
    if not candidates:
        # No candidates and no stated reason. Rare, and still a refusal from
        # the caller's point of view: there is no text, and asking again with
        # the same input is not indicated.
        raise ContentBlocked("no candidates returned", stage="prompt")

    parts = (candidates[0].get("content") or {}).get("parts") or []
    # Thought summaries arrive as parts too, and are not the answer.
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text:
        raise ContentBlocked(
            candidates[0].get("finishReason") or "no content returned",
            stage="response",
        )
    return text


def _wire_schema(schema: dict) -> dict:
    """The pipeline's schema in the API's spelling: type names upper-case."""

    def convert(node):
        if isinstance(node, dict):
            return {
                key: (
                    value.upper()
                    if key == "type" and isinstance(value, str)
                    # `properties` maps field NAMES to schemas, so a field
                    # called "type" (the critique has one) is a dict here.
                    else convert(value)
                )
                for key, value in node.items()
            }
        if isinstance(node, list):
            return [convert(value) for value in node]
        return node

    return convert(schema)


def _is_same_model(asked: str, served: str) -> bool:
    """The same model, or a dated or numbered build of it. Not a bare prefix:
    `gemini-3.5-flash-lite` starts with `gemini-3.5-flash`."""
    return (
        re.fullmatch(re.escape(asked) + r"(-(\d|preview|exp).*)?", served) is not None
    )


def _takes_thinking_level(model: str) -> bool:
    """Gemini 3 and later. Those also deprecate the sampling parameters, so
    one test decides both; the 2.x line knows neither."""
    return not model.startswith(("gemini-1", "gemini-2"))


def _generation_config(
    model: str,
    temperature: float,
    json_mode: bool,
    response_schema: dict | None,
    thinking_level: str = "",
) -> dict:
    """The single generation config a request uses.

    `responseMimeType` alone only ASKS the model for JSON; the schema is what
    constrains the decoder. Without one the model is free to emit a stray
    unescaped quote inside a string value, which lost the 2026-08-27 briefing.
    """
    config: dict = {}
    if _takes_thinking_level(model):
        if thinking_level:
            config["thinkingConfig"] = {"thinkingLevel": thinking_level}
    else:
        config["temperature"] = temperature
    if json_mode:
        config["responseMimeType"] = "application/json"
        if response_schema is not None:
            config["responseSchema"] = _wire_schema(response_schema)
    return config


class GeminiProvider:
    """LLMProvider backed by the Gemini generateContent endpoint."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        *,
        thinking_level: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        settings = get_settings()
        key = api_key if api_key is not None else settings.gemini_api_key
        if not key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Get a free key at "
                "https://aistudio.google.com/app/apikey and put it in "
                "backend/.env as GEMINI_API_KEY=... "
                "(GeminiProvider will not run without it — never fake a live run.)"
            )
        self._key = key
        self._model_name = model or settings.llm_model
        self._thinking_level = (
            settings.llm_thinking_level if thinking_level is None else thinking_level
        )
        self._transport = transport
        self._warned_substitution = False

    def _client(self) -> httpx.AsyncClient:
        # The key goes in a header, never `?key=`: a query string lands in
        # every access log, and httpx logs each URL at INFO.
        return httpx.AsyncClient(
            timeout=_TIMEOUT_S,
            transport=self._transport,
            headers={"x-goog-api-key": self._key},
        )

    def _body(
        self,
        system: str,
        prompt: str,
        temperature: float,
        json_mode: bool,
        response_schema: dict | None,
    ) -> dict:
        return {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": _generation_config(
                self._model_name,
                temperature,
                json_mode,
                response_schema,
                self._thinking_level,
            ),
            "safetySettings": [
                {"category": category, "threshold": threshold}
                for category, threshold in _SAFETY_SETTINGS.items()
            ],
        }

    def _log_usage(self, data: dict) -> None:
        usage = data.get("usageMetadata") or {}
        served = data.get("modelVersion") or "?"
        logger.info(
            "gemini usage: model=%s prompt_tokens=%s candidates_tokens=%s "
            "thinking_tokens=%s total_tokens=%s",
            served,
            usage.get("promptTokenCount", "?"),
            usage.get("candidatesTokenCount", "?"),
            usage.get("thoughtsTokenCount", 0),
            usage.get("totalTokenCount", "?"),
        )
        # Google can answer one model name with another. That is the likely
        # story of 2 December, and nothing here would have said so.
        if (
            served != "?"
            and not _is_same_model(self._model_name, served)
            and not self._warned_substitution
        ):
            self._warned_substitution = True
            logger.warning(
                "gemini answered %r with a different model, %r. The script "
                "may change length and quality; choose a model on purpose "
                "with LLM_MODEL.",
                self._model_name,
                served,
            )

    async def _post(self, body: dict) -> dict:
        async with self._client() as client:
            response = await client.post(
                _BASE.format(model=self._model_name) + ":generateContent", json=body
            )
        if response.status_code != 200:
            raise _error_from(response)
        return response.json()

    async def complete(
        self,
        system: str,
        prompt: str,
        *,
        temperature: float = 0.85,
        json_mode: bool = False,
        response_schema: dict | None = None,
    ) -> str:
        body = self._body(system, prompt, temperature, json_mode, response_schema)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                data = await self._post(body)
                self._log_usage(data)
                return _text_of(data)
            except ContentBlocked as blocked:
                # A refused PROMPT is final: the filter read the input and
                # said no, so the backoff below would spend five attempts
                # and ~7s to be refused five times. An empty RESPONSE is
                # often just a bad roll, and one cheap retry is far better
                # than the caller giving up a whole segment for it.
                if not blocked.worth_retrying or attempt == MAX_ATTEMPTS:
                    raise
                why = f"returned no text ({blocked.reason})"
            except GeminiAPIError as exc:
                if exc.status not in (429, 503) or attempt == MAX_ATTEMPTS:
                    raise
                why = str(exc.status)
            except httpx.TransportError as exc:
                # A dropped connection is worth another go. A timeout is
                # not worth five: each one costs four minutes of a run that
                # has to finish inside twenty.
                if attempt >= (
                    2 if isinstance(exc, httpx.TimeoutException) else MAX_ATTEMPTS
                ):
                    raise
                why = type(exc).__name__
            delay = BASE_DELAY_S * (2 ** (attempt - 1)) + random.uniform(0, 0.5)
            logger.warning(
                "gemini %s on attempt %d/%d, retrying in %.1fs",
                why,
                attempt,
                MAX_ATTEMPTS,
                delay,
            )
            await asyncio.sleep(delay)
        raise AssertionError("unreachable: the loop returns or raises")

    async def stream(self, system: str, prompt: str, *, temperature: float = 0.85):
        """Yields text chunks as they are generated."""
        body = self._body(system, prompt, temperature, False, None)
        url = _BASE.format(model=self._model_name) + ":streamGenerateContent?alt=sse"
        async with (
            self._client() as client,
            client.stream("POST", url, json=body) as response,
        ):
            if response.status_code != 200:
                await response.aread()
                raise _error_from(response)
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                for candidate in json.loads(line[5:]).get("candidates") or []:
                    for part in (candidate.get("content") or {}).get("parts") or []:
                        if part.get("text") and not part.get("thought"):
                            yield part["text"]
