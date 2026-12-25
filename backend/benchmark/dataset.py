"""Load and validate the benchmark questions. More questions can be added to the JSON files freely.

Freeze a split with:  python -m benchmark.dataset freeze test
That stores its checksum, and from then on loading a changed file fails.
"""

import hashlib
import json
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DATA_DIR = Path(__file__).with_name("data")

AmbiguityType = Literal["metric_definition", "ranking_criterion", "time_range", "date_column", "entity_or_table",
                        "value_match", "grouping_level", "vague_threshold"]


class Meaning(BaseModel):
    """One intended reading of a question."""
    model_config = ConfigDict(extra="forbid")

    intent: str = Field(min_length=10)
    sql: str = Field(min_length=10)
    ordered: bool  # the question asks for an order, so row order is scored


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    type: Literal["clear", "ambiguous", "unanswerable"]
    question: str
    difficulty: Literal["easy", "medium", "hard"]
    ambiguity_type: AmbiguityType | None = None
    glossary_covered: bool | None = None  # ambiguous only: a glossary term lists both meanings
    missing: str | None = None            # unanswerable only: what the database does not have
    meanings: list[Meaning] = []

    @model_validator(mode="after")
    def check_shape(self):
        ambiguous = self.type == "ambiguous"
        expected = {"clear": 1, "ambiguous": 2, "unanswerable": 0}[self.type]
        if len(self.meanings) != expected:
            raise ValueError(f"{self.id}: a {self.type} question needs {expected} meaning(s)")
        if ambiguous != (self.ambiguity_type is not None) or ambiguous != (self.glossary_covered is not None):
            raise ValueError(f"{self.id}: ambiguity_type and glossary_covered belong to ambiguous questions only")
        if (self.type == "unanswerable") != (self.missing is not None):
            raise ValueError(f"{self.id}: 'missing' belongs to unanswerable questions only")
        return self


def checksum(path: Path) -> str:
    # Line endings are normalised because git may convert them on checkout.
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def is_frozen(split: str, data_dir: Path = DATA_DIR) -> bool:
    return (data_dir / f"{split}.sha256").exists()


def freeze(split: str, data_dir: Path = DATA_DIR) -> str:
    if is_frozen(split, data_dir):
        raise ValueError(f"{split} is already frozen")
    load(split, data_dir)
    value = checksum(data_dir / f"{split}.json")
    (data_dir / f"{split}.sha256").write_text(value + "\n", encoding="utf-8")
    return value


def load(split: str, data_dir: Path = DATA_DIR) -> list[Question]:
    path = data_dir / f"{split}.json"
    if is_frozen(split, data_dir):
        expected = (data_dir / f"{split}.sha256").read_text(encoding="utf-8").strip()
        if checksum(path) != expected:
            raise ValueError(f"{split}.json was changed after it was frozen")
    raw = json.loads(path.read_text(encoding="utf-8"))
    questions = [Question.model_validate(item) for item in raw]
    ids = [q.id for q in questions]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{split}: duplicate question IDs")
    return questions


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "freeze":
        sys.exit("Usage: python -m benchmark.dataset freeze <split>")
    print(f"Frozen {sys.argv[2]}: {freeze(sys.argv[2])}")
