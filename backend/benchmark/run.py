"""The benchmark: run systems A, B and C on the newest frozen test split, then write results.json and report.md.

Usage (from backend/):
  python -m benchmark.run --dry-run          estimate calls, tokens and time; sends nothing
  python -m benchmark.run                    run, or resume where the last run stopped
  python -m benchmark.run --split dev        rehearsal on the dev split; its output goes to .cache

Every question is saved when it is done. If the daily quota runs out, run the same command after the reset.
Nothing is published while a question is pending. Questions are never printed, only their IDs.
"""

import argparse
import hashlib
import json
import subprocess
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from app.benchmark_results import RESULTS_DIR, TEST_SPLITS, BenchmarkResults
from app.cli import print_quota, set_up
from app.config import ROOT
from app.llm.client import LlmClient, create_client
from app.llm.errors import LlmError, LlmUnavailable, QuotaExhausted
from benchmark.dataset import DATA_DIR, Question, checksum, load
from benchmark.metrics import differences, system_result
from benchmark.records import Record, make_record
from benchmark.report import HISTORY, LIMITATIONS, NEVER_ASKED, write_report
from benchmark.run_dev import WORKERS, estimate
from benchmark.systems import SYSTEMS, gold_rows, run_system

CALLS_IN_RESERVE = 10   # stop starting questions here, so that those under way can finish
MAX_UNAVAILABLE = 5     # stop when the API keeps failing instead of using up the quota on retries
# Everything that can change an answer. The report and the metrics can be improved without a new run.
DECISIVE = ["config.toml", "backend/app/glossary.yaml", "backend/app/context.py", "backend/app/db/schema.sql",
            "backend/app/db/generate.py", "backend/app/engine/*.py", "backend/app/sql/*.py", "backend/app/llm/client.py",
            "backend/app/llm/gemini.py", "backend/benchmark/systems.py", "backend/benchmark/simulated_user.py"]

Key = tuple[str, str]  # system, question ID


class NotReady(Exception):
    """The run must not start or continue. The message says what to do."""


def prompt_version() -> str:
    """Changes whenever a prompt, a setting or the code of a system changes."""
    digest = hashlib.sha256()
    for pattern in DECISIVE:
        for path in sorted(ROOT.glob(pattern)):
            digest.update(path.name.encode() + b"\0" + path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()[:12]


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def committed_state() -> str:
    """The current commit. Refuses uncommitted changes, apart from the results themselves."""
    results = RESULTS_DIR.relative_to(ROOT).as_posix()
    if changed := git("status", "--porcelain", "--", ".", f":(exclude){results}"):
        raise NotReady(f"Commit your changes first, so that the results name the code that produced them:\n{changed}")
    return git("rev-parse", "HEAD")


def open_run(folder: Path, expected: dict, git_commit: str) -> dict:
    """The description of the run in this folder, new or resumed. One run never mixes versions."""
    path = folder / "run.json"
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        if changed := [name for name, value in expected.items() if saved[name] != value]:
            raise NotReady(f"The unfinished or finished run in {folder} used another {' and '.join(changed)}. "
                           "Restore that version, or move the folder away to start a new run.")
        return saved
    run = {**expected, "git_commit": git_commit, "started_at": datetime.now().isoformat(timespec="seconds")}
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run, indent=1) + "\n", encoding="utf-8")
    return run


def read_records(folder: Path) -> dict[Key, Record]:
    path = folder / "records.jsonl"
    if not path.exists():
        return {}
    found = [Record.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return {(r.system, r.question_id): r for r in found}


def run_questions(jobs: list[tuple[str, Question]], client: LlmClient, folder: Path) -> list[str]:
    """Run and save the jobs. Returns why some are still pending, without repeating a reason."""
    gold = gold_rows(list({q.id: q for _, q in jobs}.values()))
    stop, problems = threading.Event(), []

    def attempt(system: str, question: Question) -> Record | None:
        if not stop.is_set() and client.remaining_today() <= CALLS_IN_RESERVE:
            problems.append(f"Only {client.remaining_today()} calls are left today.")
            stop.set()
        return None if stop.is_set() else make_record(system, question, run_system(system, question, client), gold[question.id])

    done = failed = 0
    with (folder / "records.jsonl").open("a", encoding="utf-8", newline="\n") as file, ThreadPoolExecutor(WORKERS) as pool:
        futures = {pool.submit(attempt, *job): job for job in jobs}
        try:
            for future in as_completed(futures):
                system, question = futures[future]
                try:
                    record = future.result()
                except LlmUnavailable as error:
                    problems.append(str(error))
                    failed += 1
                    if isinstance(error, QuotaExhausted) or failed >= MAX_UNAVAILABLE:
                        stop.set()
                    continue
                if record:
                    file.write(record.model_dump_json() + "\n")
                    file.flush()
                    done += 1
                    print(f"[{done}/{len(jobs)}] {question.id} {system}", flush=True)
        finally:
            stop.set()  # after an error or Ctrl+C: finish what is under way, start nothing new
    return list(dict.fromkeys(problems))


def publish(folder: Path, run: dict, questions: list[Question], records: dict[Key, Record]) -> BenchmarkResults:
    systems = [s for s in SYSTEMS if all((s, q.id) in records for q in questions)]
    used = {(s, q.id): records[s, q.id] for s in systems for q in questions}
    silent = [NEVER_ASKED.format(system=s) for s in systems if s != "A" and not any(used[s, q.id].asked for q in questions)]
    results = BenchmarkResults(
        split=run["split"], model=run["model"], finished_at=max(r.finished_at for r in used.values())[:10], git_commit=run["git_commit"],
        prompt_version=run["prompt_version"], questions=dict(Counter(q.type for q in questions)),
        systems={s: system_result(s, [(q, used[s, q.id]) for q in questions]) for s in systems},
        differences=differences(questions, used, systems), limitations=LIMITATIONS + [HISTORY[run["split"]]] + silent)
    (folder / "results.json").write_text(results.model_dump_json(indent=1) + "\n", encoding="utf-8")
    (folder / "report.md").write_text(write_report(results, questions, used), encoding="utf-8")
    return results


def run_benchmark(split: str, systems: list[str], client: LlmClient, folder: Path) -> int:
    questions, records = load(split), read_records(folder)
    jobs = [(s, q) for q in questions for s in systems if (s, q.id) not in records]
    # Only finished runs may be reported from a changed working tree: that sends nothing.
    commit = committed_state() if jobs and split in TEST_SPLITS else git("rev-parse", "HEAD")
    run = open_run(folder, {"model": client.model, "split": split, "prompt_version": prompt_version(),
                            "dataset_checksum": checksum(DATA_DIR / f"{split}.json")}, commit)
    if jobs:
        client.check_model()
        problems = run_questions(jobs, client, folder)
        records = read_records(folder)
        if pending := [(s, q.id) for s, q in jobs if (s, q.id) not in records]:
            print("\n" + "\n".join(problems))
            print(f"{len(pending)} of {len(questions) * len(systems)} results are pending, so nothing is published. "
                  "Everything else is saved. Run the same command again to resume; the daily quota resets at "
                  f"{client.store.reset_time():%d %b %Y, %H:%M}.")
            return 1
    results = publish(folder, run, questions, records)
    print()
    for key, system in results.systems.items():
        a = system.accuracy
        print(f"{key}  {system.name:<20} all {a.overall:>4.0%}   clear {a.clear:>4.0%}   ambiguous {a.ambiguous:>4.0%}   "
              f"asked on clear {system.over_asking_rate:>4.0%}")
    print(f"\nWritten to {folder}: results.json and report.md")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", choices=[*TEST_SPLITS, "dev"], default=TEST_SPLITS[-1])
    parser.add_argument("--systems", default="A,B,C")
    parser.add_argument("--model")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    set_up()
    systems = args.systems.upper().split(",")
    if unknown := set(systems) - SYSTEMS.keys():
        parser.error(f"unknown system {', '.join(sorted(unknown))}")
    try:
        client = create_client(args.model)
        base = RESULTS_DIR / args.split if args.split in TEST_SPLITS else ROOT / ".cache" / "benchmark-dev"
        code = estimate(systems, client) if args.dry_run else run_benchmark(args.split, systems, client, base / client.model)
    except (LlmError, NotReady) as error:
        print(error, file=sys.stderr)
        return 1
    print_quota(client)
    return code


if __name__ == "__main__":
    sys.exit(main())
