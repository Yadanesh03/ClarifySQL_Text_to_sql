import json
from collections import Counter
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.context import load_schema
from app.db.seed import SCHEMA_SQL
from benchmark import check_dataset
from benchmark.dataset import Question, freeze, is_frozen, load

GLOSSARY = Path(SCHEMA_SQL).parents[1] / "glossary.yaml"

CLEAR = {"id": "x-1", "type": "clear", "question": "How many warehouses?", "difficulty": "easy",
         "meanings": [{"intent": "Count all warehouses.", "sql": "SELECT count(*) FROM warehouses", "ordered": False}]}


@pytest.mark.parametrize("split, expected", [
    ("dev", {"clear": 18, "ambiguous": 23, "unanswerable": 13}),
    ("test", {"clear": 25, "ambiguous": 22, "unanswerable": 13}),
    ("test2", {"clear": 25, "ambiguous": 22, "unanswerable": 13}),
])
def test_split_sizes(split, expected):
    assert Counter(q.type for q in load(split)) == expected


def test_the_test_splits_are_frozen():
    assert is_frozen("test") and is_frozen("test2")


def test_splits_share_no_question():
    texts = [q.question.lower() for split in ("dev", "test", "test2") for q in load(split)]
    assert len(texts) == len(set(texts))


@pytest.mark.parametrize("change", [
    {"type": "ambiguous"},                                       # needs two meanings
    {"type": "unanswerable", "missing": "x"},                    # must not have a meaning
    {"glossary_covered": True},                                  # ambiguous questions only
    {"missing": "something"},                                    # unanswerable questions only
    {"surprise": 1},
])
def test_malformed_questions_are_rejected(change):
    Question.model_validate(CLEAR)
    with pytest.raises(ValidationError):
        Question.model_validate(CLEAR | change)


def write(folder, questions):
    (folder / "s.json").write_text(json.dumps(questions), encoding="utf-8")


def test_loader_accepts_more_questions_and_rejects_duplicate_ids(tmp_path):
    write(tmp_path, [CLEAR | {"id": f"x-{i}"} for i in range(200)])
    assert len(load("s", tmp_path)) == 200
    write(tmp_path, [CLEAR, CLEAR])
    with pytest.raises(ValueError, match="duplicate"):
        load("s", tmp_path)


def test_frozen_split_cannot_change(tmp_path):
    write(tmp_path, [CLEAR])
    freeze("s", tmp_path)
    assert len(load("s", tmp_path)) == 1
    with pytest.raises(ValueError, match="already frozen"):
        freeze("s", tmp_path)
    write(tmp_path, [CLEAR | {"question": "How many vendors?"}])
    with pytest.raises(ValueError, match="changed after it was frozen"):
        load("s", tmp_path)


@pytest.mark.parametrize("split", ["dev", "test", "test2"])
def test_every_gold_query_is_sound(split, readonly):
    """Gold SQL runs, returns something, has no ties that matter, and the two meanings differ."""
    assert {q.id: p for q in load(split) if (p := check_dataset.problems(readonly, q))} == {}


@pytest.mark.parametrize("sql, ordered, expected", [
    ("SELECT v FROM (VALUES (3), (2), (2)) t(v) ORDER BY v DESC LIMIT 2", False, "tie at the cut-off"),
    ("SELECT v FROM (VALUES (3), (3), (2)) t(v) ORDER BY v DESC LIMIT 2", False, None),
    ("SELECT v FROM (VALUES (3), (3), (2)) t(v) ORDER BY v DESC LIMIT 2", True, "tie inside an ordered answer"),
    ("SELECT v * 2 AS w FROM (VALUES (3), (2), (1)) t(v) ORDER BY w DESC LIMIT 2", True, None),
    ("SELECT v FROM (VALUES (1), (1)) t(v)", True, None),
])
def test_tie_detection(readonly, sql, ordered, expected):
    assert check_dataset.ranking_ties(readonly, sql, ordered) == expected


def test_glossary_is_well_formed():
    glossary = yaml.safe_load(GLOSSARY.read_text(encoding="utf-8"))
    assert glossary["conventions"] and glossary["output_format"]
    for name, term in glossary["terms"].items():
        assert set(term) - {"tables"} == {"phrases", "policy", "default", "meanings"}, name
        assert ("tables" in term) == (term["policy"] == "ask"), name
        assert set(term.get("tables", [])) <= load_schema().keys(), name
        assert term["policy"] in ("ask", "assume"), name
        assert term["default"] in term["meanings"], name
        assert 2 <= len(term["meanings"]) <= 4, name
        assert all(set(m) == {"label", "rule"} for m in term["meanings"].values()), name
        assert not any("_" in m["label"] for m in term["meanings"].values()), "labels are shown to users"
