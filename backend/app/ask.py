"""Ask one question from the command line, without clarification (system A).

Usage (from backend/):  python -m app.ask "How many orders were placed in May 2026?" [-v]
"""

import argparse
import sys

import psycopg

from app.cli import print_quota, set_up
from app.engine.answer import format_value, phrase_answer
from app.engine.direct import answer_directly
from app.llm.client import create_client
from app.llm.errors import LlmError
from app.sql.execute import QueryResult

SHOWN_ROWS = 10


def print_rows(result: QueryResult) -> None:
    print("\n" + " | ".join(result.columns))
    for row in result.rows[:SHOWN_ROWS]:
        print(" | ".join("-" if v is None else format_value(v, c) for v, c in zip(row, result.columns)))
    if len(result.rows) > SHOWN_ROWS:
        print(f"... {len(result.rows) - SHOWN_ROWS}{'+' if result.truncated else ''} more rows")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("question")
    parser.add_argument("--model")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every LLM call")
    args = parser.parse_args()
    set_up(args.verbose)
    try:
        client = create_client(args.model)
        client.check_model()
        outcome = answer_directly(args.question, client)
        if outcome.kind == "answered":
            text, replies = phrase_answer(args.question, outcome.result, client)
            outcome.replies += replies
            print(text)
            print_rows(outcome.result)
            for assumption in outcome.assumptions:
                print(f"Assumed: {assumption}")
            print(f"\nSQL: {outcome.result.sql}")
        elif outcome.kind == "unanswerable":
            print(f"I can't answer that. {outcome.missing}")
            if outcome.closest_question:
                print(f"You could ask: {outcome.closest_question}")
        else:
            print(f"Sorry, that did not work. {outcome.error}\n\nLast SQL: {outcome.sql or 'none'}")
        cached = sum(r.cached for r in outcome.replies)
        print(f"\n{client.model}: {len(outcome.replies)} LLM replies, {cached} from the cache")
        print_quota(client)
    except LlmError as error:
        print(error, file=sys.stderr)
        return 1
    except psycopg.OperationalError:
        print("The database is not reachable. Start it with: docker compose up -d --wait", file=sys.stderr)
        return 1
    return 0 if outcome.kind != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())
