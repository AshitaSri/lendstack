"""Apply the lending database's SQL migrations, in order, exactly once each.

Run it with `make db-migrate`.

How it works:
- Migrations are numbered SQL files in simulator/migrations/ (0001_..., 0002_...).
- A bookkeeping table, public.schema_migrations, records which files ran and a checksum
  (fingerprint) of each file's content.
- Each file runs inside its own transaction: it either fully applies or not at all.
- A file that already ran must never change. If its checksum differs, we stop:
  to change the schema, add a NEW numbered file instead.
"""

import hashlib
import sys
from pathlib import Path

import psycopg

from simulator.db import connect

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


class MigrationError(Exception):
    """Raised when migration history and the files on disk disagree."""


def migration_files(directory: Path = MIGRATIONS_DIR) -> list[Path]:
    return sorted(directory.glob("[0-9][0-9][0-9][0-9]_*.sql"))


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def migrate(conn: psycopg.Connection, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply pending migrations. `conn` must be in autocommit mode. Returns the files applied."""
    conn.execute(
        """
        create table if not exists public.schema_migrations (
            filename    text primary key,
            checksum    text not null,
            applied_at  timestamptz not null default now()
        )
        """
    )
    already_applied = dict(conn.execute("select filename, checksum from public.schema_migrations"))

    newly_applied = []
    for path in migration_files(directory):
        if path.name in already_applied:
            if already_applied[path.name] != checksum(path):
                raise MigrationError(
                    f"{path.name} changed after it was applied. "
                    "Never edit an applied migration: add a new numbered file instead."
                )
            continue
        with conn.transaction():
            conn.execute(path.read_text())
            conn.execute(
                "insert into public.schema_migrations (filename, checksum) values (%s, %s)",
                (path.name, checksum(path)),
            )
        newly_applied.append(path.name)
    return newly_applied


def main() -> int:
    with connect(autocommit=True) as conn:
        applied = migrate(conn)
    if applied:
        print("Applied:", *applied, sep="\n  ")
    else:
        print("Database is up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
