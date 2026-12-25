"""The saved benchmark results: written by the benchmark, read by the API and shown on the benchmark page."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict

from app.config import ROOT, get_config

RESULTS_DIR = ROOT / "backend" / "benchmark" / "results"  # one folder per test split, and in it one per model
# A test split is used for one run. Once its results have been seen, a changed engine needs new questions.
TEST_SPLITS = ["test", "test2"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Accuracy(_Strict):
    """Shares from 0 to 1. None when there was nothing to measure."""
    overall: float
    clear: float
    ambiguous: float
    glossary_covered: float | None
    not_glossary_covered: float | None


class Detection(_Strict):
    precision: float | None
    recall: float | None
    f1: float | None


class SystemResult(_Strict):
    name: str
    accuracy: Accuracy         # extra columns accepted
    strict_accuracy: Accuracy  # exactly the gold columns
    ambiguity_detection: Detection
    unanswerable_detection: Detection
    over_asking_rate: float
    clarifications_per_question: float
    llm_calls_per_question: float
    latency_s: float | None    # LLM time per question, without cached calls and rate-limit waiting


class Difference(_Strict):
    """How much better `system` is than `baseline`, with a 95% bootstrap interval."""
    system: str
    baseline: str
    metric: str
    difference: float
    low: float
    high: float


class BenchmarkResults(_Strict):
    split: str = "test"
    model: str
    finished_at: str
    git_commit: str
    prompt_version: str
    questions: dict[str, int]  # by type
    systems: dict[str, SystemResult]
    differences: list[Difference]
    limitations: list[str]


def load_results(path: Path | None = None) -> BenchmarkResults | None:
    """The newest results of the configured model. None if the benchmark has not run yet."""
    paths = [path] if path else [RESULTS_DIR / split / get_config().llm.model / "results.json" for split in reversed(TEST_SPLITS)]
    newest = next((p for p in paths if p.exists()), None)
    return BenchmarkResults.model_validate_json(newest.read_text(encoding="utf-8")) if newest else None
