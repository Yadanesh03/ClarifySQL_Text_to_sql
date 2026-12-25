"""The benchmark runner and its metrics, with a mocked LLM and made-up questions. Never loads the test split."""

import json

import pytest

from app.llm.gemini import TransportError
from benchmark import run as runner
from benchmark.dataset import Question
from benchmark.metrics import difference, differences, system_result
from benchmark.records import Call, DialogueRecord, Exchange, Record
from benchmark.report import HISTORY, LIMITATIONS
from tests.llm_fakes import fake_client

COUNT = "SELECT count(*) FROM customers"
CLEAR, CLEAR_2, AMBIGUOUS, AMBIGUOUS_2, MISSING = QUESTIONS = [Question.model_validate(q) for q in [
    *({"id": f"x-{i}", "type": "clear", "question": f"How many customers? {i}", "difficulty": "easy",
       "meanings": [{"intent": "The number of customers.", "sql": COUNT, "ordered": False}]} for i in (1, 2)),
    *({"id": f"x-{i}", "type": "ambiguous", "question": f"Active customers? {i}", "difficulty": "easy",
       "ambiguity_type": "metric_definition", "glossary_covered": i == 3,
       "meanings": [{"intent": "Accounts marked active.", "sql": COUNT + " WHERE account_status = 'active'", "ordered": False},
                    {"intent": "Every customer there is.", "sql": COUNT, "ordered": False}]} for i in (3, 4)),
    {"id": "x-5", "type": "unanswerable", "question": "Bounce rate?", "difficulty": "easy", "missing": "Web traffic"}]]


def call(seconds=1.0, cached=False):
    return Call(text="{}", input_tokens=1, output_tokens=1, latency_s=seconds, cached=cached, failed_tries=0)


def record(system, question, *correct, asked=False, kind="answered", first=1.0, later=0, cached=False):
    exchange = Exchange(question="Which?", options=["a", "b"], reply="a")
    meanings = question.meanings or [None]
    return Record(system=system, question_id=question.id, finished_at="2026-01-02T03:04:05", asked=asked,
                  first_calls=[call(first, cached)], user_calls=[], decisions=[], dialogues=[DialogueRecord(
                      intent=m.intent if m else "", exchanges=[exchange] * asked, kind=kind, sql=COUNT, error="", missing="",
                      assumptions=[], columns=["count"], row_count=1, rows=[["1"]], gold_row_count=1, gold_rows=[["2"]],
                      correct=c, strict=False, calls=[call(2.0)] * later) for m, c in zip(meanings, correct, strict=True)])


def test_metrics():
    result = system_result("C", list(zip(QUESTIONS, [
        record("C", CLEAR, True), record("C", CLEAR_2, False, asked=True),
        record("C", AMBIGUOUS, True, True, asked=True, later=1), record("C", AMBIGUOUS_2, True, False),
        record("C", MISSING, True, kind="unanswerable", first=9.0, cached=True)])))
    accuracy = result.accuracy
    assert (accuracy.overall, accuracy.clear, accuracy.ambiguous) == ((1 + 0 + 1 + 0.5 + 1) / 5, 0.5, 0.75)
    assert (accuracy.glossary_covered, accuracy.not_glossary_covered) == (1.0, 0.5)
    assert result.strict_accuracy.overall == 0
    assert result.over_asking_rate == 0.5
    found = result.ambiguity_detection
    assert (found.precision, found.recall, found.f1) == (0.5, 0.5, 0.5)
    assert result.unanswerable_detection.f1 == 1.0
    assert result.clarifications_per_question == 2 / 5
    assert result.llm_calls_per_question == 6 / 5, "two dialogues of one question are averaged"
    assert result.latency_s == (1 + 1 + 3 + 1) / 4, "the cached reply was not measured"


def test_a_system_that_never_asks_has_no_precision():
    found = system_result("A", [(CLEAR, record("A", CLEAR, True)),
                                (AMBIGUOUS, record("A", AMBIGUOUS, True, False))]).ambiguity_detection
    assert (found.precision, found.recall, found.f1) == (None, 0.0, 0.0)


def test_bootstrap_interval():
    same = difference("C", "A", "m", [0.5] * 20)
    assert (same.difference, same.low, same.high) == (0.5, 0.5, 0.5)
    mixed = difference("C", "A", "m", [1.0] * 10 + [0.0] * 10)
    assert mixed == difference("C", "A", "m", [1.0] * 10 + [0.0] * 10), "the seed is fixed"
    # The normal approximation gives 0.5 +- 1.96 * sqrt(0.25 / 20) = 0.28 to 0.72.
    assert mixed.low == pytest.approx(0.28, abs=0.04) and mixed.high == pytest.approx(0.72, abs=0.04)


def test_differences_pair_the_same_question():
    records = {(s, q.id): record(s, q, s == "C") for s in "AC" for q in (CLEAR, CLEAR_2)}
    records |= {(s, AMBIGUOUS.id): record(s, AMBIGUOUS, True, s == "C") for s in "AC"}
    found = differences([CLEAR, CLEAR_2, AMBIGUOUS], records, ["A", "C"])
    assert [(d.baseline, d.metric, d.difference) for d in found] == [
        ("A", "All questions", 2.5 / 3), ("A", "Clear questions", 1.0), ("A", "Ambiguous questions", 0.5)]


def answer(sql):
    return {"status": "answer", "sql": sql, "assumptions": [], "missing": "", "closest_question": ""}


UNANSWERABLE = {"status": "unanswerable", "sql": "", "assumptions": [], "missing": "Web traffic", "closest_question": ""}


@pytest.fixture
def small(monkeypatch):
    """A benchmark of three questions, one of each type, run by system A one after the other."""
    monkeypatch.setattr(runner, "load", lambda split: [CLEAR, AMBIGUOUS, MISSING])
    monkeypatch.setattr(runner, "WORKERS", 1)
    monkeypatch.setattr(runner, "CALLS_IN_RESERVE", 0)


def test_stop_resume_and_publish(tmp_path, small, capsys):
    folder = tmp_path / "out"
    stopped = fake_client(tmp_path, answer(COUNT), TransportError("429", daily_limit=True))
    assert runner.run_benchmark("dev", ["A"], stopped, folder) == 1
    assert len(runner.read_records(folder)) == 1 and not (folder / "results.json").exists()
    assert "2 of 3 results are pending" in capsys.readouterr().out

    resumed = fake_client(tmp_path / "next-day", answer(COUNT), UNANSWERABLE)
    assert runner.run_benchmark("dev", ["A"], resumed, folder) == 0
    assert len(resumed.transport.requests) == 2, "the finished question is not repeated"
    results = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    assert results["systems"]["A"]["accuracy"]["overall"] == pytest.approx(2.5 / 3)
    assert results["questions"] == {"clear": 1, "ambiguous": 1, "unanswerable": 1}
    report = (folder / "report.md").read_text(encoding="utf-8")
    assert "Accounts marked active." in report and all(text in report for text in LIMITATIONS)

    again = fake_client(tmp_path / "third-day")
    assert runner.run_benchmark("dev", ["A"], again, folder) == 0, "a finished run only rewrites the report"


def test_a_clarifier_that_never_asks_is_pointed_out(tmp_path):
    records = {(s, q.id): record(s, q, *[True] * max(1, len(q.meanings))) for s in "AB" for q in QUESTIONS}
    run = {"split": "dev", "model": "m", "git_commit": "abc", "prompt_version": "1"}
    assert "System B was allowed to ask but never did" in runner.publish(tmp_path, run, QUESTIONS, records).limitations[-1]
    records["B", AMBIGUOUS.id].asked = True
    assert runner.publish(tmp_path, run, QUESTIONS, records).limitations == [*LIMITATIONS, HISTORY["dev"]]


def test_an_outage_leaves_questions_pending(tmp_path, small):
    client = fake_client(tmp_path, *[TransportError("503")] * 3, answer(COUNT), UNANSWERABLE)
    assert runner.run_benchmark("dev", ["A"], client, tmp_path / "out") == 1
    assert set(runner.read_records(tmp_path / "out")) == {("A", AMBIGUOUS.id), ("A", MISSING.id)}


def test_it_stops_before_the_last_calls(tmp_path, small, monkeypatch):
    monkeypatch.setattr(runner, "CALLS_IN_RESERVE", 10)
    client = fake_client(tmp_path, rpd=10)
    assert runner.run_benchmark("dev", ["A"], client, tmp_path / "out") == 1
    assert client.transport.requests == []


def test_a_run_never_mixes_versions(tmp_path, small, monkeypatch):
    client = fake_client(tmp_path, answer(COUNT), answer(COUNT), UNANSWERABLE)
    runner.run_benchmark("dev", ["A"], client, tmp_path / "out")
    monkeypatch.setattr(runner, "prompt_version", lambda: "changed")
    with pytest.raises(runner.NotReady, match="another prompt_version"):
        runner.run_benchmark("dev", ["A"], client, tmp_path / "out")


def test_the_test_split_needs_a_commit(tmp_path, small, monkeypatch):
    monkeypatch.setattr(runner, "git", lambda *args: " M config.toml" if args[0] == "status" else "abc")
    client = fake_client(tmp_path)
    with pytest.raises(runner.NotReady, match="Commit your changes first"):
        runner.run_benchmark("test", ["A"], client, tmp_path / "out")
    assert client.transport.requests == [] and not (tmp_path / "out").exists()
