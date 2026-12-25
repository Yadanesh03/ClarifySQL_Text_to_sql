"""Run system A on the dev split and score it. For tuning only: these are not benchmark results.

Usage (from backend/):  python -m benchmark.run_dev [-v]
"""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import psycopg

from app.cli import print_quota, set_up
from app.config import get_secrets
from app.engine.direct import Outcome, answer_directly
from app.llm.client import create_client
from app.llm.errors import LlmError, LlmUnavailable
from benchmark.compare import compare
from benchmark.dataset import Question, load

WORKERS = 4  # the client's limiter still keeps the request rate under the model's RPM


@dataclass
class Score:
    main: float    # extra columns accepted; an ambiguous question is averaged over its meanings
    strict: float  # exactly the gold columns


def score(question: Question, outcome: Outcome, gold: list[list[tuple]]) -> Score:
    if question.type == "unanswerable":
        right = float(outcome.kind == "unanswerable")
        return Score(right, right)
    if outcome.kind != "answered":
        return Score(0.0, 0.0)
    found = [compare(rows, outcome.result.rows, meaning.ordered) for rows, meaning in zip(gold, question.meanings)]
    return Score(sum(c.match for c in found) / len(found), sum(c.strict for c in found) / len(found))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model")
    parser.add_argument("-v", "--verbose", action="store_true", help="show the SQL and assumptions of every question")
    args = parser.parse_args()
    set_up()
    questions = load("dev")
    try:
        client = create_client(args.model)
        client.check_model()
    except LlmError as error:
        print(error, file=sys.stderr)
        return 1

    def attempt(question: Question) -> Outcome | LlmUnavailable:
        try:
            return answer_directly(question.question, client)
        except LlmUnavailable as error:
            return error

    with ThreadPoolExecutor(WORKERS) as pool:
        outcomes = list(pool.map(attempt, questions))

    scores: dict[str, list[Score]] = {}
    pending, replies = 0, []
    print(f"System A on the dev split, {client.model}\n")
    with psycopg.connect(get_secrets().database_readonly_url, connect_timeout=30, autocommit=True) as conn:
        for question, outcome in zip(questions, outcomes):
            if isinstance(outcome, LlmUnavailable):
                pending += 1
                print(f"{question.id}  pending: {outcome}")
                continue
            gold = [conn.execute(m.sql).fetchall() for m in question.meanings]
            result = score(question, outcome, gold)
            scores.setdefault(question.type, []).append(result)
            replies += outcome.replies
            note = " (after a repair)" if outcome.repaired_error and outcome.kind == "answered" else ""
            print(f"{question.id}  {question.type:<12} {outcome.kind + note:<13} "
                  f"score {result.main:.1f}  strict {result.strict:.1f}  {question.question}")
            if args.verbose:
                for label, text in [("SQL", outcome.sql), ("first error", outcome.repaired_error),
                                    ("error", outcome.error), ("missing", outcome.missing),
                                    ("closest", outcome.closest_question), ("assumed", "; ".join(outcome.assumptions))]:
                    if text:
                        print(f"         {label}: {' '.join(text.split())}")

    print()
    for kind, found in scores.items():
        print(f"{kind:<13} {len(found):>2} questions   score {sum(s.main for s in found) / len(found):.0%}   "
              f"strict {sum(s.strict for s in found) / len(found):.0%}")
    if replies:
        live = [r for r in replies if not r.cached]
        print(f"\n{len(replies)} LLM replies, {len(replies) - len(live)} from the cache, "
              f"{max(r.input_tokens or 0 for r in replies)} input tokens at most")
    print_quota(client)
    if pending:
        print(f"{pending} question(s) pending: run the same command again later.")
    return 1 if pending else 0


if __name__ == "__main__":
    sys.exit(main())
