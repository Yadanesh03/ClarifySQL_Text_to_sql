"""Put one benchmark question through system A, B or C, with the simulated user answering clarifications."""

from dataclasses import dataclass, field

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


@dataclass
class SystemRun:
    asked: bool
    dialogues: list[Dialogue]            # one per meaning; one for unanswerable questions
    system_replies: list[Reply]
    user_replies: list[Reply]
    decisions: list[str]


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
        return SystemRun(False, [Dialogue(outcome)] * len(intents), outcome.replies, [], [])
    engine = ClarifyingEngine(client) if system == "C" else LlmOnlyClarifier(client)
    state, first = engine.start(question.question)
    run = SystemRun(first.clarification is not None, [], list(first.replies), [], _reasons(first))
    for intent in intents:
        # The first step does not depend on the intent, so it is shared. reply() never changes the given state.
        current, step, exchanges = state, first, []
        while step.clarification:
            asked = step.clarification
            reply, replies = simulated_user.answer(question.question, intent, asked, client)
            run.user_replies += replies
            said = reply.text or next(o.label for o in asked.options if o.id == reply.option_id)
            exchanges.append((asked, said))
            current, step = engine.reply(current, reply)
            run.system_replies += step.replies
            run.decisions += _reasons(step)
        run.dialogues.append(Dialogue(step.outcome, exchanges))
    return run


def _reasons(step: Step) -> list[str]:
    return [f"{d.action}: {d.reason}" for d in step.decisions]


def score(question: Question, run: SystemRun, gold: list[list[tuple]]) -> Score:
    if question.type == "unanswerable":
        right = float(run.dialogues[0].outcome.kind == "unanswerable")
        return Score(right, right)
    found = [compare(rows, d.outcome.result.rows, m.ordered) if d.outcome.kind == "answered" else None
             for rows, d, m in zip(gold, run.dialogues, question.meanings, strict=True)]
    return Score(sum(bool(c and c.match) for c in found) / len(found),
                 sum(bool(c and c.strict) for c in found) / len(found))
