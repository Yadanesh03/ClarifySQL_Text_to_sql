"""What the LLM is told about the business: the schema (from database comments), the glossary and "today"."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

import psycopg
import yaml
from pydantic import BaseModel, ConfigDict

from app.config import get_config, get_secrets
from app.db.seed import SCHEMA

GLOSSARY_PATH = Path(__file__).with_name("glossary.yaml")

CATALOG_SQL = """
SELECT c.relname, obj_description(c.oid, 'pg_class'), a.attname, format_type(a.atttypid, NULL),
       col_description(c.oid, a.attnum),
       EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conrelid = c.oid AND k.contype = 'p' AND a.attnum = ANY (k.conkey)),
       (SELECT k.confrelid::regclass::text FROM pg_constraint k
        WHERE k.conrelid = c.oid AND k.contype = 'f' AND k.conkey = ARRAY[a.attnum] LIMIT 1)
FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
WHERE c.relnamespace = %s::regnamespace AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY c.relname, a.attnum
"""


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    comment: str
    primary_key: bool
    references: str | None


@dataclass(frozen=True)
class Table:
    name: str
    comment: str
    columns: tuple[Column, ...]


@lru_cache
def load_schema() -> dict[str, Table]:
    with psycopg.connect(get_secrets().database_readonly_url, connect_timeout=30) as conn:
        rows = conn.execute(CATALOG_SQL, [SCHEMA]).fetchall()
    if not rows:
        raise RuntimeError("The database has no business tables. Run: python -m app.db.seed")
    columns: dict[tuple[str, str], list[Column]] = {}
    for table, table_comment, *column in rows:
        columns.setdefault((table, table_comment), []).append(Column(*column))
    return {name: Table(name, comment, tuple(cols)) for (name, comment), cols in columns.items()}


def schema_text(schema: dict[str, Table]) -> str:
    lines = []
    for table in schema.values():
        lines.append(f"{table.name}: {table.comment}")
        for c in table.columns:
            notes = " PK" * c.primary_key + (f" -> {c.references}" if c.references else "")
            lines.append(f"  {c.name} {c.type}{notes}: {c.comment}")
    return "\n".join(lines)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GlossaryMeaning(_Strict):
    label: str
    rule: str


class Term(_Strict):
    phrases: list[str]
    policy: Literal["ask", "assume"]
    tables: list[str] = []  # used by the decision logic only, not part of the prompt
    default: str
    meanings: dict[str, GlossaryMeaning]


class Glossary(_Strict):
    conventions: list[str]
    output_format: list[str]
    terms: dict[str, Term]


@lru_cache
def load_glossary() -> Glossary:
    return Glossary.model_validate(yaml.safe_load(GLOSSARY_PATH.read_text(encoding="utf-8")))


def glossary_text(glossary: Glossary) -> str:
    lines = ["Conventions:", *(f"- {c}" for c in glossary.conventions),
             "Output format:", *(f"- {c}" for c in glossary.output_format),
             "Terms:"]
    for name, term in glossary.terms.items():
        lines.append(f"{name} (words: {', '.join(term.phrases)}; policy: {term.policy}; default: {term.default})")
        lines += [f"  {key}: {meaning.rule}" for key, meaning in term.meanings.items()]
    return "\n".join(lines)


@lru_cache
def business_context() -> str:
    """The part of the prompt that every system shares, so that comparing them is fair."""
    today = get_config().data.today
    return f"""TODAY is {today:%A}, {today.isoformat()}. Work out every relative date from it. The data ends today.
"The last N days" means N days including today: date > DATE '{today.isoformat()}' - N.

SQL RULES
- PostgreSQL. Exactly one SELECT statement (WITH and UNION are fine). Never modify data.
- Use only the tables and columns below, without a schema prefix.
- Write dates as literals such as DATE '{today.isoformat()}'. now(), CURRENT_DATE and similar are blocked.
- Use common aggregate, window, text, numeric and date functions only.
- Return only the columns the question asks for, with readable names. Add a LIMIT only if the question gives a number.
- One overall figure ("how many", "what percentage") is one row. To count groups that meet a condition, put the GROUP BY and
  HAVING in a subquery and count its rows outside. Add a breakdown only if the question asks for one.
- Revenue, sales and spend on customer orders come from order_items, never from payment amounts.
- Joining order_items to several child tables at once can count rows twice. Aggregate first when needed.

DATABASE (amounts in INR; "->" marks a foreign key)
{schema_text(load_schema())}

BUSINESS GLOSSARY
{glossary_text(load_glossary())}"""
