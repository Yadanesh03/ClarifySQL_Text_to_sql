"""The Groq fallback of the live app. No network: both APIs are faked."""

import json

import httpx2
import pytest
from pydantic import BaseModel

from app.config import ModelConfig
from app.llm.errors import LlmRequestError, LlmUnavailable
from app.llm.fallback import FallbackClient, quota_status
from app.llm.gemini import TransportError
from app.llm.groq import GroqTransport
from tests.llm_fakes import FakeClock, fake_client


class Shape(BaseModel):
    n: int


def pair(tmp_path, gemini, groq, *, clock=None, switch_below=2, **limits):
    clock = clock or FakeClock()
    primary = fake_client(tmp_path / "gemini", *gemini, clock=clock, **limits)
    backup = fake_client(tmp_path / "groq", *groq, clock=clock)
    backup.model = "backup-model"
    return FallbackClient(primary, backup, switch_below)


def ask(client, user="q"):
    parsed, replies = client.generate("s", user, Shape)
    return parsed.n, replies[-1].model


DOWN = [TransportError("503")] * 3


def test_gemini_answers_while_it_can(tmp_path):
    client = pair(tmp_path, [{"n": 1}], [])
    assert ask(client) == (1, "fake-model")
    assert quota_status(client)["using_fallback"] is False


def test_low_quota_switches_until_the_reset(tmp_path):
    clock = FakeClock()
    client = pair(tmp_path, [{"n": 1}, {"n": 2}, {"n": 5}], [{"n": 9}], clock=clock, rpd=3)
    assert [ask(client, q) for q in "abc"] == [(1, "fake-model"), (2, "fake-model"), (9, "backup-model")]
    assert client.model == "backup-model" and quota_status(client)["using_fallback"] is True
    clock.now += 24 * 3600
    assert ask(client, "d") == (5, "fake-model")


def test_an_outage_switches_until_the_reset(tmp_path):
    clock = FakeClock()
    client = pair(tmp_path, [*DOWN, {"n": 5}], [{"n": 7}, {"n": 8}], clock=clock)
    assert ask(client, "a") == (7, "backup-model")
    assert ask(client, "b") == (8, "backup-model")
    assert len(client.primary.transport.requests) == 3, "Gemini is left alone after it gave up"
    clock.now += 24 * 3600
    assert ask(client, "c") == (5, "fake-model")


def test_saved_gemini_replies_are_used_while_it_is_paused(tmp_path):
    client = pair(tmp_path, [{"n": 1}, *DOWN], [{"n": 7}])
    ask(client, "a")
    ask(client, "b")
    assert ask(client, "a") == (1, "fake-model")


def test_the_last_gemini_calls_are_used_when_groq_fails(tmp_path):
    client = pair(tmp_path, [{"n": 1}], DOWN, rpd=1)
    assert ask(client) == (1, "fake-model")


def test_both_down_is_reported(tmp_path):
    with pytest.raises(LlmUnavailable):
        ask(pair(tmp_path, DOWN, DOWN))


LIMITS = ModelConfig(rpm=1, tpm=1, rpd=1, structured_output=False, temperature=0, thinking_level="low")


def groq(status, body, headers=None):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content) if request.content else None)
        return httpx2.Response(status, json=body, headers=headers)

    return GroqTransport("key", 5, httpx2.MockTransport(handle)), seen


def test_groq_reply():
    transport, seen = groq(200, {"choices": [{"message": {"content": '{"n": 1}'}}],
                                 "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})
    reply = transport.send("m", LIMITS, "sys", "user", None)
    assert (reply.text, reply.input_tokens, reply.counted_tokens) == ('{"n": 1}', 10, 15)
    assert [m["content"] for m in seen[0]["messages"]] == ["sys", "user"]


def test_groq_errors():
    def send(*args):
        return groq(*args)[0].send("m", LIMITS, "s", "u", None)

    with pytest.raises(TransportError) as minute:
        send(429, {"error": {"message": "Limit reached on tokens per minute (TPM)"}}, {"retry-after": "7"})
    assert minute.value.retry_after == 7 and not minute.value.daily_limit
    with pytest.raises(TransportError) as day:
        send(429, {"error": {"message": "Limit reached on requests per day (RPD)"}})
    assert day.value.daily_limit
    with pytest.raises(LlmRequestError, match="401"):
        send(401, {"error": {"message": "Invalid API Key"}})
    broken = send(400, {"error": {"code": "json_validate_failed", "message": "x", "failed_generation": "{oops"}})
    assert broken.text == "{oops", "broken JSON is a reply and gets the normal retry"
    assert groq(404, {})[0].model_exists("m") is False
