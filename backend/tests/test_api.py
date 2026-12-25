"""The HTTP layer, with a mocked LLM and the real database."""

import json

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import api, benchmark_results
from app.config import get_secrets
from app.engine.session import Sessions
from app.llm.errors import LlmRequestError
from app.llm.gemini import TransportError
from tests.engine_fakes import analysis, reading
from tests.llm_fakes import fake_client
from tests.test_clarify import ACTIVE, QUESTION


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Start the app with a scripted LLM. Conversations it creates are deleted afterwards."""
    created, clients = [], []
    original = Sessions.create

    def create(self):
        created.append(original(self))
        return created[-1]

    monkeypatch.setattr(Sessions, "create", create)

    def make(*script, **limits):
        monkeypatch.setattr(api, "create_live_client", lambda: fake_client(tmp_path, *script, **limits))
        client = TestClient(api.app, base_url="http://127.0.0.1")
        client.__enter__()
        clients.append(client)
        return client, client.post("/api/conversations").json()["id"]

    yield make
    for client in clients:
        client.__exit__(None, None, None)
    monkeypatch.undo()
    with psycopg.connect(get_secrets().database_admin_url) as conn:
        conn.execute("DELETE FROM app.conversations WHERE conversation_id = ANY(%s)", [created])


def ask(client, conversation, question=QUESTION, **extra):
    return client.post(f"/api/conversations/{conversation}/questions", json={"question": question, **extra})


def reply(client, turn, **body):
    return client.post(f"/api/clarifications/{turn['clarifications'][-1]['id']}/reply", json=body)


def test_question_clarification_answer_and_refresh(start):
    client, conversation = start(ACTIVE)
    turn = ask(client, conversation).json()
    assert turn["status"] == "waiting" and len(turn["clarifications"][0]["options"]) == 3
    done = reply(client, turn, option_id="account_status").json()
    assert done["answer"]["text"].startswith("N: ") and done["answer"]["models"] == ["fake-model"]
    assert client.get(f"/api/conversations/{conversation}").json()["turns"] == [done]


def test_an_old_option_gets_a_clear_message(start):
    client, conversation = start(ACTIVE)
    turn = ask(client, conversation).json()
    reply(client, turn, best_guess=True)
    second = reply(client, turn, option_id="recent_order")
    assert second.status_code == 409
    assert second.json()["code"] == "clarification_closed" and "already answered" in second.json()["message"]


def test_values_are_plain_json_and_rows_are_capped(start):
    sql = "SELECT order_id, order_date, NULL AS nothing, 1.5 AS price FROM orders ORDER BY order_id"
    client, conversation = start(analysis(reading(sql)), {"answer": "Many orders."})
    answer = ask(client, conversation, "list the orders").json()["answer"]
    assert len(answer["rows"]) == 200 and answer["row_count"] == 20000 and answer["rows_capped"] is True
    assert answer["rows"][0][2:] == [None, 1.5] and len(answer["rows"][0][1]) == 10


def test_quota_exhausted(start):
    client, conversation = start(TransportError("429", daily_limit=True))
    response = ask(client, conversation)
    assert response.status_code == 429 and response.json()["code"] == "quota_exhausted" and response.json()["resets_at"]
    assert client.get("/api/status").json()["remaining"] == 0


def test_llm_outage(start):
    client, conversation = start(*[TransportError("503")] * 3)
    response = ask(client, conversation)
    assert response.status_code == 503 and response.json()["code"] == "llm_unavailable"


def test_database_outage(start, monkeypatch):
    client, conversation = start()

    def refuse(*args, **kwargs):
        raise psycopg.OperationalError("password=secret connection refused")

    monkeypatch.setattr("app.engine.session.psycopg.connect", refuse)
    response = client.get(f"/api/conversations/{conversation}")
    assert response.status_code == 503 and "secret" not in response.text


@pytest.mark.parametrize("body", [{"question": " "}, {"question": "x" * 1001}, {}])
def test_bad_questions(start, body):
    client, conversation = start()
    assert client.post(f"/api/conversations/{conversation}/questions", json=body).status_code == 422


def test_unknown_conversation(start):
    client, _ = start()
    assert client.get("/api/conversations/00000000-0000-0000-0000-000000000000").status_code == 404


def test_a_missing_model_is_reported_not_hidden(monkeypatch):
    def broken():
        raise LlmRequestError("Model 'x' is not available for this Gemini key.")

    monkeypatch.setattr(api, "create_live_client", broken)
    with TestClient(api.app, base_url="http://127.0.0.1") as client:
        response = client.get("/api/status")
    assert response.status_code == 503 and "Model 'x' is not available" in response.json()["message"]


def test_other_host_names_are_refused(start):
    client, _ = start()
    assert client.get("/api/status", headers={"Host": "evil.example"}).status_code == 400


def test_benchmark_not_run_and_done(start, monkeypatch, tmp_path):
    client, _ = start()
    path = tmp_path / "results.json"
    monkeypatch.setattr(api, "load_results", lambda: benchmark_results.load_results(path))
    assert client.get("/api/benchmark").json() == {"status": "not_run"}
    saved = {"split": "test", "model": "m", "finished_at": "2026-01-01", "git_commit": "abc", "prompt_version": "1",
             "questions": {"clear": 1}, "systems": {}, "differences": [], "limitations": []}
    path.write_text(json.dumps(saved), encoding="utf-8")
    assert client.get("/api/benchmark").json() == {"status": "done", "results": saved}
    path.write_text("{}", encoding="utf-8")
    assert client.get("/api/benchmark").json()["code"] == "bad_results"
