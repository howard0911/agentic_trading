"""Tiered structured-output LLM client: Groq Free API primary -> Gemini secondary."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Generic, TypeVar

import httpx
from google import genai
from google.genai import types
from pydantic import BaseModel

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# Gemini Flash standard token pricing (USD per 1M tokens)
GEMINI_INPUT_PER_M = 0.30
GEMINI_OUTPUT_PER_M = 2.50

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"


@dataclass(frozen=True)
class LlmCallResult(Generic[T]):
    parsed: T
    model_used: str
    input_tokens: int
    output_tokens: int
    cost_usd: float


def estimate_gemini_cost_usd(input_tokens: int, output_tokens: int) -> float:
    """Calculate estimated USD cost for a Gemini Flash call."""
    cost = (
        (input_tokens / 1_000_000.0) * GEMINI_INPUT_PER_M
        + (output_tokens / 1_000_000.0) * GEMINI_OUTPUT_PER_M
    )
    return round(cost, 6)


class GroqStructuredClient:
    """Async Groq OpenAI-compatible client enforcing Pydantic JSON output (Free Tier = $0)."""

    def __init__(self, api_key: str, model: str) -> None:
        self._api_key = api_key.strip()
        self._model = model.strip()

    @property
    def enabled(self) -> bool:
        return bool(self._api_key)

    @property
    def model(self) -> str:
        return self._model

    async def generate_structured(
        self,
        system_instruction: str,
        user_prompt: str,
        response_model: type[T],
    ) -> LlmCallResult[T]:
        if not self._api_key:
            raise RuntimeError("GROQ_API_KEY is not configured in backend/.env")

        schema_json = json.dumps(response_model.model_json_schema(), ensure_ascii=False)
        full_system = (
            f"{system_instruction}\n"
            f"Return ONLY a valid JSON object matching this exact JSON Schema (no markdown fences):\n"
            f"{schema_json}"
        )

        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                GROQ_CHAT_URL,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self._model,
                    "temperature": 0.2,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": full_system},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"Groq HTTP {resp.status_code}: {resp.text[:240]}"
                )
            payload = resp.json()

        choices = payload.get("choices") or []
        if not choices:
            raise RuntimeError("Groq returned empty choices")
        raw_text = str(choices[0].get("message", {}).get("content") or "").strip()
        if not raw_text:
            raise RuntimeError("Groq returned empty content")

        parsed = response_model.model_validate_json(raw_text)
        usage = payload.get("usage") or {}
        input_tokens = int(usage.get("prompt_tokens") or 0)
        output_tokens = int(usage.get("completion_tokens") or 0)
        return LlmCallResult(
            parsed=parsed,
            model_used=f"groq/{self._model}",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=0.0,
        )


class GeminiStructuredClient:
    """Async Google GenAI client enforcing Pydantic JSON output."""

    def __init__(self, api_key: str, model: str) -> None:
        self._api_key = api_key.strip()
        self._model = model.strip()
        self._client = genai.Client(api_key=self._api_key) if self._api_key else None

    @property
    def enabled(self) -> bool:
        return self._client is not None

    @property
    def model(self) -> str:
        return self._model

    async def generate_structured(
        self,
        system_instruction: str,
        user_prompt: str,
        response_model: type[T],
    ) -> LlmCallResult[T]:
        if self._client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured in backend/.env")

        response = await self._client.aio.models.generate_content(
            model=self._model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                response_mime_type="application/json",
                response_schema=response_model,
                temperature=0.2,
            ),
        )
        raw_text = response.text
        if not raw_text:
            raise RuntimeError(f"Empty JSON response from {self._model}")

        parsed = response_model.model_validate_json(raw_text)
        usage = response.usage_metadata
        input_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        cand_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
        thought_tokens = int(getattr(usage, "thoughts_token_count", 0) or 0)
        output_tokens = cand_tokens + thought_tokens
        cost_usd = estimate_gemini_cost_usd(input_tokens, output_tokens)
        return LlmCallResult(
            parsed=parsed,
            model_used=f"gemini/{self._model}",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
        )


class TieredLlmClient:
    """Routes calls to Groq Free API first, falling back to Gemini on rate-limit or error."""

    def __init__(
        self,
        groq: GroqStructuredClient,
        gemini: GeminiStructuredClient,
    ) -> None:
        self._groq = groq
        self._gemini = gemini

    @property
    def enabled(self) -> bool:
        return self._groq.enabled or self._gemini.enabled

    @property
    def groq_enabled(self) -> bool:
        return self._groq.enabled

    @property
    def gemini_enabled(self) -> bool:
        return self._gemini.enabled

    @property
    def model(self) -> str:
        if self._groq.enabled:
            return f"groq/{self._groq.model}"
        return f"gemini/{self._gemini.model}"

    async def generate_structured(
        self,
        system_instruction: str,
        user_prompt: str,
        response_model: type[T],
    ) -> LlmCallResult[T]:
        last_error: Exception | None = None

        if self._groq.enabled:
            try:
                return await self._groq.generate_structured(
                    system_instruction, user_prompt, response_model
                )
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "Groq call failed, falling back to Gemini",
                    extra={"groq_model": self._groq.model, "error": str(exc)},
                )

        if self._gemini.enabled:
            return await self._gemini.generate_structured(
                system_instruction, user_prompt, response_model
            )

        if last_error is not None:
            raise last_error
        raise RuntimeError("Neither GROQ_API_KEY nor GEMINI_API_KEY is configured in backend/.env")
