"""Conversations stored in PostgreSQL, so that a refresh or a restart loses nothing."""

import logging
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app.config import get_config, get_secrets
from app.engine.answer import phrase_answer
from app.engine.clarify import ClarifyingEngine, TurnState
from app.engine.direct import answer_directly
from app.engine.types import Outcome, PastQuestion, Step, UserReply
from app.llm.client import LlmClient

log = logging.getLogger(__name__)

REMEMBERED_QUESTIONS = 3


class SessionError(Exception):
    """The message is meant for the user."""


class NotFound(SessionError):
    pass


class ClarificationClosed(SessionError):
    pass


class Sessions:
    def __init__(self, client: LlmClient, url: str | None = None):
        self.client, self.engine = client, ClarifyingEngine(client)
        self.url = url or get_secrets().database_app_url

    @contextmanager
    def _connect(self):
        with psycopg.connect(self.url, connect_timeout=10, row_factory=dict_row) as conn:
            yield conn

    def create(self) -> UUID:
        with self._connect() as conn:
            return conn.execute("INSERT INTO app.conversations DEFAULT VALUES RETURNING conversation_id"
                                ).fetchone()["conversation_id"]

    def ask(self, conversation_id: UUID, question: str, clarify: bool = True) -> dict:
        """Answer a new question or open a clarification. Any clarification still open is abandoned."""
        question = question.strip()
        if not question:
            raise SessionError("Please type a question.")
        with self._connect() as conn:
            if not conn.execute("SELECT 1 FROM app.conversations WHERE conversation_id = %s",
                                [conversation_id]).fetchone():
                raise NotFound("This conversation does not exist.")
            history = self._history(conn, conversation_id)
        # The LLM is called outside any transaction. If it fails, nothing has been stored or abandoned.
        if clarify:
            state, step = self.engine.start(question, history)
        else:
            state, step = None, Step(outcome=answer_directly(question, self.client))
        answer = self._answer(question, state, step)
        with self._connect() as conn:
            # One writer per conversation, so that two questions at once cannot both leave a clarification open.
            conn.execute("SELECT 1 FROM app.conversations WHERE conversation_id = %s FOR UPDATE", [conversation_id])
            conn.execute("""UPDATE app.clarifications c SET status = 'abandoned' FROM app.turns t
                            WHERE t.turn_id = c.turn_id AND t.conversation_id = %s AND c.status = 'open'""",
                         [conversation_id])
            conn.execute("UPDATE app.turns SET status = 'abandoned' WHERE conversation_id = %s AND status = 'waiting'",
                         [conversation_id])
            turn_id = conn.execute(
                """INSERT INTO app.turns (conversation_id, question, clarify, status)
                   VALUES (%s, %s, %s, 'waiting') RETURNING turn_id""",
                [conversation_id, question, clarify]).fetchone()["turn_id"]
            self._save(conn, turn_id, state, step, answer)
            return self._view(conn, turn_id)

    def reply(self, clarification_id: UUID, reply: UserReply) -> dict:
        """Answer an open clarification. An old or answered one raises ClarificationClosed and runs nothing."""
        with self._connect() as conn:
            # The lock is held until the answer is stored: a double click cannot run twice, and if the
            # LLM or the server fails, the clarification is simply still open.
            row = conn.execute("""SELECT c.status, c.content, t.turn_id, t.question, t.state FROM app.clarifications c
                                  JOIN app.turns t USING (turn_id) WHERE clarification_id = %s
                                  FOR UPDATE OF c SKIP LOCKED""", [clarification_id]).fetchone()
            if row is None:
                if conn.execute("SELECT 1 FROM app.clarifications WHERE clarification_id = %s",
                                [clarification_id]).fetchone():
                    raise ClarificationClosed("Your answer to this question is already being processed.")
                raise NotFound("This clarifying question does not exist.")
            if row["status"] == "answered":
                raise ClarificationClosed("You already answered this question. Ask again to choose something else.")
            if row["status"] == "abandoned":
                raise ClarificationClosed("This question is from an earlier request. Please answer the latest one.")
            options = {o["id"]: o["label"] for o in row["content"]["options"]}
            if not reply.is_valid():
                raise SessionError("Choose one option, type an answer, or ask for the best guess.")
            if reply.option_id is not None and reply.option_id not in options:
                raise SessionError("That option does not belong to this question.")
            try:
                stored = TurnState.model_validate(row["state"])
            except ValidationError as error:
                raise ClarificationClosed("This question was asked before the app was updated. Please ask it again.") from error
            state, step = self.engine.reply(stored, reply)
            answer = self._answer(row["question"], state, step)
            said = "Best guess" if reply.best_guess else reply.text or options[reply.option_id]
            conn.execute("UPDATE app.clarifications SET status = 'answered', reply = %s WHERE clarification_id = %s",
                         [said, clarification_id])
            self._save(conn, row["turn_id"], state, step, answer)
            return self._view(conn, row["turn_id"])

    def load(self, conversation_id: UUID) -> list[dict]:
        with self._connect() as conn:
            if not conn.execute("SELECT 1 FROM app.conversations WHERE conversation_id = %s",
                                [conversation_id]).fetchone():
                raise NotFound("This conversation does not exist.")
            turns = conn.execute("SELECT turn_id FROM app.turns WHERE conversation_id = %s ORDER BY turn_id",
                                 [conversation_id]).fetchall()
            return [self._view(conn, t["turn_id"]) for t in turns]

    def _history(self, conn, conversation_id: UUID) -> list[PastQuestion]:
        rows = conn.execute("""
            SELECT question, answer, ARRAY(SELECT (content ->> 'question') || ' -> ' || reply FROM app.clarifications c
                                           WHERE c.turn_id = t.turn_id AND reply IS NOT NULL ORDER BY position) AS said
            FROM app.turns t WHERE conversation_id = %s AND status = 'done' AND answer ->> 'kind' = 'answered'
            ORDER BY turn_id DESC LIMIT %s""", [conversation_id, REMEMBERED_QUESTIONS]).fetchall()
        return [PastQuestion(question=r["question"], clarifications=r["said"], sql=r["answer"]["sql"],
                             understood_as=r["answer"]["understood_as"]) for r in reversed(rows)]

    def _answer(self, question: str, state: TurnState | None, step: Step) -> dict | None:
        if step.outcome is None:
            return None
        outcome, text = step.outcome, ""
        if outcome.kind == "answered":
            text, replies = phrase_answer(outcome.understood_as or question, outcome.result, self.client)
            outcome.replies += replies
        # A click can reuse earlier queries without a new LLM call; then the model that wrote them answered.
        models = [state.model if state else "", *(r.model for r in outcome.replies)]
        return answer_payload(outcome, text, [m for m in dict.fromkeys(models) if m])

    def _save(self, conn, turn_id: int, state: TurnState | None, step: Step, answer: dict | None) -> None:
        conn.execute("UPDATE app.turns SET status = %s, state = %s, answer = %s WHERE turn_id = %s",
                     ["done" if answer else "waiting", state and Jsonb(state.model_dump(mode="json")),
                      answer and Jsonb(answer), turn_id])
        if step.clarification:
            conn.execute("INSERT INTO app.clarifications (turn_id, position, content) VALUES (%s, %s, %s)",
                         [turn_id, state.rounds, Jsonb(step.clarification.model_dump())])
        for d in step.decisions:
            conn.execute("INSERT INTO app.decisions (turn_id, action, reason, details) VALUES (%s, %s, %s, %s)",
                         [turn_id, d.action, d.reason, Jsonb(d.details)])

    def _view(self, conn, turn_id: int) -> dict:
        """What the user interface needs to show one question."""
        turn = conn.execute("SELECT question, clarify, status, answer FROM app.turns WHERE turn_id = %s",
                            [turn_id]).fetchone()
        clarifications = conn.execute("""SELECT clarification_id, content, status, reply FROM app.clarifications
                                         WHERE turn_id = %s ORDER BY position""", [turn_id]).fetchall()
        return {"turn_id": turn_id, **turn, "clarifications": [
            {"id": str(c["clarification_id"]), "question": c["content"]["question"], "options": c["content"]["options"],
             "status": c["status"], "reply": c["reply"]} for c in clarifications]}


def answer_payload(outcome: Outcome, text: str, models: list[str]) -> dict:
    """An outcome as JSON, with the rows capped for display."""
    payload = {"kind": outcome.kind, "text": text, "sql": outcome.sql, "assumptions": outcome.assumptions,
               "note": outcome.note, "understood_as": outcome.understood_as, "missing": outcome.missing,
               "closest_question": outcome.closest_question, "error": outcome.error, "models": models}
    if outcome.result:
        limit, rows = get_config().ui.max_display_rows, outcome.result.rows
        payload |= {"sql": outcome.result.sql, "columns": outcome.result.columns,
                    "rows": [[_json_value(v) for v in row] for row in rows[:limit]],
                    "row_count": len(rows), "more_rows_exist": outcome.result.truncated, "rows_capped": len(rows) > limit}
    return payload


def _json_value(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, date):
        return value.isoformat()
    return value if isinstance(value, (bool, int, float, str, type(None))) else str(value)
