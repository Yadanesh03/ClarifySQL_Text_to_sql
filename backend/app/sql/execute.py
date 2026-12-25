"""Validate and run LLM-written SQL with the read-only role."""

import time
from dataclasses import dataclass

import psycopg

from app.config import get_config, get_secrets
from app.context import load_schema
from app.sql.validate import SqlRejected, validate


class SqlFailed(Exception):
    """The SQL was rejected or failed in PostgreSQL. The message explains why, for the repair attempt."""


@dataclass(frozen=True)
class QueryResult:
    sql: str  # exactly what ran
    columns: list[str]
    rows: list[tuple]
    truncated: bool  # the query had more rows than max_rows
    seconds: float


def run_query(sql: str) -> QueryResult:
    config = get_config().database
    started = time.perf_counter()
    try:
        safe_sql = validate(sql, load_schema())
    except SqlRejected as error:
        raise SqlFailed(str(error)) from error
    try:
        with psycopg.connect(get_secrets().database_readonly_url, connect_timeout=10) as conn:
            conn.read_only = True
            conn.execute("SELECT set_config('statement_timeout', %s, true)", [str(config.statement_timeout_ms)])
            # A cursor on the server keeps a huge result out of memory. Plan it as if every row will be read.
            conn.execute("SET LOCAL cursor_tuple_fraction = 1")
            with conn.cursor(name="llm_query") as cursor:
                cursor.execute(safe_sql)
                rows = cursor.fetchmany(config.max_rows + 1)
                columns = [c.name for c in cursor.description]
    except psycopg.errors.QueryCanceled as error:
        raise SqlFailed(f"The query took longer than {config.statement_timeout_ms / 1000:g} seconds.") from error
    except psycopg.OperationalError as error:
        if error.sqlstate is None:  # no connection: not the query's fault, so not something to repair
            raise
        raise SqlFailed(_describe(error)) from error
    except psycopg.Error as error:
        raise SqlFailed(_describe(error)) from error
    return QueryResult(safe_sql, columns, rows[:config.max_rows], len(rows) > config.max_rows,
                       time.perf_counter() - started)


def _describe(error: psycopg.Error) -> str:
    parts = [error.diag.message_primary or str(error)]
    if error.diag.message_hint:
        parts.append(f"Hint: {error.diag.message_hint}")
    return " ".join(parts)
