"""The LLM client of the live app: Gemini, with Groq taking over when Gemini cannot answer."""

import logging
from datetime import datetime

from pydantic import BaseModel

from app.config import LlmConfig, get_config, get_secrets
from app.llm.client import STORE_PATH, LlmClient, Reply, create_client
from app.llm.errors import LlmError, LlmUnavailable
from app.llm.groq import GroqTransport
from app.llm.store import Store

log = logging.getLogger(__name__)

FALLBACK_ATTEMPTS = 2


class FallbackClient:
    """Looks like an LlmClient. Every Reply names the model that wrote it, so a switch is always visible."""

    def __init__(self, primary: LlmClient, fallback: LlmClient, switch_below: int):
        self.primary, self.fallback, self.switch_below = primary, fallback, switch_below
        self.paused_until: datetime | None = None  # Gemini stopped answering: leave it alone until its reset

    @property
    def model(self) -> str:
        return (self.primary if self._primary_is_usable() else self.fallback).model

    def _primary_is_usable(self) -> bool:
        paused = self.paused_until and self.primary.store.clock() < self.paused_until.timestamp()
        return not paused and self.primary.remaining_today() >= self.switch_below

    def generate[T: BaseModel](self, system: str, user: str, schema: type[T],
                               refresh: bool = False) -> tuple[T, list[Reply]]:
        # A saved Gemini reply costs no quota, so it is used even when Gemini is paused.
        if self._primary_is_usable() or (not refresh and self.primary.is_cached(system, user, schema)):
            try:
                return self.primary.generate(system, user, schema, refresh)
            except LlmUnavailable as error:
                self.paused_until = self.primary.store.reset_time()
                log.warning("switching to %s until %s: %s", self.fallback.model, self.paused_until, error)
                return self.fallback.generate(system, user, schema, refresh)
        try:
            return self.fallback.generate(system, user, schema, refresh)
        except LlmError as error:
            # The last few Gemini calls are better than no answer.
            log.warning("%s cannot answer either: %s", self.fallback.model, error)
            return self.primary.generate(system, user, schema, refresh)

    def check_model(self) -> None:
        self.primary.check_model()
        self.fallback.check_model()


def create_live_client() -> LlmClient | FallbackClient:
    primary, config, key = create_client(), get_config().llm, get_secrets().groq_api_key
    if not config.fallback or not key or not key.get_secret_value():
        return primary
    limits = config.fallback
    own = LlmConfig(model=limits.model, timeout_s=config.timeout_s, max_attempts=FALLBACK_ATTEMPTS,
                    models={limits.model: limits})
    fallback = LlmClient(GroqTransport(key.get_secret_value(), config.timeout_s), Store(STORE_PATH), own)
    return FallbackClient(primary, fallback, limits.switch_below)


def quota_status(client: LlmClient | FallbackClient) -> dict:
    """What the user interface shows about the model in use."""
    primary = client.primary if isinstance(client, FallbackClient) else client
    status = {"model": client.model, "using_fallback": client.model != primary.model,
              "primary_model": primary.model, "remaining": primary.remaining_today(), "daily_limit": primary.limits.rpd,
              "resets_at": primary.store.reset_time().isoformat(), "fallback_model": None, "fallback_remaining": None}
    if isinstance(client, FallbackClient):
        status |= {"fallback_model": client.fallback.model, "fallback_remaining": client.fallback.remaining_today()}
    return status
