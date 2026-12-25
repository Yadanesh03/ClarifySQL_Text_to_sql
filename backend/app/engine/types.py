"""What passes between the engines, the conversation store, the API and the benchmark."""

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from app.llm.client import Reply
from app.sql.execute import QueryResult


@dataclass
class Outcome:
    """The end of a question."""
    kind: Literal["answered", "unanswerable", "failed"]
    sql: str = ""  # the last SQL tried
    result: QueryResult | None = None
    assumptions: list[str] = field(default_factory=list)
    note: str = ""  # something the user should know, such as "every reading gives this answer"
    missing: str = ""
    closest_question: str = ""
    error: str = ""
    repaired_error: str = ""  # the first error, when the repair attempt was used
    understood_as: str = ""  # the reading that was answered, in one sentence
    replies: list[Reply] = field(default_factory=list)


class Option(BaseModel):
    id: str
    label: str


class Clarification(BaseModel):
    """One question to the user. Free text and "best guess" are always possible besides the options."""
    about: str  # which choice it settles; internal, never shown
    question: str
    options: list[Option]


class UserReply(BaseModel):
    """Exactly one of the three is set."""
    option_id: str | None = None
    text: str | None = Field(None, max_length=500)
    best_guess: bool = False

    def is_valid(self) -> bool:
        return (self.option_id is not None) + bool(self.text and self.text.strip()) + self.best_guess == 1


class PastQuestion(BaseModel):
    """An earlier question in the same conversation, so that a follow-up can refer to it."""
    question: str
    clarifications: list[str] = []  # "question -> answer"
    understood_as: str = ""
    sql: str = ""


class Decision(BaseModel):
    """Why the engine asked or did not ask."""
    action: Literal["ask", "answer", "best_guess", "analyse_again", "look_further", "unanswerable", "failed"]
    reason: str
    details: dict = {}


@dataclass
class Step:
    """The result of a question or of a reply to a clarification: either a clarification or an outcome."""
    clarification: Clarification | None = None
    outcome: Outcome | None = None
    decisions: list[Decision] = field(default_factory=list)
    errors: dict[int, str] = field(default_factory=dict)  # failed queries by interpretation
    replies: list[Reply] = field(default_factory=list)
