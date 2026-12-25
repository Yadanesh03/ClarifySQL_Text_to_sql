"""Turn saved records into the published numbers. Pure Python: no LLM and no database."""

import random
from collections.abc import Callable, Iterable

from app.benchmark_results import Accuracy, Detection, Difference, SystemResult
from benchmark.dataset import Question
from benchmark.records import Record
from benchmark.systems import SYSTEMS

RESAMPLES = 10_000
SEED = 7
COMPARISONS = [("C", "A"), ("C", "B")]
COMPARED: dict[str, Callable[[Question], bool]] = {
    "All questions": lambda q: True,
    "Clear questions": lambda q: q.type == "clear",
    "Ambiguous questions": lambda q: q.type == "ambiguous",
}

Pairs = list[tuple[Question, Record]]


def mean(values: Iterable[float]) -> float | None:
    values = list(values)
    return sum(values) / len(values) if values else None


def _accuracy(pairs: Pairs, value: Callable[[Record], float]) -> Accuracy:
    def over(wanted: Callable[[Question], bool]) -> float | None:
        return mean(value(r) for q, r in pairs if wanted(q))

    return Accuracy(overall=over(lambda q: True), clear=over(lambda q: q.type == "clear"),
                    ambiguous=over(lambda q: q.type == "ambiguous"),
                    glossary_covered=over(lambda q: q.glossary_covered is True),
                    not_glossary_covered=over(lambda q: q.glossary_covered is False))


def _detection(pairs: Pairs, kind: str, flagged: Callable[[Record], bool]) -> Detection:
    """Precision is None if nothing was flagged: there is nothing to be precise about."""
    hits = sum(q.type == kind and flagged(r) for q, r in pairs)
    found, real = sum(flagged(r) for _, r in pairs), sum(q.type == kind for q, _ in pairs)
    return Detection(precision=hits / found if found else None, recall=hits / real if real else None,
                     f1=2 * hits / (found + real) if found + real else None)


def _latency(record: Record) -> float | None:
    """LLM seconds of one conversation, or None if a reply came from the cache and was not measured now."""
    if any(c.cached for c in record.first_calls + [c for d in record.dialogues for c in d.calls]):
        return None
    return sum(c.latency_s for c in record.first_calls) + mean(sum(c.latency_s for c in d.calls) for d in record.dialogues)


def system_result(system: str, pairs: Pairs) -> SystemResult:
    records = [r for _, r in pairs]
    return SystemResult(
        name=SYSTEMS[system],
        accuracy=_accuracy(pairs, lambda r: r.score), strict_accuracy=_accuracy(pairs, lambda r: r.strict_score),
        ambiguity_detection=_detection(pairs, "ambiguous", lambda r: r.asked),
        unanswerable_detection=_detection(pairs, "unanswerable",
                                          lambda r: any(d.kind == "unanswerable" for d in r.dialogues)),
        over_asking_rate=mean(r.asked for q, r in pairs if q.type == "clear"),
        # Per conversation: the two dialogues of an ambiguous question are averaged, not added up.
        clarifications_per_question=mean(mean(len(d.exchanges) for d in r.dialogues) for r in records),
        llm_calls_per_question=mean(len(r.first_calls) + mean(len(d.calls) for d in r.dialogues) for r in records),
        latency_s=mean(s for r in records if (s := _latency(r)) is not None))


def difference(system: str, baseline: str, metric: str, gaps: list[float]) -> Difference:
    """`gaps` holds score minus baseline score per question, so both systems are always resampled together."""
    rng = random.Random(f"{SEED}|{system}|{baseline}|{metric}")
    means = sorted(sum(rng.choices(gaps, k=len(gaps))) / len(gaps) for _ in range(RESAMPLES))
    return Difference(system=system, baseline=baseline, metric=metric, difference=mean(gaps),
                      low=means[int(0.025 * RESAMPLES)], high=means[int(0.975 * RESAMPLES) - 1])


def differences(questions: list[Question], records: dict[tuple[str, str], Record], systems: list[str]) -> list[Difference]:
    return [difference(system, baseline, metric,
                       [records[system, q.id].score - records[baseline, q.id].score for q in questions if wanted(q)])
            for system, baseline in COMPARISONS if system in systems and baseline in systems
            for metric, wanted in COMPARED.items()]
