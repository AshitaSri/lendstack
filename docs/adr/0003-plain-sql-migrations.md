# ADR 0003 — Plain SQL migration files with a small Python runner

- **Date:** 2026-11-30
- **Status:** Accepted

## Context

The lending database needs its tables created, and changed later as the project grows
(new columns, new tables). Every copy of the database (laptop, CI, a fresh clone, later the cloud)
must end up with exactly the same schema, built the same way. "Run this SQL by hand" doesn't scale
and isn't repeatable.

The usual answer is **migrations**: numbered change scripts, applied in order, each exactly once,
with the database remembering which ones already ran.

## Decision

- Schema changes live in numbered SQL files: `simulator/migrations/0001_*.sql`, `0002_*.sql`, ...
- A ~60-line runner (`simulator/migrate.py`, run with `make db-migrate`):
  - keeps a `public.schema_migrations` table with each applied file and its **SHA-256 checksum**,
  - applies pending files in order, **each in its own transaction** (all or nothing),
  - **refuses to continue if an applied file was edited**. Schema history is append-only:
    to change something, add a new file.
- Tests run every migration against a brand-new throwaway database, both locally and in CI.

## Alternatives considered

| Option | Why not (for now) |
|---|---|
| **Alembic** (Python, SQLAlchemy) | The standard in Python apps, but built around SQLAlchemy models we don't have. Its value (autogenerate from models) doesn't apply, and it adds a layer to learn. |
| **Flyway / Liquibase** | Mature, but JVM tools: another container or install for something a small script does. |
| **dbmate** (Go binary) | Very close to this design. A good choice too; we'd pull another image just to run SQL files. |
| SQL in the Postgres init folder | Runs only once, when the volume is first created, so it can't upgrade an existing database. |

## Consequences

- Plain SQL: what you read is exactly what runs. Easy to review and to explain.
- No "down" (undo) migrations. Locally, `make reset` rebuilds from scratch; later we add a new
  forward migration. That is how most teams run production databases anyway.
- No locking against two runners at the same time. Fine for one developer; add a Postgres
  advisory lock if that ever changes.
- If the project needs model-driven migrations later (e.g. the FastAPI service), revisit Alembic
  in a new ADR.
