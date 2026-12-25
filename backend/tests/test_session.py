"""Conversations in the `app` schema. Everything these tests store is deleted again."""

from uuid import uuid4

import psycopg
import pytest
from psycopg import errors

from app.config import get_secrets
from app.engine.session import ClarificationClosed, NotFound, SessionError, Sessions
from app.engine.types import UserReply
from app.llm.errors import LlmUnavailable
from app.llm.gemini import TransportError
from tests.engine_fakes import UNANSWERABLE, analysis, reading
from tests.llm_fakes import fake_client
from tests.test_clarify import ACTIVE, QUESTION

FIVE = analysis(reading("SELECT 5 AS total", description="Five"))


@pytest.fixture
def open_session(tmp_path):
    created = []

    def make(*script):
        sessions = Sessions(fake_client(tmp_path, *script))
        created.append(sessions.create())
        return sessions, created[-1]

    yield make
    with psycopg.connect(get_secrets().database_admin_url) as conn:
        conn.execute("DELETE FROM app.conversations WHERE conversation_id = ANY(%s)", [created])


def test_the_whole_flow_survives_a_restart(open_session, tmp_path):
    sessions, conversation = open_session(ACTIVE)
    waiting = sessions.ask(conversation, QUESTION)
    assert waiting["status"] == "waiting" and waiting["answer"] is None
    restarted = Sessions(fake_client(tmp_path))
    [turn] = restarted.load(conversation)
    assert turn["clarifications"][0]["status"] == "open"
    done = restarted.reply(turn["clarifications"][0]["id"], UserReply(option_id="account_status"))
    assert done["status"] == "done" and done["answer"]["kind"] == "answered"
    assert done["clarifications"][0]["reply"] == "Account is marked active"
    assert restarted.load(conversation) == [done]


def test_an_answered_clarification_cannot_be_answered_again(open_session, monkeypatch):
    sessions, conversation = open_session(ACTIVE)
    clarification = sessions.ask(conversation, QUESTION)["clarifications"][0]["id"]
    sessions.reply(clarification, UserReply(best_guess=True))
    monkeypatch.setattr(sessions.engine, "reply", lambda *a: pytest.fail("nothing may run"))
    with pytest.raises(ClarificationClosed, match="already answered"):
        sessions.reply(clarification, UserReply(option_id="recent_order"))


def test_a_new_question_closes_the_old_clarification(open_session, monkeypatch):
    sessions, conversation = open_session(ACTIVE, FIVE)
    old = sessions.ask(conversation, QUESTION)["clarifications"][0]["id"]
    sessions.ask(conversation, "how many warehouses?")
    monkeypatch.setattr(sessions.engine, "reply", lambda *a: pytest.fail("nothing may run"))
    with pytest.raises(ClarificationClosed, match="earlier request"):
        sessions.reply(old, UserReply(best_guess=True))
    assert [t["status"] for t in sessions.load(conversation)] == ["abandoned", "done"]


def test_a_double_click_runs_once(open_session, tmp_path):
    sessions, conversation = open_session(ACTIVE)
    clarification = sessions.ask(conversation, QUESTION)["clarifications"][0]["id"]
    with psycopg.connect(get_secrets().database_app_url) as first_click:
        first_click.execute("SELECT 1 FROM app.clarifications WHERE clarification_id = %s FOR UPDATE", [clarification])
        with pytest.raises(ClarificationClosed, match="being processed"):
            sessions.reply(clarification, UserReply(best_guess=True))


def test_an_llm_failure_leaves_the_clarification_open(open_session):
    sessions, conversation = open_session(ACTIVE, *[TransportError("503")] * 3)
    clarification = sessions.ask(conversation, QUESTION)["clarifications"][0]["id"]
    with pytest.raises(LlmUnavailable):
        sessions.reply(clarification, UserReply(text="ordered this week"))
    assert sessions.load(conversation)[0]["clarifications"][0]["status"] == "open"
    assert sessions.reply(clarification, UserReply(option_id="recent_order"))["status"] == "done"


def test_a_failed_question_stores_nothing_and_keeps_the_open_clarification(open_session):
    sessions, conversation = open_session(ACTIVE, *[TransportError("503")] * 3)
    sessions.ask(conversation, QUESTION)
    with pytest.raises(LlmUnavailable):
        sessions.ask(conversation, "how many warehouses?")
    [turn] = sessions.load(conversation)
    assert turn["clarifications"][0]["status"] == "open"


def test_history_holds_answered_questions_only(open_session):
    sessions, conversation = open_session(ACTIVE, UNANSWERABLE, FIVE)
    clarification = sessions.ask(conversation, QUESTION)["clarifications"][0]["id"]
    sessions.reply(clarification, UserReply(option_id="account_status"))
    sessions.ask(conversation, "bounce rate?")
    sessions.ask(conversation, "and warehouses?")
    sent = sessions.client.transport.requests[2]["user"]
    assert "Accounts marked active" in sent and "Account is marked active" in sent and "bounce rate" not in sent


def test_decisions_are_logged_with_their_reason(open_session, admin):
    sessions, conversation = open_session(ACTIVE)
    turn = sessions.ask(conversation, QUESTION)
    sessions.reply(turn["clarifications"][0]["id"], UserReply(best_guess=True))
    rows = admin.execute("SELECT action, reason FROM app.decisions WHERE turn_id = %s ORDER BY decision_id",
                         [turn["turn_id"]]).fetchall()
    assert [action for action, _ in rows] == ["ask", "best_guess"]
    assert "'active' separates them best" in rows[0][1]


def test_the_engine_can_be_switched_off(open_session):
    direct = {"status": "answer", "sql": "SELECT 9 AS n", "assumptions": ["x"], "missing": "", "closest_question": ""}
    sessions, conversation = open_session(direct)
    turn = sessions.ask(conversation, QUESTION, clarify=False)
    assert turn["status"] == "done" and turn["answer"]["rows"] == [[9]] and turn["clarify"] is False


def test_bad_requests_have_clear_messages(open_session):
    sessions, conversation = open_session(ACTIVE)
    clarification = sessions.ask(conversation, QUESTION)["clarifications"][0]["id"]
    for call in (lambda: sessions.ask(conversation, "  "), lambda: sessions.reply(clarification, UserReply()),
                 lambda: sessions.reply(clarification, UserReply(option_id="nope"))):
        with pytest.raises(SessionError):
            call()
    for call in (lambda: sessions.load(uuid4()), lambda: sessions.reply(uuid4(), UserReply(best_guess=True)),
                 lambda: sessions.ask(uuid4(), "x")):
        with pytest.raises(NotFound):
            call()


def test_roles_are_separated(readonly):
    """LLM-written SQL cannot read conversations, and the conversation role cannot read business data."""
    with pytest.raises(errors.InsufficientPrivilege):
        readonly.execute("SELECT * FROM app.turns")
    with psycopg.connect(get_secrets().database_app_url, autocommit=True) as conn:
        for statement in ("SELECT * FROM shop.orders", "DROP TABLE app.turns", "DELETE FROM app.turns",
                          "CREATE TABLE app.x (a int)"):
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(statement)
