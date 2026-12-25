"""Create the `app` schema, which stores conversations, and its own database role. Safe to run again.

Usage (from backend/):  python -m app.db.app_schema
"""

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from app.config import get_secrets

SCHEMA = "app"

# Timestamps here only record when something happened. They are never used for business dates.
TABLES = """
CREATE SCHEMA IF NOT EXISTS app;
CREATE TABLE IF NOT EXISTS app.conversations (
    conversation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS app.turns (
    turn_id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES app.conversations ON DELETE CASCADE,
    question        text NOT NULL,
    clarify         boolean NOT NULL,
    status          text NOT NULL CHECK (status IN ('waiting', 'done', 'abandoned')),
    state           jsonb,
    answer          jsonb,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS turns_by_conversation ON app.turns (conversation_id, turn_id);
CREATE TABLE IF NOT EXISTS app.clarifications (
    clarification_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    turn_id          bigint NOT NULL REFERENCES app.turns ON DELETE CASCADE,
    position         integer NOT NULL,
    content          jsonb NOT NULL,
    status           text NOT NULL CHECK (status IN ('open', 'answered', 'abandoned')) DEFAULT 'open',
    reply            text,
    UNIQUE (turn_id, position)
);
CREATE TABLE IF NOT EXISTS app.decisions (
    decision_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    turn_id     bigint NOT NULL REFERENCES app.turns ON DELETE CASCADE,
    at          timestamptz NOT NULL DEFAULT now(),
    action      text NOT NULL,
    reason      text NOT NULL,
    details     jsonb NOT NULL
);
"""


def create(conn: psycopg.Connection, app_url: str) -> None:
    info = conninfo_to_dict(app_url)
    role = sql.Identifier(info["user"])
    conn.execute(TABLES)
    if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [info["user"]]).fetchone():
        conn.execute(sql.SQL("CREATE ROLE {}").format(role))
    conn.execute(sql.SQL("ALTER ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD {}").format(
        role, info["password"]))
    conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(conn.info.dbname), role))
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA app TO {}").format(role))
    conn.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA app TO {}").format(role))


def main() -> None:
    secrets = get_secrets()
    with psycopg.connect(secrets.database_admin_url, connect_timeout=30) as conn:
        create(conn, secrets.database_app_url)
    print("The app schema and its role are ready.")


if __name__ == "__main__":
    main()
