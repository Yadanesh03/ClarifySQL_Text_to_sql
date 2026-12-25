import sqlite3
from datetime import datetime
from types import SimpleNamespace

import pytest
from google.genai import errors
from pydantic import BaseModel

from app.config import ModelConfig
from app.llm import gemini
from app.llm.errors import InvalidReply, LlmRequestError, LlmUnavailable, QuotaExhausted
from app.llm.gemini import TransportError
from app.llm.store import PACIFIC, Store
from tests.llm_fakes import FakeClock, fake_client


class Shape(BaseModel):
    n: int


def ask(client, user="question", **kwargs):
    return client.generate("system", user, Shape, **kwargs)


def test_reply_is_parsed_and_counted(tmp_path):
    client = fake_client(tmp_path, {"n": 1})
    parsed, [reply] = ask(client)
    assert parsed.n == 1
    assert (reply.input_tokens, reply.output_tokens, reply.cached) == (100, 20, False)
    assert client.remaining_today() == 999


def test_same_request_comes_from_the_cache_even_after_a_restart(tmp_path):
    ask(fake_client(tmp_path, {"n": 1}))
    client = fake_client(tmp_path)  # an empty script: any request would fail
    parsed, [reply] = ask(client)
    assert parsed.n == 1 and reply.cached
    assert client.remaining_today() == 999


@pytest.mark.parametrize("change", [{"temperature": 0.5}, {"thinking_level": "high"}])
def test_cache_key_includes_the_parameters(tmp_path, change):
    ask(fake_client(tmp_path, {"n": 1}))
    parsed, [reply] = ask(fake_client(tmp_path, {"n": 2}, **change))
    assert parsed.n == 2 and not reply.cached


def test_refresh_skips_reading_the_cache_but_updates_it(tmp_path):
    client = fake_client(tmp_path, {"n": 1}, {"n": 2})
    ask(client)
    assert ask(client, refresh=True)[0].n == 2
    assert ask(client)[0].n == 2


@pytest.mark.parametrize("bad", ["not json", "", '{"n": "x"}', "{}"])
def test_invalid_json_gets_one_retry_that_names_the_problem(tmp_path, bad):
    client = fake_client(tmp_path, bad, {"n": 3})
    parsed, replies = ask(client)
    assert parsed.n == 3 and len(replies) == 2
    assert "rejected" in client.transport.requests[1]["user"]


def test_two_invalid_replies_fail(tmp_path):
    client = fake_client(tmp_path, "no", "still no")
    with pytest.raises(InvalidReply) as error:
        ask(client)
    assert len(error.value.replies) == 2
    assert client.remaining_today() == 998


def test_without_structured_output_the_schema_goes_into_the_prompt(tmp_path):
    client = fake_client(tmp_path, 'Let me think.\n```json\n{"n": 4}\n```', structured_output=False)
    assert ask(client)[0].n == 4
    request = client.transport.requests[0]
    assert request["schema"] is None and "JSON schema" in request["system"]


def test_temporary_failures_are_retried_with_growing_waits(tmp_path):
    clock = FakeClock()
    client = fake_client(tmp_path, TransportError("503"), TransportError("503"), {"n": 1}, clock=clock)
    _, [reply] = ask(client)
    assert reply.failed_tries == 2
    assert 1 <= clock.slept[0] < 2 <= clock.slept[1] < 3
    assert client.remaining_today() == 997, "failed requests may count against the quota, so they are counted"


def test_the_wait_the_server_asks_for_is_respected(tmp_path):
    clock = FakeClock()
    ask(fake_client(tmp_path, TransportError("429", retry_after=17), {"n": 1}, clock=clock))
    assert clock.slept == [17]


def test_giving_up_is_reported_as_unavailable(tmp_path):
    client = fake_client(tmp_path, *[TransportError("503")] * 3)
    with pytest.raises(LlmUnavailable, match="not responding"):
        ask(client)


def test_a_refused_request_is_not_retried(tmp_path):
    client = fake_client(tmp_path, LlmRequestError("bad key"))
    with pytest.raises(LlmRequestError):
        ask(client)
    assert len(client.transport.requests) == 1


def test_requests_per_minute(tmp_path):
    clock = FakeClock()
    client = fake_client(tmp_path, *[{"n": 1}] * 5, clock=clock, rpm=2)
    for i in range(5):
        ask(client, f"question {i}")
    assert [round(s) for s in clock.slept] == [60, 60]


def test_tokens_per_minute(tmp_path):
    clock = FakeClock()
    client = fake_client(tmp_path, {"n": 1}, {"n": 1}, {"n": 1}, clock=clock, tpm=210)
    for i in range(3):  # each reply reports 100 input tokens
        ask(client, f"question {i}")
    assert [round(s) for s in clock.slept] == [60]


def test_a_request_larger_than_the_token_limit_does_not_wait_forever(tmp_path):
    client = fake_client(tmp_path, {"n": 1}, tpm=1)
    assert ask(client)[0].n == 1


def test_daily_limit_stops_before_sending_and_resets_at_midnight_pacific(tmp_path):
    clock = FakeClock(datetime(2026, 1, 10, 23, 0, tzinfo=PACIFIC).timestamp())
    client = fake_client(tmp_path, {"n": 1}, {"n": 2}, clock=clock, rpd=1)
    ask(client, "one")
    with pytest.raises(QuotaExhausted) as error:
        ask(client, "two")
    assert error.value.resets_at == datetime(2026, 1, 11, tzinfo=PACIFIC)
    assert len(client.transport.requests) == 1
    clock.now += 3601
    assert client.remaining_today() == 1
    assert ask(client, "two")[0].n == 2


def test_server_side_daily_limit_is_not_retried_and_is_remembered(tmp_path):
    client = fake_client(tmp_path, TransportError("429", daily_limit=True))
    with pytest.raises(QuotaExhausted):
        ask(client)
    assert client.remaining_today() == 0
    with pytest.raises(QuotaExhausted):
        ask(client, "another")
    assert len(client.transport.requests) == 1


def test_missing_model_is_a_clear_error(tmp_path):
    client = fake_client(tmp_path)
    client.check_model()
    client.model = "gone-model"
    with pytest.raises(LlmRequestError, match="gone-model.*config.toml"):
        client.check_model()


def api_error(code, status, *details):
    return errors.APIError(code, {"error": {"code": code, "status": status, "message": "m", "details": list(details)}})


def test_gemini_errors_are_translated():
    minute = gemini._translate(api_error(429, "RESOURCE_EXHAUSTED",
                                         {"violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel"}]},
                                         {"retryDelay": "34.5s"}))
    assert isinstance(minute, TransportError) and minute.retry_after == 34.5 and not minute.daily_limit
    day = gemini._translate(api_error(429, "RESOURCE_EXHAUSTED",
                                      {"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel"}]}))
    assert day.daily_limit
    assert isinstance(gemini._translate(api_error(503, "UNAVAILABLE")), TransportError)
    assert isinstance(gemini._translate(api_error(400, "INVALID_ARGUMENT")), LlmRequestError)


def test_thinking_text_is_left_out_of_the_reply():
    parts = [SimpleNamespace(text="hmm", thought=True), SimpleNamespace(text='{"n": 1}', thought=None)]
    response = SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(parts=parts))])
    assert gemini._text(response) == '{"n": 1}'
    assert gemini._text(SimpleNamespace(candidates=[])) == ""


def test_limits_are_counted_per_key_and_old_logs_are_upgraded(tmp_path):
    path, clock = tmp_path / "llm.sqlite", FakeClock()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE requests (id INTEGER PRIMARY KEY, model TEXT NOT NULL, at REAL NOT NULL, "
                   "tokens INTEGER NOT NULL, status TEXT NOT NULL)")
    db.close()
    limits = ModelConfig(rpm=100, tpm=1000, rpd=2, structured_output=True)
    first, second = (Store(path, clock, clock.sleep, account=name) for name in ("one", "two"))
    first.acquire("m", limits, 1)
    assert (first.remaining_today("m", limits), second.remaining_today("m", limits)) == (1, 2)
    second.put_reply("k", {"text": "x"})
    assert first.get_reply("k") == {"text": "x"}, "saved replies do not depend on the key"
