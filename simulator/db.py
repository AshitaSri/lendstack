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


def insert_rows(
    conn: psycopg.Connection, table: str, rows: list[dict], schema: str = "lending"
) -> None:
    """Insert dicts into <schema>.<table>. All rows must have the same keys (= column names)."""
    if not rows:
        return
    columns = list(rows[0])
    query = sql.SQL("insert into {}.{} ({}) values ({})").format(
        sql.Identifier(schema),
        sql.Identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, columns)),
        sql.SQL(", ").join(sql.Placeholder() * len(columns)),
    )
    with conn.cursor() as cur:
        cur.executemany(query, [[row[c] for c in columns] for row in rows])


ID_COLUMNS = {
    "borrowers": "borrower_id",
    "loans": "loan_id",
    "escrow_accounts": "escrow_account_id",
}


def advance_id_counters(conn: psycopg.Connection) -> None:
    """The simulator chooses its own IDs. Move each ID counter past them, so a row inserted
    later WITHOUT an ID gets a fresh one instead of clashing with an existing ID."""
    for table, column in ID_COLUMNS.items():
        conn.execute(
            f"select setval(pg_get_serial_sequence('lending.{table}', '{column}'),"
            f" (select coalesce(max({column}), 1) from lending.{table}))"
        )
