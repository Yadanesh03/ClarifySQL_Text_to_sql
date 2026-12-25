"""Decide whether LLM-written SQL may run. Everything not known to be safe is rejected.

This is the first of two barriers. The second is the database role, which can only read the business schema.
"""

import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.config import get_config
from app.context import Table
from app.db.seed import SCHEMA

MAX_LENGTH = 20_000

# sqlglot expression classes. A function sqlglot does not know has the class Anonymous and is never allowed.
ALLOWED_FUNCTIONS = set("""
And Or Xor Case If Coalesce Nullif Greatest Least Exists Cast
Count Sum Avg Min Max Stddev StddevPop StddevSamp Variance VariancePop Corr Median Mode
PercentileCont PercentileDisc GroupConcat ArrayAgg LogicalAnd LogicalOr
RowNumber Rank DenseRank PercentRank CumeDist Ntile Lag Lead FirstValue LastValue NthValue
Abs Round Ceil Floor Trunc Sign Sqrt Pow Exp Ln Log Mod WidthBucket
Lower Upper Initcap Trim Length Left Right Substring Replace SplitPart StrPosition Concat ConcatWs
RegexpLike RegexpILike RegexpReplace
Extract TimestampTrunc DateTrunc TimeToStr StrToDate Date DateFromParts MakeInterval
Array Unnest GenerateSeries ExplodingGenerateSeries
""".split())

CLOCK_FUNCTIONS = {"CurrentDate", "CurrentTime", "CurrentTimestamp", "CurrentDatetime", "Localtime", "Localtimestamp"}
CLOCK_NAMES = {"now", "clock_timestamp", "statement_timestamp", "transaction_timestamp", "timeofday", "age"}
# PostgreSQL reads these strings as the current date or time when they are used as a date.
CLOCK_LITERAL = re.compile(r"\s*(now|today|tomorrow|yesterday)(\s+[\d:.+\- ]+)?\s*", re.IGNORECASE)

ALLOWED_TYPES = {exp.DataType.Type[t] for t in """
DATE TIMESTAMP TIMESTAMPTZ TIMESTAMPNTZ INTERVAL DECIMAL INT BIGINT SMALLINT FLOAT DOUBLE TEXT VARCHAR CHAR BOOLEAN ARRAY
""".split() if t in exp.DataType.Type.__members__}

FORBIDDEN_NODES = (exp.DML, exp.DDL, exp.Command, exp.Into, exp.Lock, exp.Parameter, exp.Placeholder,
                   exp.TableSample, exp.ObjectIdentifier)
SYSTEM_COLUMNS = {"ctid", "xmin", "xmax", "cmin", "cmax", "tableoid"}


class SqlRejected(ValueError):
    """The SQL breaks a safety rule. The message is written so that the LLM can fix the query."""


def validate(sql: str, schema: dict[str, Table]) -> str:
    """Return the SQL to run, or raise SqlRejected.

    The returned text is generated from the tree that was checked, so nothing that sqlglot
    and PostgreSQL might read differently (comments, odd quoting) reaches the database.
    """
    tree = _parse(sql)
    for node in tree.walk():
        _check_node(node)
    _check_names(tree, schema)
    _check_counts(tree)
    return tree.sql(dialect="postgres", comments=False)


def _parse(sql: str) -> exp.Expr:
    if len(sql) > MAX_LENGTH:
        raise SqlRejected("The query is too long.")
    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except (SqlglotError, RecursionError) as error:
        message = error.errors[0].get("description") if getattr(error, "errors", None) else "it is malformed"
        raise SqlRejected(f"The SQL could not be parsed: {message}") from error
    if len(statements) != 1:
        raise SqlRejected(f"Exactly one SELECT statement is allowed, found {len(statements)}.")
    if not isinstance(statements[0], (exp.Select, exp.SetOperation, exp.Subquery)):
        raise SqlRejected("Only SELECT statements are allowed.")
    return statements[0]


def _check_node(node: exp.Expr) -> None:
    kind = type(node).__name__
    if isinstance(node, FORBIDDEN_NODES):
        raise SqlRejected(f"Only plain SELECT queries are allowed, not {kind.upper()}.")
    if isinstance(node, exp.CTE) and not isinstance(node.this, exp.Query):
        raise SqlRejected("A WITH clause may only contain SELECT queries.")
    if isinstance(node, exp.Literal) and node.is_string and CLOCK_LITERAL.fullmatch(node.this):
        raise SqlRejected(_clock_message(f"'{node.this}'"))
    if isinstance(node, exp.Func):
        name = node.name.lower() if isinstance(node, exp.Anonymous) else kind
        if name in CLOCK_FUNCTIONS or name in CLOCK_NAMES:
            raise SqlRejected(_clock_message(name))
        if name not in ALLOWED_FUNCTIONS:
            raise SqlRejected(f"The function {name} is not allowed.")
    if isinstance(node, exp.DataType) and node.this not in ALLOWED_TYPES:
        raise SqlRejected(f"The type {node.sql('postgres')} is not allowed.")


def tables_read(sql: str) -> set[str]:
    """The names of the tables a query mentions; empty if it cannot be parsed."""
    try:
        return {t.name.lower() for t in sqlglot.parse_one(sql, read="postgres").find_all(exp.Table)}
    except SqlglotError:
        return set()


def limits_in(sql: str) -> list[str]:
    """The numbers that a query compares something with, apart from 0, 1 and 100."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except SqlglotError:
        return []
    found = [side.name for comparison in tree.find_all(exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)
             for side in comparison.args.values() if isinstance(side, exp.Literal) and not side.is_string]
    return [n for n in dict.fromkeys(found) if n not in ("0", "1", "100")]


def grain(sql: str, key: str) -> str:
    """How a query treats rows that share a key: "grouped", "distinct", "average", "count", or "" if it does not matter."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except SqlglotError:
        return ""
    if any(c.name.lower() == key for group in tree.find_all(exp.Group) for c in group.find_all(exp.Column)):
        return "grouped"
    if any(c.name.lower() == key for distinct in tree.find_all(exp.Distinct) for c in distinct.find_all(exp.Column)):
        return "distinct"
    return "average" if tree.find(exp.Avg) else "count" if tree.find(exp.Count) else ""


def match_parts_of_names(sql: str, parts: set[tuple[str, str]], schema: dict[str, Table]) -> str:
    """Turn name = 'Patel' into a partial match where no stored name is "Patel", but some contain it.

    `parts` holds (table.column, lower-case text) for every text that is known to be only a part of the stored names.
    """
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except SqlglotError:
        return sql
    tables, changed = _business_tables(tree, schema), False
    for test in list(tree.find_all(exp.EQ, exp.Like, exp.ILike)):
        for column, text in ((test.this, test.expression), (test.expression, test.this)):
            column = column.this if isinstance(column, (exp.Lower, exp.Upper)) else column
            if not (isinstance(column, exp.Column) and isinstance(text, exp.Literal) and text.is_string):
                continue
            if any((name, text.this.strip().lower()) in parts for name in _stored_columns(column, tables, schema)):
                pattern = exp.Literal.string(f"%{text.this.strip()}%")
                test.replace(exp.ILike(this=column.copy(), expression=pattern))
                changed = True
                break
    return tree.sql(dialect="postgres") if changed else sql


def _business_tables(tree: exp.Expr, schema: dict[str, Table]) -> dict[str, set[str]]:
    """Alias -> the business tables it stands for."""
    tables: dict[str, set[str]] = {}
    for table in tree.find_all(exp.Table):
        if table.name.lower() in schema:
            tables.setdefault((table.alias or table.name).lower(), set()).add(table.name.lower())
    return tables


def _stored_columns(column: exp.Column, tables: dict[str, set[str]], schema: dict[str, Table]) -> set[str]:
    """What a column can refer to, as table.column. Without a qualifier, or with that of a subquery, every table read that has
    such a column counts."""
    name, candidates = column.name.lower(), tables.get(column.table.lower()) or set().union(*tables.values())
    return {f"{table}.{name}" for table in candidates if any(c.name == name for c in schema[table].columns)}


def columns_read(sql: str, schema: dict[str, Table]) -> set[str]:
    """The business columns a query mentions, as table.column; empty if it cannot be parsed."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except SqlglotError:
        return set()
    tables = _business_tables(tree, schema)
    return set().union(*(_stored_columns(column, tables, schema) for column in tree.find_all(exp.Column)))


def _clock_message(name: str) -> str:
    return f"{name} is not allowed because it depends on the clock. Use DATE '{get_config().data.today}' as today."


def _check_names(tree: exp.Expr, schema: dict[str, Table]) -> None:
    ctes = {_fold(cte.args["alias"].this) for cte in tree.find_all(exp.CTE)}
    sources: dict[str, set[str | None]] = {}  # alias -> business tables it stands for; None for anything else
    for table in tree.find_all(exp.Table):
        name = _fold(table.this) if isinstance(table.this, exp.Identifier) else None
        qualifier = _fold(table.args["db"]) if table.args.get("db") else None
        if table.args.get("catalog") or qualifier not in (None, SCHEMA):
            raise SqlRejected(f"Only the business tables may be read, not {table.sql('postgres')}.")
        if name is not None and name not in schema and (qualifier or name not in ctes):
            raise SqlRejected(f"There is no table {name}. Available tables: {', '.join(schema)}.")
        alias = _fold(table.args["alias"].this) if table.alias else name
        is_business = name in schema and (qualifier or name not in ctes)
        sources.setdefault(alias, set()).add(name if is_business else None)

    # Names the query defines itself: output columns, CTEs, subqueries and their column lists.
    defined = ctes | set(sources) | {_fold(a.args["alias"]) for a in tree.find_all(exp.Alias)}
    for alias in tree.find_all(exp.TableAlias):
        defined |= {_fold(i) for i in [alias.this, *(alias.args.get("columns") or [])] if isinstance(i, exp.Identifier)}
    all_columns = {c.name for t in schema.values() for c in t.columns}

    for column in tree.find_all(exp.Column):
        if isinstance(column.this, exp.Star):
            continue
        name, table = _fold(column.this), _fold(column.args["table"]) if column.args.get("table") else None
        if name in SYSTEM_COLUMNS:
            raise SqlRejected(f"The system column {name} is not allowed.")
        tables = sources.get(table, {None})
        if None in tables:
            known = name in all_columns or name in defined
        else:
            known = any(name == c.name for t in tables for c in schema[t].columns)
        if not known:
            raise SqlRejected(f"There is no column {column.sql('postgres')}.")


def _check_counts(tree: exp.Expr) -> None:
    """Counting distinct X within groups of X gives 1 in every row. It is not unsafe, but never what was asked."""
    for select in tree.find_all(exp.Select):
        group = select.args.get("group")
        keys = {key.sql("postgres").lower() for key in group.expressions} if group else set()
        for output in select.expressions:
            count = output.unalias()
            if (isinstance(count, exp.Count) and isinstance(count.this, exp.Distinct)
                    and {e.sql("postgres").lower() for e in count.this.expressions} & keys):
                raise SqlRejected(f"{count.sql('postgres')} is always 1, because the query groups by the same column. To count the "
                                  "groups, put the GROUP BY and HAVING in a subquery and count its rows outside.")


def _fold(identifier: exp.Expr) -> str:
    """The name as PostgreSQL sees it: unquoted identifiers are lower-cased."""
    return identifier.name if identifier.args.get("quoted") else identifier.name.lower()
