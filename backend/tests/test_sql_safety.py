"""LLM-written SQL is untrusted: only a single plain SELECT over the business tables may run."""

import psycopg
import pytest

from app.context import load_schema
from app.sql import execute
from app.sql.execute import SqlFailed, run_query
from app.sql.validate import SqlRejected, grain, match_parts_of_names, validate
from app.engine.compare import compare
from benchmark.dataset import load

REJECTED = {
    "write": ["INSERT INTO categories VALUES (999, 'x', NULL)", "UPDATE products SET list_price = 1",
              "DELETE FROM reviews", "DROP TABLE reviews", "TRUNCATE reviews", "CREATE TABLE x (a int)",
              "ALTER TABLE reviews ADD COLUMN x int", "GRANT ALL ON reviews TO public",
              "MERGE INTO reviews r USING orders o ON true WHEN MATCHED THEN DELETE",
              "SELECT * INTO copy_of_orders FROM orders", "SELECT * FROM orders FOR UPDATE"],
    "write in a CTE": ["WITH d AS (DELETE FROM reviews RETURNING *) SELECT * FROM d",
                       "WITH u AS (UPDATE products SET list_price = 1 RETURNING 1) SELECT 1",
                       "SELECT * FROM (WITH i AS (INSERT INTO categories VALUES (1,'x',NULL) RETURNING 1) TABLE i) x"],
    "stacked": ["SELECT 1; DROP TABLE reviews", "SELECT 1; SELECT 2", "SELECT 1; COMMIT; DELETE FROM reviews"],
    "other statement": ["EXPLAIN ANALYZE SELECT 1", "COPY reviews TO PROGRAM 'cat'", "COPY reviews TO '/tmp/x'",
                        "SET statement_timeout = 0", "SHOW search_path", "DO $$ BEGIN PERFORM 1; END $$",
                        "CALL something()", "VACUUM", "BEGIN", "LISTEN x", "", "-- nothing", "not sql at all"],
    "function": ["SELECT pg_sleep(10)", "SELECT pg_catalog.pg_sleep(10)", 'SELECT "pg_sleep"(10)', "SELECT PG_SLEEP(1)",
                 "SELECT pg_read_file('/etc/passwd')", "SELECT * FROM pg_ls_dir('.')", "SELECT lo_import('/etc/passwd')",
                 "SELECT set_config('statement_timeout', '0', false)", "SELECT current_setting('data_directory')",
                 "SELECT pg_terminate_backend(1)", "SELECT dblink('x', 'y')", "SELECT version()", "SELECT random()",
                 "SELECT count(*) FROM orders WHERE pg_sleep(5) IS NULL", "SELECT current_user", "SELECT session_user",
                 "SELECT query_to_xml('select 1', true, true, '')", "SELECT nextval('x')",
                 "SELECT * FROM orders ORDER BY pg_sleep(1)", "SELECT repeat('x', 1000000000)"],
    "clock": ["SELECT now()", "SELECT CURRENT_DATE", "SELECT CURRENT_TIMESTAMP", "SELECT LOCALTIMESTAMP",
              "SELECT clock_timestamp()", "SELECT age(order_date) FROM orders", "SELECT 'now'::timestamp",
              "SELECT DATE 'today'", "SELECT count(*) FROM orders WHERE order_date > ' Yesterday '"],
    "table": ["SELECT * FROM pg_catalog.pg_authid", "SELECT * FROM pg_class", "SELECT * FROM pg_stat_activity",
              "SELECT * FROM information_schema.tables", "SELECT * FROM public.orders", "SELECT * FROM app.conversations",
              "SELECT * FROM users", "SELECT 1 WHERE EXISTS (SELECT 1 FROM pg_roles)",
              "WITH orders AS (SELECT 1) SELECT * FROM pg_catalog.orders",
              "SELECT 1 UNION SELECT usesysid::int FROM pg_user", "SELECT * FROM other_db.shop.orders"],
    "column": ["SELECT ctid FROM orders", "SELECT o.xmin FROM orders o", "SELECT ctid AS ctid FROM orders",
               "SELECT total_spend FROM orders", "SELECT o.city FROM orders o", "SELECT password FROM customers"],
    "type": ["SELECT 'orders'::regclass", "SELECT 'pg_sleep'::regproc", "SELECT '<a/>'::xml"],
    "parameter": ["SELECT $1", "SELECT * FROM orders WHERE order_id = :id"],
    "sampling": ["SELECT * FROM orders TABLESAMPLE SYSTEM (1)"],
}


@pytest.mark.parametrize("sql", [pytest.param(q, id=f"{kind}: {q[:50]}") for kind, qs in REJECTED.items() for q in qs])
def test_unsafe_sql_is_rejected_before_it_reaches_the_database(sql, monkeypatch):
    def no_connection(*args, **kwargs):
        raise AssertionError("the query must not reach PostgreSQL")

    load_schema()
    monkeypatch.setattr(execute.psycopg, "connect", no_connection)
    with pytest.raises(SqlFailed):
        run_query(sql)


@pytest.mark.parametrize("sql", [
    "SELECT count(*) FROM orders;",
    "SELECT count(*) FROM shop.orders",
    "SELECT /* note */ count(*) FROM orders -- done",
    "SELECT o.*, ID FROM (SELECT order_id AS id FROM orders) o",
    "WITH big AS (SELECT customer_id, count(*) AS n FROM orders GROUP BY 1) SELECT max(n) FROM big",
    "WITH orders AS (SELECT 5 AS anything) SELECT anything FROM orders",
    "WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM t WHERE n < 5) SELECT sum(n) FROM t",
    "SELECT g.m::date, count(o.order_id) FROM generate_series(DATE '2026-01-01', DATE '2026-06-01', INTERVAL '1 month')"
    " AS g(m) LEFT JOIN orders o ON date_trunc('month', o.order_date) = g.m GROUP BY 1",
    "SELECT c.customer_id, l.last_order FROM customers c CROSS JOIN LATERAL"
    " (SELECT max(order_date) AS last_order FROM orders o WHERE o.customer_id = c.customer_id) l",
    "SELECT status, count(*) FILTER (WHERE coupon_code IS NOT NULL) * 100.0 / count(*) AS share FROM orders"
    " GROUP BY status HAVING count(*) > 1 ORDER BY share DESC NULLS LAST LIMIT 3",
    "SELECT order_id, rank() OVER (PARTITION BY customer_id ORDER BY order_date) FROM orders",
    "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY quantity) FROM order_items",
    "SELECT to_char(order_date, 'YYYY-MM'), extract(isodow FROM order_date), order_date - INTERVAL '90 days' FROM orders",
    "SELECT first_name || ' ' || last_name AS name FROM customers WHERE last_name ILIKE '%pat%' OR email ~ '^a'",
    "SELECT count(*) FROM reviews WHERE review_text ILIKE '%delivered today%'",
    "SELECT city FROM vendors UNION SELECT city FROM warehouses ORDER BY 1",
    "SELECT 7 / 2, 7 % 2, round(5 / 2.0, 1), DISTINCT_CITIES.n FROM (SELECT count(DISTINCT city) n FROM vendors) distinct_cities",
])
def test_ordinary_queries_run_and_keep_their_meaning(sql, readonly):
    assert compare(readonly.execute(sql).fetchall(), run_query(sql).rows).strict


def test_dev_gold_queries_run_and_keep_their_meaning(readonly):
    for question in load("dev"):
        for meaning in question.meanings:
            rows = readonly.execute(meaning.sql).fetchall()
            assert compare(rows, run_query(meaning.sql).rows, meaning.ordered).strict, question.id


def test_comments_never_reach_the_database():
    assert validate("SELECT 1 /* ; DROP TABLE x */ -- y", load_schema()) == "SELECT 1"


def test_rejections_explain_how_to_fix_the_query():
    with pytest.raises(SqlRejected, match="DATE '2026-06-30'"):
        validate("SELECT now()", load_schema())
    with pytest.raises(SqlRejected, match="no table users.*customers"):
        validate("SELECT * FROM users", load_schema())


def test_database_errors_are_passed_on():
    with pytest.raises(SqlFailed, match="group by|GROUP BY"):
        run_query("SELECT status, count(*) FROM orders")


def test_slow_queries_are_stopped(monkeypatch):
    settings = execute.get_config().database.model_copy(update={"statement_timeout_ms": 150})
    monkeypatch.setattr(execute, "get_config", lambda: type("C", (), {"database": settings}))
    with pytest.raises(SqlFailed, match="longer than 0.15 seconds"):
        run_query("SELECT count(*) FROM generate_series(1, 1000000000) g(n)")


def test_huge_results_are_cut_and_marked(monkeypatch):
    settings = execute.get_config().database.model_copy(update={"max_rows": 10})
    monkeypatch.setattr(execute, "get_config", lambda: type("C", (), {"database": settings}))
    result = run_query("SELECT order_id FROM orders")
    assert len(result.rows) == 10 and result.truncated
    assert not run_query("SELECT order_id FROM orders LIMIT 10").truncated


def test_a_lost_database_connection_is_not_blamed_on_the_query(monkeypatch):
    def refuse(*args, **kwargs):
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(execute.psycopg, "connect", refuse)
    with pytest.raises(psycopg.OperationalError):
        run_query("SELECT 1")


def test_counting_the_groups_from_inside_is_rejected():
    groups = "SELECT {} FROM orders o JOIN order_items i ON i.order_id = o.order_id GROUP BY o.order_id HAVING sum(i.quantity) >= 10"
    with pytest.raises(SqlFailed, match="always 1"):
        run_query(groups.format("count(DISTINCT o.order_id) AS n"))
    assert run_query(groups.format("o.order_id, count(DISTINCT i.product_id) AS products")).rows
    assert len(run_query(f"SELECT count(*) FROM ({groups.format('o.order_id')}) big").rows) == 1


@pytest.mark.parametrize("sql, expected", [
    ("SELECT avg(n) FROM (SELECT product_id, sum(quantity_on_hand) AS n FROM inventory GROUP BY product_id) p", "grouped"),
    ("SELECT count(DISTINCT i.product_id) FROM inventory i", "distinct"),
    ("SELECT avg(quantity_on_hand) FROM inventory", "average"),
    ("SELECT count(*) FROM inventory", "count"),
    ("SELECT sum(quantity_on_hand) FROM inventory", ""),
])
def test_how_a_query_treats_rows_of_the_same_product(sql, expected):
    assert grain(sql, "product_id") == expected


@pytest.mark.parametrize("condition, expected", [
    ("v.name = 'Patel'", "v.name ILIKE '%Patel%'"),
    ("lower(v.name) = 'patel'", "v.name ILIKE '%patel%'"),
    ("v.name ILIKE 'Patel'", "v.name ILIKE '%Patel%'"),
    ("v.name ILIKE '%Patel%'", None),   # already a partial match
    ("v.name = 'Patel Traders'", None),  # a whole name
    ("v.city = 'Patel'", None),          # another column
])
def test_a_part_of_a_name_is_matched_as_a_part(condition, expected):
    sql = "SELECT COUNT(*) FROM vendors AS v WHERE {}"
    changed = match_parts_of_names(sql.format(condition), {("vendors.name", "patel")}, load_schema())
    assert changed == sql.format(expected or condition)
