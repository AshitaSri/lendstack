"""Connect to LendStack's Postgres using settings from the environment (.env locally)."""

import os

import psycopg
from psycopg import sql


def connect(dbname: str | None = None, **kwargs) -> psycopg.Connection:
    """Open a connection. Extra keyword arguments go straight to psycopg.connect()."""
    password = os.environ.get("POSTGRES_PASSWORD")
    if not password:
        raise RuntimeError(
            "POSTGRES_PASSWORD is not set. Run `make env`, then use the make targets."
        )
    return psycopg.connect(
        host=os.environ.get("POSTGRES_HOST", "localhost"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ.get("POSTGRES_USER", "lendstack"),
        password=password,
        dbname=dbname or os.environ.get("POSTGRES_DB", "lendstack"),
        **kwargs,
    )


def insert_rows(conn: psycopg.Connection, table: str, rows: list[dict]) -> None:
    """Insert dicts into lending.<table>. All rows must have the same keys (= column names)."""
    if not rows:
        return
    columns = list(rows[0])
    query = sql.SQL("insert into lending.{} ({}) values ({})").format(
        sql.Identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, columns)),
        sql.SQL(", ").join(sql.Placeholder() * len(columns)),
    )
    with conn.cursor() as cur:
        cur.executemany(query, [[row[c] for c in columns] for row in rows])
