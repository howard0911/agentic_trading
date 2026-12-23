"""Tiered structured-output LLM client: Groq Free multi-model rotation -> Gemini secondary."""

from __future__ import annotations

import json
import logging
import re
import time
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

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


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


def _extract_json_text(raw: str) -> str:
    """Strip optional reasoning tags or markdown code fences from model JSON output."""
    cleaned = _THINK_RE.sub("", raw).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


class GroqStructuredClient:
    """Async Groq client with multi-model free-tier rotation and 429 cooldown tracking."""

    def __init__(
        self,
        api_key: str,
        model: str,
        fallback_models: list[str] | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        primary = model.strip()
        ordered: list[str] = []
        for candidate in [primary, *(fallback_models or [])]:
            name = candidate.strip()
            if name and name not in ordered:
                ordered.append(name)
        self._models = ordered
        self._cooldown_until: dict[str, float] = {}

    @property
    def enabled(self) -> bool:
        return bool(self._api_key and self._models)

    @property
    def model(self) -> str:
        active = self._available_models()
        return active[0] if active else (self._models[0] if self._models else "")

    @property
    def has_available_model(self) -> bool:
        return bool(self._api_key and self._available_models())

    def _available_models(self) -> list[str]:
        now = time.monotonic()
        return [m for m in self._models if self._cooldown_until.get(m, 0.0) <= now]

    async def generate_structured(
        self,
        system_instruction: str,
        user_prompt: str,
        response_model: type[T],
    ) -> LlmCallResult[T]:
        if not self._api_key:
            raise RuntimeError("GROQ_API_KEY is not configured in backend/.env")

        candidates = self._available_models()
        if not candidates:
            raise RuntimeError("All Groq free models are currently cooling down after HTTP 429.")

        schema_json = json.dumps(response_model.model_json_schema(), ensure_ascii=False)
        full_system = (
            f"{system_instruction}\n"
            f"Return ONLY a valid JSON object matching this exact JSON Schema (no markdown fences):\n"
            f"{schema_json}"
        )

        last_err: Exception | None = None
        async with httpx.AsyncClient(timeout=25.0) as client:
            for model_name in candidates:
                try:
                    resp = await client.post(
                        GROQ_CHAT_URL,
                        headers={
                            "Authorization": f"Bearer {self._api_key}",
                            "Content-Type": "application/json",
                        },
                        json={
                            "model": model_name,
                            "temperature": 0.2,
                            "response_format": {"type": "json_object"},
                            "messages": [
                                {"role": "system", "content": full_system},
                                {"role": "user", "content": user_prompt},
                            ],
                        },
                    )
                    if resp.status_code == 429:
                        retry_raw = resp.headers.get("retry-after", "600")
                        try:
                            cooldown_sec = max(60.0, min(3600.0, float(retry_raw)))
                        except ValueError:
                            cooldown_sec = 600.0
                        self._cooldown_until[model_name] = time.monotonic() + cooldown_sec
                        logger.info(
                            "Groq model hit 429; cooling down and rotating",
                            extra={"model": model_name, "cooldown_sec": int(cooldown_sec)},
                        )
                        last_err = RuntimeError(f"Groq HTTP 429 ({model_name}): {resp.text[:180]}")
                        continue
                    if resp.status_code >= 400:
                        last_err = RuntimeError(
                            f"Groq HTTP {resp.status_code} ({model_name}): {resp.text[:240]}"
                        )
                        continue

                    payload = resp.json()
                    choices = payload.get("choices") or []
                    if not choices:
                        last_err = RuntimeError(f"Groq ({model_name}) returned empty choices")
                        continue
                    raw_text = str(choices[0].get("message", {}).get("content") or "").strip()
                    if not raw_text:
                        last_err = RuntimeError(f"Groq ({model_name}) returned empty content")
                        continue

                    parsed = response_model.model_validate_json(_extract_json_text(raw_text))
                    usage = payload.get("usage") or {}
                    input_tokens = int(usage.get("prompt_tokens") or 0)
                    output_tokens = int(usage.get("completion_tokens") or 0)
                    return LlmCallResult(
                        parsed=parsed,
                        model_used=f"groq/{model_name}",
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        cost_usd=0.0,
                    )
                except Exception as exc:
                    last_err = exc
                    continue

        if last_err is not None:
            raise last_err
        raise RuntimeError("No Groq model succeeded")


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

        parsed = response_model.model_validate_json(_extract_json_text(raw_text))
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
    """Routes calls to Groq Free multi-model pool first, falling back to Gemini on exhaustion."""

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
        if self._groq.has_available_model:
            return f"groq/{self._groq.model}"
        if self._gemini.enabled:
            return f"gemini/{self._gemini.model}"
        return f"groq/{self._groq.model}"

    async def generate_structured(
        self,
        system_instruction: str,
        user_prompt: str,
        response_model: type[T],
    ) -> LlmCallResult[T]:
        last_error: Exception | None = None

        if self._groq.has_available_model:
            try:
                return await self._groq.generate_structured(
                    system_instruction, user_prompt, response_model
                )
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "Groq pool exhausted or failed, falling back to Gemini",
                    extra={"groq_model": self._groq.model, "error": str(exc)},
                )

        if self._gemini.enabled:
            return await self._gemini.generate_structured(
                system_instruction, user_prompt, response_model
            )

        if last_error is not None:
            raise last_error
        raise RuntimeError("Neither GROQ_API_KEY nor GEMINI_API_KEY is configured in backend/.env")
