"""Steps 3 and 4 of the clarification engine: compare the results and decide whether to ask. No LLM, no database."""

from dataclasses import dataclass

from app.config import get_config
from app.context import load_glossary
from app.engine.analysis import Analysis, Interpretation, Settled, business_text, is_resolved, label_of
from app.engine.compare import compare
from app.engine.linking import TermMatch
from app.engine.types import Clarification, Decision, Option
from app.sql.execute import QueryResult
from app.sql.validate import tables_read

READING = "reading"  # used when no single choice explains why the results differ


@dataclass
class Verdict:
    decision: Decision
    chosen: int | None = None  # index of the interpretation to answer with
    agreed: bool = False       # several readings, one result
    clarification: Clarification | None = None


# Step 3: compare

def has_evidence(result: QueryResult | None) -> bool:
    """Empty results, failures and results of only 0 or NULL say nothing about whether two readings agree."""
    return result is not None and any(value is not None and value != 0 for row in result.rows for value in row)


def _project(result: QueryResult, wanted: list[str]) -> list[tuple]:
    names = {w.lower() for w in wanted}
    keep = [i for i, column in enumerate(result.columns) if column.lower() in names]
    return [tuple(row[i] for i in keep) for row in result.rows] if keep else result.rows


def same_answer(a: QueryResult, b: QueryResult, first: Interpretation, second: Interpretation, analysis: Analysis) -> bool:
    if analysis.answer_focus == "entities":
        rows_a, rows_b = _project(a, first.entity_columns), _project(b, second.entity_columns)
    else:
        rows_a, rows_b = a.rows, b.rows
    if rows_a and rows_b and len(rows_a[0]) > len(rows_b[0]):
        rows_a, rows_b = rows_b, rows_a  # the narrower result has to be contained in the wider one
    return compare(rows_a, rows_b, analysis.ranking).match


def group_results(live: list[int], results: list[QueryResult | None], analysis: Analysis) -> list[list[int]]:
    """Interpretations with the same answer. One without evidence is always alone."""
    groups: list[list[int]] = []
    for i in live:
        for group in groups:
            j = group[0]
            if has_evidence(results[i]) and has_evidence(results[j]) and same_answer(
                    results[i], results[j], analysis.interpretations[i], analysis.interpretations[j], analysis):
                group.append(i)
                break
        else:
            groups.append([i])
    return groups


# Step 4: decide

def apply_policies(analysis: Analysis, settled: list[Settled]) -> list[int]:
    """The interpretations still in play: they respect the user's choices and the glossary's "assume" defaults."""
    live = list(range(len(analysis.interpretations)))

    def keep(name: str, value: str) -> None:
        nonlocal live
        if len({analysis.interpretations[i].value_of(name) for i in live}) > 1:
            live = [i for i in live if analysis.interpretations[i].value_of(name) == value] or live

    for choice in settled:
        if choice.value is not None:
            keep(choice.about, choice.value)
    for name, term in load_glossary().terms.items():
        if term.policy == "assume":
            keep(name, term.default)
    return live


def best_guess(live: list[int], results: list[QueryResult | None], analysis: Analysis) -> int:
    """The most likely reading: one that ran, follows the glossary defaults, and that the LLM listed first."""
    terms = load_glossary().terms

    def rank(i: int):
        choices = analysis.interpretations[i].choices
        return results[i] is None, sum(c.name in terms and c.value != terms[c.name].default for c in choices), i

    return min(live, key=rank)


def decide(analysis: Analysis, live: list[int], results: list[QueryResult | None], terms: list[TermMatch],
           settled: list[Settled], said: list[str], rounds: int) -> Verdict:
    """`said` is everything the user wrote in this conversation; `rounds` counts the questions already asked."""
    if analysis.status == "unanswerable":
        return Verdict(Decision(action="unanswerable", reason=analysis.missing))
    interpretations = analysis.interpretations
    may_ask = rounds < get_config().clarification.max_rounds
    groups = group_results(live, results, analysis)
    agreed = len(groups) == 1 and len(live) > 1
    details = {"groups": groups, "rounds": rounds}

    if len(groups) > 1:
        guess = best_guess(live, results, analysis)
        if not may_ask:
            return Verdict(Decision(action="best_guess", reason="The readings differ, but no more questions are allowed.",
                                    details=details), guess)
        clarification = _ask_what_separates(analysis, live, groups, settled)
        if clarification is None:
            return Verdict(Decision(action="best_guess", details=details,
                                    reason="The readings differ only in something the user already answered."), guess)
        why = "give different results" if all(has_evidence(results[i]) for i in live) else \
            "cannot be compared, because at least one result is empty, zero or failed"
        return Verdict(Decision(action="ask", reason=f"{len(live)} readings {why}; '{clarification.about}' separates "
                                                     "them best.", details=details), clarification=clarification)

    answered = {s.about for s in settled}
    glossary = load_glossary().terms
    tables = set().union(*(tables_read(interpretations[i].sql) for i in live))
    for match in terms:
        if glossary[match.term].policy != "ask" or match.term in answered:
            continue
        if not tables & set(glossary[match.term].tables):
            details.setdefault("other_sense", []).append(match.term)
            continue
        covered = len({interpretations[i].value_of(match.term) for i in live} - {None}) > 1
        if covered or is_resolved(match.term, match.phrase, analysis, said):
            continue
        if may_ask:
            return Verdict(Decision(action="ask", details=details, reason=f"The glossary says to ask about "
                                    f"'{match.term}', and neither the question nor the readings settle it."),
                           clarification=_ask_about_term(match, _question_for(match.term, analysis)))
        details.setdefault("left_open", []).append(match.term)

    guess = best_guess(live, results, analysis)
    if agreed:
        return Verdict(Decision(action="answer", reason=f"All {len(live)} readings give the same result.",
                                details=details), guess, agreed=True)
    return Verdict(Decision(action="answer", reason="There is one reading left.", details=details), guess)


def _question_for(name: str, analysis: Analysis) -> str:
    return next((business_text(p.question) for p in analysis.open_points if p.name == name and p.question.strip()), "")


def _ask_about_term(match: TermMatch, question: str) -> Clarification:
    meanings = load_glossary().terms[match.term].meanings
    return Clarification(about=match.term, question=question or f'What should "{match.phrase}" mean here?',
                         options=[Option(id=key, label=m.label) for key, m in meanings.items()])


def _ask_what_separates(analysis: Analysis, live: list[int], groups: list[list[int]],
                        settled: list[Settled]) -> Clarification | None:
    """The one choice after which the fewest different results are left on average."""
    limit = get_config().clarification.max_options
    interpretations, terms = analysis.interpretations, load_glossary().terms
    group_of = {i: number for number, group in enumerate(groups) for i in group}
    answered = {s.about for s in settled}
    names = [p.name for p in analysis.open_points] + [c.name for i in live for c in interpretations[i].choices]
    best, reopened = None, READING in answered
    for position, name in enumerate(dict.fromkeys(names)):
        parts: dict[str, list[int]] = {}
        for i in live:
            if (value := interpretations[i].value_of(name)) is not None:
                parts.setdefault(value, []).append(i)
        if len(parts) < 2 or sum(map(len, parts.values())) < len(live):
            continue
        if name in answered:
            reopened = True
            continue
        # The LLM sometimes puts a choice of its own under the name of a glossary term. Its labels must not be mixed with
        # the meanings of the term, which answer another question.
        is_term = name in terms and parts.keys() <= terms[name].meanings.keys()
        left = sum(len(part) * len({group_of[i] for i in part}) for part in parts.values()) / len(live)
        chosen = {value: next(c for c in interpretations[part[0]].choices if c.name == name) for value, part in parts.items()}
        labels = {value: label_of(c) if is_term or name not in terms else business_text(c.label) for value, c in chosen.items()}
        if left >= len(groups) or len({text.lower() for text in labels.values()}) < len(labels):
            continue
        asks = is_term and terms[name].policy == "ask"
        if best is None or (left, not asks, position) < best[0]:
            best = (left, not asks, position), name, labels, is_term

    if best is not None:
        _, name, labels, is_term = best
        if is_term:  # offer the meanings the LLM left out as well
            labels |= {k: m.label for k, m in terms[name].meanings.items() if k not in labels}
        question = _question_for(name, analysis) or "Which of these do you mean?"
        return Clarification(about=name, question=question,
                             options=[Option(id=k, label=v) for k, v in list(labels.items())[:limit]])
    if reopened:  # the user has already said what they mean; do not ask it again in other words
        return None
    # No single choice explains the difference, so offer whole readings: one per different result.
    options = [Option(id=str(g[0]), label=business_text(interpretations[g[0]].description)) for g in groups[:limit]]
    return Clarification(about=READING, question="Which of these do you mean?", options=options)
