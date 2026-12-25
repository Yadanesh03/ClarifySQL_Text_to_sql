"""The Groq API, used by the live app as a fallback. Same interface as GeminiTransport."""

import httpx2

from app.config import ModelConfig
from app.llm.errors import LlmRequestError
from app.llm.gemini import RawReply, TransportError

BASE_URL = "https://api.groq.com/openai/v1"


class GroqTransport:
    def __init__(self, api_key: str, timeout_s: int, transport: httpx2.BaseTransport | None = None):
        self._client = httpx2.Client(base_url=BASE_URL, timeout=timeout_s, transport=transport,
                                     headers={"Authorization": f"Bearer {api_key}"})

    def send(self, model: str, limits: ModelConfig, system: str, user: str, schema: dict | None) -> RawReply:
        body = {"model": model, "temperature": limits.temperature, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if limits.thinking_level:
            body["reasoning_effort"] = limits.thinking_level
        response = self._request("POST", "/chat/completions", json=body)
        if response.status_code == 400:
            error = _error(response)
            if error.get("code") == "json_validate_failed":
                # The model wrote broken JSON. That is a reply, and it gets the usual one retry.
                return RawReply(error.get("failed_generation") or "", None, None)
        _raise_for(response)
        data = response.json()
        usage = data.get("usage") or {}
        return RawReply(data["choices"][0]["message"].get("content") or "", usage.get("prompt_tokens"),
                        usage.get("completion_tokens"), counted_tokens=usage.get("total_tokens"))

    def model_exists(self, model: str) -> bool:
        response = self._request("GET", f"/models/{model}")
        if response.status_code == 404:
            return False
        _raise_for(response)
        return True

    def _request(self, method: str, path: str, **kwargs) -> httpx2.Response:
        try:
            return self._client.request(method, path, **kwargs)
        except httpx2.TransportError as error:
            raise TransportError(f"connection problem: {type(error).__name__}") from error


def _error(response: httpx2.Response) -> dict:
    try:
        return response.json().get("error") or {}
    except ValueError:
        return {}


def _raise_for(response: httpx2.Response) -> None:
    if response.is_success:
        return
    message = _error(response).get("message", "")
    if response.status_code == 429 or response.status_code >= 500:
        try:
            retry_after = float(response.headers.get("retry-after", ""))
        except ValueError:
            retry_after = None
        # Groq names the limit in the text, for example "on requests per day (RPD)".
        daily = "per day" in message
        raise TransportError(f"{response.status_code} from Groq", retry_after, daily_limit=daily)
    raise LlmRequestError(f"Groq refused the request ({response.status_code}): {message}")
