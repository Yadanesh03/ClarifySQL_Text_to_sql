"""Check the benchmark questions against the database and write the review sheet.

Usage (from backend/):  python -m benchmark.check_dataset [dev test ...]
"""

import csv
import sys
from collections import Counter

import psycopg
import sqlglot
from sqlglot import exp

from app.config import get_secrets
from app.engine.compare import compare
from benchmark.dataset import DATA_DIR, Question, load

SAMPLE_ROWS = 5


def run(conn: psycopg.Connection, sql: str) -> list[tuple]:
    return conn.execute(sql).fetchall()


def ranking_ties(conn, sql: str, ordered: bool) -> str | None:
    """Explain a tie that would make the answer to a "top N" question arbitrary, or return None."""
    tree = sqlglot.parse_one(sql, read="postgres")
    limit, order = tree.args.get("limit"), tree.args.get("order")
    if not limit or not order:
        return None
    count = int(limit.expression.name)
    probe = tree.copy()
    for i, term in enumerate(order.expressions):
        # An alias from the SELECT list cannot be selected again, so use the expression behind it.
        aliases = {e.alias: e.this for e in tree.expressions if isinstance(e, exp.Alias)}
        value = aliases.get(term.this.name, term.this) if isinstance(term.this, exp.Column) else term.this
        probe = probe.select(exp.alias_(value.copy(), f"rank_{i}"))
    width = len(order.expressions)
    values = [row[-width:] for row in run(conn, probe.limit(count + 1).sql(dialect="postgres"))]
    if len(values) > count and values[count - 1] == values[count]:
        return "tie at the cut-off"
    if ordered and len(set(values[:count])) < len(values[:count]):
        return "tie inside an ordered answer"
    return None


def problems(conn, question: Question) -> list[str]:
    found, results = [], []
    for number, meaning in enumerate(question.meanings, 1):
        try:
            rows = run(conn, meaning.sql)
        except psycopg.Error as error:
            found.append(f"meaning {number}: {error}")
            continue
        results.append(rows)
        if not rows or all(value in (None, 0) for row in rows for value in row):
            found.append(f"meaning {number}: the answer is empty, NULL or zero")
        if tie := ranking_ties(conn, meaning.sql, meaning.ordered):
            found.append(f"meaning {number}: {tie}")
    if len(results) == 2:
        ordered = all(m.ordered for m in question.meanings)
        if compare(results[0], results[1], ordered).match or compare(results[1], results[0], ordered).match:
            found.append("both meanings give the same answer")
    return found


def write_review_sheet(conn, split: str, questions: list[Question]) -> None:
    with open(DATA_DIR / f"review_{split}.csv", "w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["id", "type", "difficulty", "ambiguity_type", "glossary_covered", "question",
                         "intent_or_missing_data", "gold_sql", "row_count", "sample_rows"])
        for q in questions:
            shared = [q.id, q.type, q.difficulty, q.ambiguity_type, q.glossary_covered, q.question]
            for m in q.meanings:
                rows = run(conn, m.sql)
                sample = "\n".join(" | ".join(str(v) for v in row) for row in rows[:SAMPLE_ROWS])
                writer.writerow(shared + [m.intent, m.sql, len(rows), sample])
            if not q.meanings:
                writer.writerow(shared + [q.missing, "", "", ""])


def main(splits: list[str]) -> int:
    failures = 0
    with psycopg.connect(get_secrets().database_readonly_url, connect_timeout=30, autocommit=True) as conn:
        for split in splits:
            questions = load(split)
            types = Counter(q.type for q in questions)
            covered = sum(bool(q.glossary_covered) for q in questions)
            print(f"{split}: {len(questions)} questions {dict(types)}, "
                  f"{covered} of {types['ambiguous']} ambiguities covered by the glossary")
            print("  ambiguity types:", dict(Counter(q.ambiguity_type for q in questions if q.ambiguity_type)))
            print("  difficulty:", dict(Counter(q.difficulty for q in questions)))
            for q in questions:
                for problem in problems(conn, q):
                    failures += 1
                    print(f"  PROBLEM {q.id}: {problem}")
            write_review_sheet(conn, split, questions)
    print("No problems found" if not failures else f"{failures} problem(s)")
    return failures


if __name__ == "__main__":
    sys.exit(1 if main(sys.argv[1:] or ["dev", "test", "test2"]) else 0)
