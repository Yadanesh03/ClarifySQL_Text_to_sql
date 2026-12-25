"""The engine from question to answer, with a mocked LLM and the real database."""

import json

import pytest

from app.engine import clarify
from app.engine.clarify import ClarifyingEngine
from app.engine.llm_only import LlmOnlyClarifier
from app.engine.types import PastQuestion, UserReply
from tests.engine_fakes import UNANSWERABLE, analysis, choice, point, reading, term
from tests.llm_fakes import fake_client

BY_STATUS = reading("SELECT count(*) AS n FROM customers WHERE account_status = 'active'", choice("active", "account_status"),
                    values=["n"], description="Accounts marked active")
BY_ORDER = reading("SELECT count(DISTINCT customer_id) AS n FROM orders WHERE order_date > DATE '2026-04-01'",
                   choice("active", "recent_order"), values=["n"], description="Ordered in the last 90 days")
QUESTION = "how many active customers?"
ACTIVE = analysis(BY_ORDER, BY_STATUS, points=[point("active", "What makes a customer active?")], terms=[term("active")])


def start(tmp_path, question, *script, **kwargs):
    client = fake_client(tmp_path, *script)
    engine = ClarifyingEngine(client)
    return client, engine, *engine.start(question, **kwargs)


def test_a_click_reuses_the_queries_without_an_llm_call(tmp_path, scalar):
    client, engine, state, step = start(tmp_path, QUESTION, ACTIVE)
    assert step.outcome is None and step.clarification.question == "What makes a customer active?"
    _, step = engine.reply(state, UserReply(option_id="account_status"))
    assert step.outcome.result.rows[0][0] == scalar("SELECT count(*) FROM customers WHERE account_status = 'active'")
    assert step.outcome.assumptions == ["Account is marked active"]
    assert len(client.transport.requests) == 1


def test_an_option_without_a_query_needs_a_new_analysis_that_knows_the_choice(tmp_path):
    this_year = reading("SELECT 7 AS n", choice("active", "ordered_this_year"), values=["n"])
    client, engine, state, _ = start(tmp_path, QUESTION, ACTIVE, analysis(this_year))
    _, step = engine.reply(state, UserReply(option_id="ordered_this_year"))
    assert step.outcome.result.rows == [(7,)]
    sent = json.loads(client.transport.requests[1]["user"])
    assert sent["settled"] == [{"about": "active", "asked": "What makes a customer active?",
                                "user_answered": "Ordered this calendar year"}]
    assert sent["previous_reading"]["sql"] == BY_ORDER["sql"], "the rest of the reading has to stay the same"


def test_free_text_is_analysed_again_and_never_asked_twice(tmp_path):
    client, engine, state, _ = start(tmp_path, QUESTION, ACTIVE, ACTIVE)
    # Even if the LLM opens the same point again, the user is not asked about it twice.
    _, step = engine.reply(state, UserReply(text="bought something since April"))
    assert step.clarification is None and step.outcome.kind == "answered"
    assert "bought something since April" in step.outcome.assumptions


def test_free_text_equal_to_an_option_counts_as_a_click(tmp_path):
    client, engine, state, _ = start(tmp_path, QUESTION, ACTIVE)
    assert engine.reply(state, UserReply(text="account is marked active"))[1].outcome.kind == "answered"
    assert len(client.transport.requests) == 1


@pytest.mark.parametrize("reply", [UserReply(best_guess=True), UserReply(text="I'm not sure"), UserReply(text="either")])
def test_best_guess_uses_the_glossary_default_and_says_so(tmp_path, reply):
    client, engine, state, _ = start(tmp_path, QUESTION, ACTIVE)
    _, step = engine.reply(state, reply)
    assert step.outcome.understood_as == "Ordered in the last 90 days"
    assert step.outcome.assumptions == ["Assumed: Ordered in the last 90 days"]
    assert len(client.transport.requests) == 1


def test_at_most_two_questions(tmp_path):
    def two(name):
        return analysis(reading("SELECT 1 AS n", choice(name, "a")), reading("SELECT 2 AS n", choice(name, "b")))

    client, engine, state, step = start(tmp_path, "how many warehouses?", two("first"), two("second"), two("third"))
    for _ in range(2):
        assert step.clarification
        state, step = engine.reply(state, UserReply(text="something of my own"))
    assert step.clarification is None and step.outcome.kind == "answered"
    assert step.decisions[-1].action == "best_guess"


def test_agreeing_readings_are_answered_with_a_note(tmp_path):
    same = analysis(reading("SELECT 5 AS n", choice("x", "a")), reading("SELECT 5 AS m", choice("x", "b")))
    *_, step = start(tmp_path, "how many warehouses?", same)
    assert step.outcome.kind == "answered" and "every reading" in step.outcome.note


def test_unanswerable_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(clarify, "run_query", lambda sql: pytest.fail("nothing may run"))
    *_, step = start(tmp_path, "bounce rate?", UNANSWERABLE)
    assert (step.outcome.kind, step.outcome.closest_question) == ("unanswerable", "How many orders last week?")


def test_all_failed_queries_share_one_repair(tmp_path):
    bad = analysis(reading("SELECT nope FROM orders", choice("x", "a")), reading("SELECT nope2 FROM orders", choice("x", "b")))
    fixed = {"queries": [{"number": 0, "sql": "SELECT 1 AS n"}, {"number": 1, "sql": "SELECT 1 AS n"},
                         {"number": 9, "sql": "SELECT 1"}]}
    client, *_, step = start(tmp_path, "how many warehouses?", bad, fixed)
    assert step.outcome.kind == "answered" and "nope" in step.outcome.repaired_error
    assert len(client.transport.requests) == 2


def test_the_repair_is_used_only_once_per_question(tmp_path):
    bad = analysis(reading("DROP TABLE reviews"))
    client, *_, step = start(tmp_path, "how many warehouses?", bad, {"queries": [{"number": 0, "sql": "SELECT pg_sleep(9)"}]})
    assert step.outcome.kind == "failed" and step.outcome.result is None
    assert len(client.transport.requests) == 2


def test_invalid_json_twice_is_a_failed_answer(tmp_path):
    *_, step = start(tmp_path, "how many warehouses?", "x", "y")
    assert step.outcome.kind == "failed" and len(step.outcome.replies) == 2


def test_a_follow_up_sees_the_conversation(tmp_path):
    history = [PastQuestion(question="top customers by net revenue", understood_as="By net revenue", sql="SELECT 1")]
    client, *_ = start(tmp_path, "and what about vendors?", analysis(reading("SELECT 1 AS n")), history=history)
    sent = json.loads(client.transport.requests[0]["user"])
    assert sent["conversation"][0]["question"] == "top customers by net revenue"


def test_the_state_survives_json_and_replying_does_not_change_it(tmp_path):
    client, engine, state, _ = start(tmp_path, QUESTION, ACTIVE)
    before = state.model_dump_json()
    restored = clarify.TurnState.model_validate_json(before)
    first = engine.reply(restored, UserReply(option_id="account_status"))[1]
    second = engine.reply(restored, UserReply(option_id="recent_order"))[1]
    assert restored.model_dump_json() == before
    assert first.outcome.result.rows != second.outcome.result.rows


@pytest.mark.parametrize("reply", [UserReply(), UserReply(option_id="account_status", best_guess=True),
                                   UserReply(option_id="unknown"), UserReply(text="  ")])
def test_malformed_replies_are_refused(tmp_path, reply):
    client, engine, state, _ = start(tmp_path, QUESTION, ACTIVE)
    with pytest.raises(ValueError):
        engine.reply(state, reply)


# System B

def b_reply(status="answer", sql="", question="", options=(), missing=""):
    return {"checks": UNANSWERABLE["checks"], "status": status, "clarifying_question": question, "options": list(options), "sql": sql, "assumptions": [],
            "missing": missing, "closest_question": ""}


def test_llm_only_asks_and_then_answers(tmp_path):
    client = fake_client(tmp_path, b_reply("ask", question="Which kind?", options=["Marked active", "Ordered lately"]),
                         b_reply(sql="SELECT 3 AS n"))
    engine = LlmOnlyClarifier(client)
    state, step = engine.start(QUESTION)
    assert [o.label for o in step.clarification.options] == ["Marked active", "Ordered lately"]
    _, step = engine.reply(state, UserReply(option_id="1"))
    assert step.outcome.result.rows == [(3,)]
    assert json.loads(client.transport.requests[1]["user"])["clarifications"] == [
        {"asked": "Which kind?", "user_answered": "Ordered lately"}]


def test_llm_only_must_answer_after_two_rounds(tmp_path):
    ask = b_reply("ask", question="Which?", options=["a", "b"])
    direct = {"status": "answer", "sql": "SELECT 1 AS n", "assumptions": [], "missing": "", "closest_question": ""}
    client = fake_client(tmp_path, ask, ask, direct)
    engine = LlmOnlyClarifier(client)
    state, step = engine.start(QUESTION)
    for _ in range(2):
        state, step = engine.reply(state, UserReply(text="hm"))
    assert step.outcome.kind == "answered"
    assert "ask" not in client.transport.requests[2]["schema"]["properties"]["status"]["enum"]


def test_llm_only_repairs_once(tmp_path):
    client = fake_client(tmp_path, b_reply(sql="SELECT nope FROM orders"), b_reply(sql="SELECT nope FROM orders"))
    _, step = LlmOnlyClarifier(client).start(QUESTION)
    assert step.outcome.kind == "failed" and len(step.replies) == 2
