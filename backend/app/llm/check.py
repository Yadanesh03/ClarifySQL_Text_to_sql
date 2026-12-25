"""Check that every configured model exists, then measure one with 5 real prompts.

Usage (from backend/):  python -m app.llm.check [--model NAME] [--list-only]
"""

import argparse
import statistics
import sys

from pydantic import ValidationError

from app.cli import print_quota, set_up
from app.config import get_config
from app.engine.direct import DirectReply, answer_directly
from app.llm.client import create_client, extract_json
from app.llm.errors import LlmError, LlmUnavailable, QuotaExhausted

# Different shapes of answer: a count, a ranking, a join over dates, a list and an unanswerable one.
QUESTIONS = [
    "How many products are listed right now?",
    "Which 3 carriers delivered the most orders in 2025?",
    "Average days from order to delivery per month in 2026",
    "List the vendors based in Kerala with their onboarding dates",
    "What was our website bounce rate last week?",
]


def measure(client) -> bool:
    """Send the prompts live. The cache is not read, but the replies are saved for later runs."""
    replies, lost = [], 0
    for question in QUESTIONS:
        try:
            outcome = answer_directly(question, client, refresh=True)
        except QuotaExhausted:
            raise
        except LlmUnavailable as error:
            lost += 1
            print(f"  no reply | {question} | {error}")
            continue
        replies.append(outcome.replies)
        times = " + ".join(f"{r.latency_s:.1f}s" for r in outcome.replies)
        print(f"  {outcome.kind:<12} | {times} | {outcome.replies[0].input_tokens} tokens in | {question}")
    flat = [r for group in replies for r in group]
    failed = sum(r.failed_tries for r in flat) + lost * client.config.max_attempts
    if not flat:
        print("No reply at all: this model cannot be used now.")
        return False
    first_valid = sum(_is_valid(group[0]) for group in replies)
    latencies = [r.latency_s for r in flat]
    print(f"Failed requests (429, 5xx, timeouts): {failed} of {len(flat) + failed}")
    print(f"Valid JSON on the first try: {first_valid} of {len(replies)}")
    print(f"Latency: median {statistics.median(latencies):.1f}s, slowest {max(latencies):.1f}s")
    return not lost and first_valid == len(replies)


def _is_valid(reply) -> bool:
    try:
        DirectReply.model_validate_json(extract_json(reply.text))
        return True
    except ValidationError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model")
    parser.add_argument("--list-only", action="store_true", help="only check that the models exist; uses no quota")
    args = parser.parse_args()
    set_up()
    ok = True
    try:
        for model in get_config().llm.models:
            try:
                create_client(model).check_model()
                print(f"{model}: available")
            except LlmUnavailable:
                raise
            except LlmError as error:
                ok = False
                print(f"{model}: {error}")
        if not args.list_only:
            client = create_client(args.model)
            print(f"\nSending {len(QUESTIONS)} real prompts to {client.model}")
            ok &= measure(client)
            print_quota(client)
    except LlmError as error:
        print(error, file=sys.stderr)
        return 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
