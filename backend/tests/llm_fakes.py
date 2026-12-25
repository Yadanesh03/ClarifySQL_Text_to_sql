"""A mocked LLM and clock, so that no unit test ever uses the network or the daily quota."""

import json

from app.config import LlmConfig, ModelConfig
from app.llm.client import LlmClient
from app.llm.gemini import RawReply
from app.llm.store import Store

MODEL = "fake-model"


class FakeClock:
    def __init__(self, now: float = 1_780_000_000.0):
        self.now, self.slept = now, []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class FakeTransport:
    """Plays back replies in order: a dict (sent as JSON), a string (sent as is) or an exception (raised)."""

    def __init__(self, *script):
        self.script, self.requests = list(script), []

    def send(self, model, limits, system, user, schema) -> RawReply:
        self.requests.append({"model": model, "system": system, "user": user, "schema": schema})
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return RawReply(step if isinstance(step, str) else json.dumps(step), 100, 20)

    def model_exists(self, model) -> bool:
        return model == MODEL


def fake_client(folder, *script, clock: FakeClock | None = None, max_attempts: int = 3, **limits) -> LlmClient:
    clock = clock or FakeClock()
    model = ModelConfig(**({"rpm": 100, "tpm": 1_000_000, "rpd": 1000, "structured_output": True} | limits))
    config = LlmConfig(model=MODEL, timeout_s=1, max_attempts=max_attempts, models={MODEL: model})
    return LlmClient(FakeTransport(*script), Store(folder / "llm.sqlite", clock, clock.sleep), config)
