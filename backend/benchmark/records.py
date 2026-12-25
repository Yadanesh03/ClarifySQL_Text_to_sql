"""What the benchmark saves for one question and one system: enough to compute every metric and to read what happened."""

from datetime import datetime

from pydantic import BaseModel

from app.llm.client import Reply
from benchmark.dataset import Question
from benchmark.systems import SystemRun, score_dialogues

SAMPLE_ROWS = 5


class Call(BaseModel):
    text: str
    input_tokens: int | None
    output_tokens: int | None
    latency_s: float
    cached: bool
    failed_tries: int

    @classmethod
    def of(cls, reply: Reply) -> "Call":
        return cls(**{name: getattr(reply, name) for name in cls.model_fields})


class Exchange(BaseModel):
    question: str
    options: list[str]
    reply: str


class DialogueRecord(BaseModel):
    """The conversation for one intended meaning. An unanswerable question has a single one without an intent."""
    intent: str
    exchanges: list[Exchange]
    kind: str
    sql: str
    error: str
    missing: str
    assumptions: list[str]
    columns: list[str]
    row_count: int
    rows: list[list[str]]       # the first few
    gold_row_count: int
    gold_rows: list[list[str]]  # the first few
    correct: bool               # extra columns accepted
    strict: bool                # exactly the gold columns
    calls: list[Call]           # after the first step


class Record(BaseModel):
    system: str
    question_id: str
    finished_at: str
    asked: bool
    first_calls: list[Call]     # shared by all dialogues
    user_calls: list[Call]
    decisions: list[str]
    dialogues: list[DialogueRecord]

    @property
    def score(self) -> float:
        return sum(d.correct for d in self.dialogues) / len(self.dialogues)

    @property
    def strict_score(self) -> float:
        return sum(d.strict for d in self.dialogues) / len(self.dialogues)


def _sample(rows: list[tuple]) -> list[list[str]]:
    return [[str(value) for value in row] for row in rows[:SAMPLE_ROWS]]


def make_record(system: str, question: Question, run: SystemRun, gold: list[list[tuple]]) -> Record:
    dialogues = []
    for i, (dialogue, score) in enumerate(zip(run.dialogues, score_dialogues(question, run, gold), strict=True)):
        outcome = dialogue.outcome
        rows = outcome.result.rows if outcome.result else []
        right = gold[i] if gold else []
        dialogues.append(DialogueRecord(
            intent=question.meanings[i].intent if question.meanings else "",
            exchanges=[Exchange(question=asked.question, options=[o.label for o in asked.options], reply=said)
                       for asked, said in dialogue.exchanges],
            kind=outcome.kind, sql=outcome.sql, error=outcome.error, missing=outcome.missing,
            assumptions=outcome.assumptions, columns=outcome.result.columns if outcome.result else [],
            row_count=len(rows), rows=_sample(rows), gold_row_count=len(right), gold_rows=_sample(right),
            correct=bool(score.main), strict=bool(score.strict), calls=[Call.of(r) for r in dialogue.replies]))
    return Record(system=system, question_id=question.id, finished_at=datetime.now().isoformat(timespec="seconds"),
                  asked=run.asked, first_calls=[Call.of(r) for r in run.first_replies],
                  user_calls=[Call.of(r) for r in run.user_replies], decisions=run.decisions, dialogues=dialogues)
