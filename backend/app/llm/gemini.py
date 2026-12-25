"""The only code that talks to the Gemini API. Turns SDK errors into TransportError."""

from dataclasses import dataclass

import httpx2
from google import genai
from google.genai import errors, types

from app.config import ModelConfig
from app.llm.errors import LlmRequestError


@dataclass(frozen=True)
class RawReply:
    text: str
    input_tokens: int | None
    output_tokens: int | None
    counted_tokens: int | None = None  # what counts towards the tokens-per-minute limit, if not the input alone


class TransportError(Exception):
    """A failed request that may work later."""

    def __init__(self, message: str, retry_after: float | None = None, daily_limit: bool = False):
        super().__init__(message)
        self.retry_after, self.daily_limit = retry_after, daily_limit


class GeminiTransport:
    def __init__(self, api_key: str, timeout_s: int):
        # The SDK's own retries are off: every request must go through the limiter and the counter.
        self._client = genai.Client(api_key=api_key, http_options=types.HttpOptions(
            timeout=timeout_s * 1000, retry_options=types.HttpRetryOptions(attempts=1)))

    def send(self, model: str, limits: ModelConfig, system: str, user: str, schema: dict | None) -> RawReply:
        config = types.GenerateContentConfig(system_instruction=system, temperature=limits.temperature)
        if limits.thinking_level:
            config.thinking_config = types.ThinkingConfig(thinking_level=limits.thinking_level.upper())
        if schema:
            config.response_mime_type = "application/json"
            config.response_json_schema = schema
        try:
            response = self._client.models.generate_content(model=model, contents=user, config=config)
        except errors.APIError as error:
            raise _translate(error) from error
        except httpx2.TransportError as error:
            raise TransportError(f"connection problem: {type(error).__name__}") from error
        usage = response.usage_metadata
        return RawReply(
            text=_text(response),
            input_tokens=usage and usage.prompt_token_count,
            output_tokens=usage and (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0),
        )

    def model_exists(self, model: str) -> bool:
        try:
            self._client.models.get(model=model)
            return True
        except errors.APIError as error:
            if error.code == 404:
                return False
            raise _translate(error) from error
        except httpx2.TransportError as error:
            raise TransportError(f"connection problem: {type(error).__name__}") from error


def _text(response) -> str:
    """The reply without thinking parts. Empty when the model was blocked or stopped before answering."""
    if not response.candidates or not response.candidates[0].content:
        return ""
    return "".join(p.text for p in response.candidates[0].content.parts or [] if p.text and not p.thought)


def _translate(error: errors.APIError) -> Exception:
    if error.code != 429 and error.code < 500:
        return LlmRequestError(f"Gemini refused the request ({error.code} {error.status}): {error.message}")
    details = error.details.get("error", {}).get("details", []) if isinstance(error.details, dict) else []
    retry_after, daily = None, False
    for item in details:
        if delay := item.get("retryDelay"):
            retry_after = float(delay.rstrip("s"))
        daily |= any("PerDay" in v.get("quotaId", "") for v in item.get("violations", []))
    return TransportError(f"{error.code} {error.status}", retry_after, daily)
