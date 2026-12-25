"""Run the systems on the dev split and score them. For tuning only: these are not benchmark results.

Usage (from backend/):
  python -m benchmark.run_dev [--systems A,B,C] [--only dev-001,dev-002] [-v]
  python -m benchmark.run_dev --dry-run      estimate the test run from the last dev run; sends nothing
"""

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor

from app.cli import print_quota, set_up
from app.config import ROOT
from app.llm.client import LlmClient, create_client
from app.llm.errors import LlmError, LlmUnavailable
from benchmark.dataset import Question, load
from benchmark.systems import SYSTEMS, SystemRun, gold_rows, run_system, score

WORKERS = 4  # the client's limiter still keeps the request rate under the model's RPM
STATS_PATH = ROOT / ".cache" / "dev_stats.json"
TEST_SIZE = {"clear": 25, "ambiguous": 22, "unanswerable": 13}
TARGET_CALLS = 400


def show_details(question: Question, run: SystemRun) -> None:
    for number, dialogue in enumerate(run.dialogues[:1] if not run.asked else run.dialogues, 1):
        for asked, said in dialogue.exchanges:
            print(f"      [{number}] {asked.question} [{' / '.join(o.label for o in asked.options)}] -> {said}")
        outcome = dialogue.outcome
        for label, text in [("SQL", outcome.sql), ("first error", outcome.repaired_error), ("error", outcome.error),
                            ("missing", outcome.missing), ("assumed", "; ".join(outcome.assumptions)),
                            ("note", outcome.note)]:
            if text:
                print(f"      [{number}] {label}: {' '.join(text.split())}")
    for decision in run.decisions:
        print(f"      decision: {decision}")


def run_split(systems: list[str], questions: list[Question], client: LlmClient, verbose: bool, whole: bool = True) -> int:
    def attempt(job):
        try:
            return run_system(*job, client)
        except LlmUnavailable as error:
            return error

    jobs = [(s, q) for s in systems for q in questions]
    with ThreadPoolExecutor(WORKERS) as pool:
        runs = dict(zip([(s, q.id) for s, q in jobs], pool.map(attempt, jobs)))

    gold = gold_rows(questions)
    stats = json.loads(STATS_PATH.read_text(encoding="utf-8")) if STATS_PATH.exists() else {}
    pending = 0
    for system in systems:
        print(f"\nSystem {system} ({SYSTEMS[system]}) on the dev split, {client.model}")
        rows: dict[str, list] = {}
        for q in questions:
            run = runs[system, q.id]
            if isinstance(run, LlmUnavailable):
                pending += 1
                print(f"{q.id}  pending: {run}")
                continue
            result = score(q, run, gold[q.id])
            rows.setdefault(q.type, []).append((result, run))
            print(f"{q.id}  {q.type:<12} {'asked' if run.asked else run.dialogues[0].outcome.kind:<12} "
                  f"score {result.main:.1f}  strict {result.strict:.1f}  {q.question}")
            if verbose:
                show_details(q, run)
        print()
        for kind, found in rows.items():
            n = len(found)
            calls, user_calls, tokens = [sum(values) / n for values in zip(*(
                (len(r.system_replies), len(r.user_replies),
                 sum(x.input_tokens or 0 for x in r.system_replies + r.user_replies)) for _, r in found))]
            stats.setdefault(client.model, {}).setdefault(system, {})[kind] = {
                "calls": calls, "user_calls": user_calls, "tokens": tokens}
            print(f"{kind:<13} {n:>2} questions   score {sum(s.main for s, _ in found) / n:>4.0%}   "
                  f"strict {sum(s.strict for s, _ in found) / n:>4.0%}   asked {sum(r.asked for _, r in found) / n:>4.0%}   "
                  f"calls per question {calls:.1f} + {user_calls:.1f} by the simulated user")
    replies = [x for r in runs.values() if isinstance(r, SystemRun) for x in r.system_replies + r.user_replies]
    print(f"\n{len(replies)} LLM replies, {sum(r.cached for r in replies)} from the cache, "
          f"{max((r.input_tokens or 0 for r in replies), default=0)} input tokens at most")
    if whole:  # a few questions say nothing about the cost of a full run
        STATS_PATH.write_text(json.dumps(stats, indent=1), encoding="utf-8")
    if pending:
        print(f"{pending} question(s) pending: run the same command again later.")
    return 1 if pending else 0


def estimate(systems: list[str], client: LlmClient) -> int:
    stats = json.loads(STATS_PATH.read_text(encoding="utf-8")) if STATS_PATH.exists() else {}
    measured = stats.get(client.model, {})
    if missing := [s for s in systems if len(measured.get(s, {})) < len(TEST_SIZE)]:
        print(f"Run the dev split first for system {', '.join(missing)}.")
        return 1
    print(f"Estimate for the {sum(TEST_SIZE.values())} test questions on {client.model}, from the last dev run\n")
    total_calls = total_tokens = 0.0
    for system in systems:
        calls = sum(n * (measured[system][k]["calls"] + measured[system][k]["user_calls"]) for k, n in TEST_SIZE.items())
        tokens = sum(n * measured[system][k]["tokens"] for k, n in TEST_SIZE.items())
        total_calls, total_tokens = total_calls + calls, total_tokens + tokens
        print(f"{system}  about {calls:.0f} calls, {tokens:,.0f} input tokens")
    limits = client.limits
    minutes = max(total_calls / limits.rpm, total_tokens / limits.tpm)
    print(f"\nTotal: about {total_calls:.0f} calls (target under {TARGET_CALLS}, daily limit {limits.rpd}), "
          f"{total_tokens:,.0f} input tokens, at least {minutes:.0f} minutes at {limits.rpm} requests per minute")
    if total_calls > TARGET_CALLS:
        print("This is over the target.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--systems", default="A,B,C")
    parser.add_argument("--model")
    parser.add_argument("--only", help="comma-separated question IDs, to try a change on a few questions")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true", help="show SQL, clarifications and decisions")
    args = parser.parse_args()
    set_up()
    systems = args.systems.upper().split(",")
    if unknown := set(systems) - SYSTEMS.keys():
        parser.error(f"unknown system {', '.join(sorted(unknown))}")
    questions = load("dev")
    if args.only:
        wanted = set(args.only.split(","))
        if unknown := wanted - {q.id for q in questions}:
            parser.error(f"unknown question {', '.join(sorted(unknown))}")
        questions = [q for q in questions if q.id in wanted]
    try:
        client = create_client(args.model)
        client.check_model()
        code = (estimate(systems, client) if args.dry_run
                else run_split(systems, questions, client, args.verbose, whole=not args.only))
    except LlmError as error:
        print(error, file=sys.stderr)
        return 1
    print_quota(client)
    return code


if __name__ == "__main__":
    sys.exit(main())
