"""The role that runs LLM-written SQL can read the business schema and nothing else."""

import psycopg
import pytest
from psycopg import errors

from app.config import get_config


def test_can_read_business_tables(readonly):
    assert readonly.execute("SELECT count(*) FROM orders").fetchone()[0] == get_config().data.orders


def test_has_select_only(readonly):
    rows = readonly.execute("""
        SELECT table_name, privilege_type FROM information_schema.role_table_grants
        WHERE grantee = current_user""").fetchall()
    assert len(rows) == 16
    assert {privilege for _, privilege in rows} == {"SELECT"}


@pytest.mark.parametrize("statement", [
    "INSERT INTO categories VALUES (999, 'x', NULL)",
    "UPDATE products SET list_price = 1",
    "DELETE FROM reviews",
    "TRUNCATE reviews",
    "DROP TABLE reviews",
    "CREATE TABLE shop.x (a int)",
    "CREATE TABLE public.x (a int)",
    "CREATE TEMP TABLE x (a int)",
    "WITH d AS (DELETE FROM reviews RETURNING 1) SELECT * FROM d",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT * FROM pg_authid",
    "COPY reviews TO PROGRAM 'cat'",
])
@pytest.mark.parametrize("read_only_setting", ["on", "off"])
def test_forbidden_statements_fail(readonly, statement, read_only_setting):
    """Even if a session switches off its read-only default, the missing privileges still block it."""
    readonly.execute(f"SET default_transaction_read_only = {read_only_setting}")
    with pytest.raises((errors.InsufficientPrivilege, errors.ReadOnlySqlTransaction)):
        readonly.execute(statement)


def test_role_has_no_special_attributes(readonly):
    row = readonly.execute("""
        SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
        FROM pg_roles WHERE rolname = current_user""").fetchone()
    assert row == (False,) * 5


def test_statement_timeout_is_set(readonly):
    assert readonly.execute("SHOW statement_timeout").fetchone()[0] == "5s"
    readonly.execute("SET statement_timeout = 200")
    with pytest.raises(psycopg.errors.QueryCanceled):
        readonly.execute("SELECT pg_sleep(2)")
