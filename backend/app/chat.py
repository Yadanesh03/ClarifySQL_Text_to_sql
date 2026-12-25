"""Chat with the clarification engine from the command line.

Usage (from backend/):  python -m app.chat ["first question"] [-v]
"""

import argparse
import sys

import psycopg

from app.cli import print_quota, set_up
from app.engine.answer import format_value
from app.engine.session import SessionError, Sessions
from app.engine.types import UserReply
from app.llm.client import create_client
from app.llm.errors import LlmError

SHOWN_ROWS = 10


def show_answer(answer: dict) -> None:
    if answer["kind"] == "unanswerable":
        print(f"I can't answer that. {answer['missing']}")
        if answer["closest_question"]:
            print(f"You could ask: {answer['closest_question']}")
        return
    if answer["kind"] == "failed":
        print(f"Sorry, that did not work. {answer['error']}")
        return
    print(answer["text"])
    if len(answer["rows"]) > 1 or len(answer["columns"]) > 1:
        print("\n" + " | ".join(answer["columns"]))
        for row in answer["rows"][:SHOWN_ROWS]:
            print(" | ".join("-" if v is None else format_value(v, c) for v, c in zip(row, answer["columns"])))
        if answer["row_count"] > SHOWN_ROWS:
            print(f"... {answer['row_count'] - SHOWN_ROWS} more rows")
    for line in filter(None, [answer["note"], *(f"* {a}" for a in answer["assumptions"])]):
        print(line)
    print(f"SQL: {answer['sql']}")


def read(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def ask_user(clarification: dict) -> UserReply | None:
    print(clarification["question"])
    for number, option in enumerate(clarification["options"], 1):
        print(f"  {number}. {option['label']}")
    text = read("Number, your own words, or g for my best guess: ")
    if not text:
        return None
    if text.lower() == "g":
        return UserReply(best_guess=True)
    if text.isdigit() and 1 <= int(text) <= len(clarification["options"]):
        return UserReply(option_id=clarification["options"][int(text) - 1]["id"])
    return UserReply(text=text)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("question", nargs="?")
    parser.add_argument("-v", "--verbose", action="store_true", help="show LLM calls and decisions")
    args = parser.parse_args()
    set_up(args.verbose)
    try:
        client = create_client()
        client.check_model()
        sessions = Sessions(client)
        conversation = sessions.create()
        question = args.question or read("Question (empty to stop): ")
        while question:
            turn = sessions.ask(conversation, question)
            while turn["status"] == "waiting":
                reply = ask_user(turn["clarifications"][-1])
                if reply is None:
                    break
                turn = sessions.reply(turn["clarifications"][-1]["id"], reply)
            if turn["answer"]:
                show_answer(turn["answer"])
            question = read("\nQuestion (empty to stop): ")
        print_quota(client)
    except (LlmError, SessionError) as error:
        print(error, file=sys.stderr)
        return 1
    except psycopg.OperationalError:
        print("The database is not reachable. Start it with: docker compose up -d --wait", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
