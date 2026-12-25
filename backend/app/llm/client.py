"""Every LLM call goes through LlmClient: cache, rate limits, retries, call log and JSON validation."""

import hashlib
import json
import logging
import random
import time
from dataclasses import asdict, dataclass, replace

from pydantic import BaseModel, ValidationError

from app.config import ROOT, LlmConfig, get_config, get_secrets
from app.llm.errors import InvalidReply, LlmRequestError, LlmUnavailable, QuotaExhausted
from app.llm.gemini import GeminiTransport, TransportError
from app.llm.store import Store

log = logging.getLogger(__name__)

STORE_PATH = ROOT / ".cache" / "llm.sqlite"
MAX_BACKOFF_S = 60.0


@dataclass(frozen=True)
class Reply:
    text: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    latency_s: float  # the successful request alone: no rate-limit waiting, backoff or failed tries
    cached: bool = False
    failed_tries: int = 0


class LlmClient:
    def __init__(self, transport, store: Store, config: LlmConfig, model: str | None = None):
        self.transport, self.store, self.config = transport, store, config
        self.model = model or config.model
        if self.model not in config.models:
            raise LlmRequestError(f"No limits are configured for {self.model!r} in config.toml.")
        self.limits = config.models[self.model]

    def remaining_today(self) -> int:
        return self.store.remaining_today(self.model, self.limits)

    def check_model(self) -> None:
        """Raise a clear error if the key cannot use the configured model. Uses no generation quota."""
        try:
            exists = self.transport.model_exists(self.model)
        except TransportError as error:
            raise LlmUnavailable(f"Could not check whether {self.model} exists: {error}.") from error
        if not exists:
            raise LlmRequestError(f"Model {self.model!r} is not available for this Gemini key. Change it in config.toml.")

    def generate[T: BaseModel](self, system: str, user: str, schema: type[T],
                               refresh: bool = False) -> tuple[T, list[Reply]]:
        """Ask for JSON of the given shape, with one retry if the reply does not fit it.

        `refresh` skips reading the cache, for measuring the live API.
        """
        system, json_schema = self._prepare(system, schema)
        replies, prompt = [], user
        for _ in range(2):
            reply = self._complete(system, prompt, json_schema, refresh)
            replies.append(reply)
            try:
                return schema.model_validate_json(extract_json(reply.text)), replies
            except ValidationError as error:
                problem = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'reply'}: {e['msg']}" for e in error.errors()[:5])
                log.warning("invalid JSON from %s: %s", self.model, problem)
                prompt = f"{user}\n\nYour previous reply was rejected ({problem}). Reply again with valid JSON."
        raise InvalidReply("The model did not return a usable reply, even after one retry.", replies)

    def is_cached(self, system: str, user: str, schema: type[BaseModel]) -> bool:
        system, json_schema = self._prepare(system, schema)
        return self.store.get_reply(self._key(system, user, json_schema)) is not None

    def _prepare(self, system: str, schema: type[BaseModel]) -> tuple[str, dict | None]:
        """Where the JSON schema goes: into the API request or, if the model cannot do that, into the prompt."""
        json_schema = schema.model_json_schema()
        if self.limits.structured_output:
            return system, json_schema
        return (f"{system}\n\nReply with one JSON object and nothing else: no Markdown, no explanation. "
                f"It must follow this JSON schema:\n{json.dumps(json_schema)}"), None

    def _key(self, system: str, user: str, schema: dict | None) -> str:
        request = [self.model, self.limits.temperature, self.limits.thinking_level, system, user, schema]
        return hashlib.sha256(json.dumps(request).encode()).hexdigest()

    def _complete(self, system: str, user: str, schema: dict | None, refresh: bool) -> Reply:
        key = self._key(system, user, schema)
        if not refresh and (saved := self.store.get_reply(key)):
            return replace(Reply(**saved), cached=True)
        reply = self._send(system, user, schema)
        self.store.put_reply(key, asdict(reply))
        return reply

    def _send(self, system: str, user: str, schema: dict | None) -> Reply:
        estimate = (len(system) + len(user) + len(json.dumps(schema or ""))) // 3
        for attempt in range(self.config.max_attempts):
            request_id = self.store.acquire(self.model, self.limits, estimate)
            started = time.perf_counter()
            try:
                raw = self.transport.send(self.model, self.limits, system, user, schema)
            except TransportError as error:
                log.warning("%s failed (try %d of %d): %s", self.model, attempt + 1, self.config.max_attempts, error)
                self.store.finish(request_id, "daily_limit" if error.daily_limit else "failed")
                if error.daily_limit:
                    raise QuotaExhausted(self.model, self.store.reset_time()) from error
                if attempt + 1 == self.config.max_attempts:
                    raise LlmUnavailable(f"{self.model} is not responding ({error}). Try again in a minute.") from error
                self.store.sleep(min(MAX_BACKOFF_S, max(error.retry_after or 0, 2 ** attempt + random.random())))
                continue
            except Exception:
                self.store.finish(request_id, "refused")
                raise
            latency = time.perf_counter() - started
            self.store.finish(request_id, "ok", raw.counted_tokens or raw.input_tokens)
            log.info("%s: %s input tokens, %s output tokens, %.1fs",
                     self.model, raw.input_tokens, raw.output_tokens, latency)
            return Reply(raw.text, self.model, raw.input_tokens, raw.output_tokens, latency, failed_tries=attempt)
        raise AssertionError("unreachable: max_attempts is at least 1")


def extract_json(text: str) -> str:
    """Drop anything around the JSON object, such as a Markdown fence or stray thinking text."""
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if 0 <= start < end else text


def fingerprint(key: str) -> str:
    """Tells keys apart in the request log without revealing them."""
    return hashlib.sha256(key.encode()).hexdigest()[:8]


def create_client(model: str | None = None) -> LlmClient:
    key = get_secrets().gemini_api_key
    if not key or not key.get_secret_value():
        raise LlmRequestError("No Gemini key found. Set GEMINI_API_KEY in .env.")
    config = get_config().llm
    store = Store(STORE_PATH, account=fingerprint(key.get_secret_value()))
    return LlmClient(GeminiTransport(key.get_secret_value(), config.timeout_s), store, config, model)
