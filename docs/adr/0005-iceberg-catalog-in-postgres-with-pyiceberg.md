# ADR 0005 — Iceberg tables via PyIceberg, catalog stored in Postgres

- **Date:** 2026-12-03
- **Status:** Accepted

## Context

The lakehouse needs (1) a **table format**, so a folder of files behaves like a real table:
safe changes, time travel, and replacing one day's data; and (2) a **catalog**, so every tool
agrees which files make up each table right now. Docker is already at its 3.5 GB memory budget
(ADR 0002), so a new always-on container is expensive.

## Decision

- **Apache Iceberg** as the table format. Data in Parquet files, metadata in JSON/Avro files,
  all in the RustFS bucket `lakehouse` (later AWS S3).
- **PyIceberg** to write and read tables from Python. Bronze loads are small (a few thousand
  rows a day), so a Python library is enough. Spark joins for big jobs later.
- **SqlCatalog in Postgres**: the catalog is two small tables in its own database,
  `iceberg_catalog`, on the Postgres server we already run. No new container. It is kept
  separate from the company's `lendstack` database: platform metadata is not company data.

## Alternatives considered

| Option | Why not (for now) |
|---|---|
| REST catalog container (Lakekeeper, Polaris, iceberg-rest) | The modern standard, but one more always-on service; no memory left. Revisit when Trino/Spark need it, or for the cloud. |
| Hive Metastore | Heavy (JVM + its own database), and older. |
| Delta Lake or Hudi | Fine formats, but Iceberg has the widest engine support (Spark, Trino, Snowflake, DuckDB) and is what the plan names. |
| Plain Parquet folders | No safe changes, no time travel, no reliable "replace just this day". |

## Consequences

- Verified with a demo (`make hello-iceberg`): write twice → 2 snapshots; time travel to
  snapshot 1 shows 3 of 6 rows. 4 tests run it end to end on a throwaway catalog and bucket.
- Spark and Trino can use the same catalog through Iceberg's JDBC catalog later, so no tables
  need to move.
- Postgres now holds the catalog as well as Airflow's and LendStack's databases. If Postgres is
  down, the lakehouse can't be read either. That's acceptable locally.
