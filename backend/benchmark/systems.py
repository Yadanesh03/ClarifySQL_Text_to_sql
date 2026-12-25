"""Put one benchmark question through system A, B or C, with the simulated user answering clarifications."""

from dataclasses import dataclass, field

import psycopg

from app.config import get_secrets
from app.engine.clarify import ClarifyingEngine
from app.engine.compare import compare
from app.engine.direct import answer_directly
from app.engine.llm_only import LlmOnlyClarifier
from app.engine.types import Clarification, Outcome, Step
from app.llm.client import LlmClient, Reply
from benchmark import simulated_user
from benchmark.dataset import Question

SYSTEMS = {"A": "direct", "B": "LLM-only clarifier", "C": "clarification engine"}


@dataclass
class Dialogue:
    """The conversation for one intended meaning, after the shared first step."""
    outcome: Outcome
    exchanges: list[tuple[Clarification, str]] = field(default_factory=list)
    replies: list[Reply] = field(default_factory=list)  # LLM replies after the first step


@dataclass
class SystemRun:
    asked: bool
    dialogues: list[Dialogue]            # one per meaning; one for unanswerable questions
    first_replies: list[Reply]           # LLM replies of the shared first step
    user_replies: list[Reply]
    decisions: list[str]

    @property
    def system_replies(self) -> list[Reply]:
        return self.first_replies + [r for d in self.dialogues for r in d.replies]


@dataclass(frozen=True)
class Score:
    main: float    # extra columns accepted; an ambiguous question is averaged over its meanings
    strict: float  # exactly the gold columns


def run_system(system: str, question: Question, client: LlmClient) -> SystemRun:
    """Raises LlmUnavailable when the API fails: the question then stays pending."""
    # An unanswerable question has no intent beyond its own words.
    intents = [m.intent for m in question.meanings] or [question.question]
    if system == "A":
        outcome = answer_directly(question.question, client)
        return SystemRun(False, [Dialogue(outcome) for _ in intents], outcome.replies, [], [])
    engine = ClarifyingEngine(client) if system == "C" else LlmOnlyClarifier(client)
    state, first = engine.start(question.question)
    run = SystemRun(first.clarification is not None, [], list(first.replies), [], _reasons(first))
    for intent in intents:
        # The first step does not depend on the intent, so it is shared. reply() never changes the given state.
        current, step, exchanges, later = state, first, [], []
        while step.clarification:
            asked = step.clarification
            reply, replies = simulated_user.answer(question.question, intent, asked, client)
            run.user_replies += replies
            said = reply.text or next(o.label for o in asked.options if o.id == reply.option_id)
            exchanges.append((asked, said))
            current, step = engine.reply(current, reply)
            later += step.replies
            run.decisions += _reasons(step)
        run.dialogues.append(Dialogue(step.outcome, exchanges, later))
    return run


def _reasons(step: Step) -> list[str]:
    return [f"{d.action}: {d.reason}" for d in step.decisions]


def gold_rows(questions: list[Question]) -> dict[str, list[list[tuple]]]:
    """The right rows for every meaning of every question."""
    with psycopg.connect(get_secrets().database_readonly_url, connect_timeout=30, autocommit=True) as conn:
        return {q.id: [conn.execute(m.sql).fetchall() for m in q.meanings] for q in questions}


def score_dialogues(question: Question, run: SystemRun, gold: list[list[tuple]]) -> list[Score]:
    """One score of 0 or 1 per dialogue."""
    if question.type == "unanswerable":
        right = float(run.dialogues[0].outcome.kind == "unanswerable")
        return [Score(right, right)]
    found = [compare(rows, d.outcome.result.rows, m.ordered) if d.outcome.kind == "answered" else None
             for rows, d, m in zip(gold, run.dialogues, question.meanings, strict=True)]
    return [Score(float(bool(c and c.match)), float(bool(c and c.strict))) for c in found]


def score(question: Question, run: SystemRun, gold: list[list[tuple]]) -> Score:
    scores = score_dialogues(question, run, gold)
    return Score(sum(s.main for s in scores) / len(scores), sum(s.strict for s in scores) / len(scores))
