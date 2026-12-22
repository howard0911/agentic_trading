"""Google GenAI (gemini-2.5-flash) structured-output wrapper with token cost tracking."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

# Gemini 2.5 Flash standard token pricing (USD per 1M tokens)
GEMINI_25_FLASH_INPUT_PER_M = 0.30
GEMINI_25_FLASH_OUTPUT_PER_M = 2.50


@dataclass(frozen=True)
class LlmCallResult(Generic[T]):
    parsed: T
    input_tokens: int
    output_tokens: int
    cost_usd: float


def estimate_cost_usd(input_tokens: int, output_tokens: int) -> float:
    """Calculate USD cost for a Gemini 2.5 Flash call."""
    cost = (
        (input_tokens / 1_000_000.0) * GEMINI_25_FLASH_INPUT_PER_M
        + (output_tokens / 1_000_000.0) * GEMINI_25_FLASH_OUTPUT_PER_M
    )
    return round(cost, 6)


class GeminiStructuredClient:
    """Async wrapper enforcing Pydantic JSON output from Gemini 2.5 Flash."""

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
        """Call Gemini and validate response strictly against response_model."""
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
        cost_usd = estimate_cost_usd(input_tokens, output_tokens)
        return LlmCallResult(
            parsed=parsed,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
        )
