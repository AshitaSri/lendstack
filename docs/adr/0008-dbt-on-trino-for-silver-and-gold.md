# ADR 0008 — dbt on Trino builds silver and gold (not polars, not Spark)

- **Date:** 2026-12-09
- **Status:** Accepted

## Context

Bronze exists as 11 Iceberg tables (~172k rows), written by Python (PyIceberg) through a SQL
catalog in Postgres (ADR 0005). Phase 2 builds silver (cleaned) and gold (star schema) and
needs an engine that:

1. reads and **writes Iceberg tables through our existing catalog** (no migration);
2. works with **dbt**, the standard tool for SQL transformations, tests and lineage;
3. fits the memory budget: Docker's VM has 3.83 GB, and the caps already added up to 3.5 GB.

The plan framed this as "polars vs Spark". Checking each candidate against the three needs
changed the question.

## What we checked (2026-12-09)

| Engine | Writes Iceberg via our catalog? | dbt | Memory | Verdict |
|---|---|---|---|---|
| **Trino 484** | **Yes:** its Iceberg connector supports a JDBC catalog, i.e. ours. Tested: read all 11 bronze tables, created and read back new tables, and PyIceberg reads the tables Trino writes. | `dbt-trino`, incremental `merge` / `delete+insert` on Iceberg | Ran in a **768 MB** cap: a month × product delinquency join over 108k rows in ~10 s | **Chosen** |
| DuckDB | Only through a REST catalog service; our SQL catalog is not supported | `dbt-duckdb` | tiny (in-process) | would need an extra catalog service and a catalog migration |
| Spark (local) | Yes | `dbt-spark` needs a Thrift server | 1–2 GB+ for the JVM | heaviest option for 172k rows |
| polars + PyIceberg | Yes (Python, like bronze) | no dbt | small | fine for Python jobs, but loses dbt's SQL models, tests, docs and lineage |

## Decision

- **Trino** joins the stack (`trinodb/trino:484`, 768 MB cap, `127.0.0.1:8081`). Its catalog
  `lakehouse` points at the same Postgres catalog and RustFS bucket as PyIceberg
  (`infra/trino/catalog/lakehouse.properties`).
- **dbt (dbt-trino)** builds silver and gold as SQL models, with dbt tests as the data-quality
  checks.
- **Python stays for ingestion** (bronze), as today. polars is used where a Python job needs
  dataframes; **Spark is not used in Phase 2.** It returns only if data outgrows one machine,
  or for CDC upserts in Phase 3 if Trino's `MERGE` is not enough.

### Memory: caps rebalanced from measured usage (total stays 3.5 GB)

| Service | Before | After | Measured |
|---|---|---|---|
| Postgres | 512 MB | 384 MB | 44 MB at rest, 187 MB peak |
| RustFS | 512 MB | 384 MB | 32 MB at rest, 111 MB peak |
| Airflow | 2 GB | 1.5 GB | 1.06 GB at rest, at the cap under load |
| MongoDB | 512 MB | 512 MB | 138 MB at rest, 346 MB peak |
| Trino | — | 768 MB | ~750 MB (Java reserves most of its cap as heap) |

Load test: two Airflow tasks (bronze loads) plus a Trino aggregation at the same time.
Total peak 2.9 GB; **0 out-of-memory kills** in every container (`memory.events: oom_kill 0`).
Airflow and Trino ran at their caps, with the kernel reclaiming cache.

## Consequences

- One SQL engine for silver, gold and, later, Superset dashboards and Trino access roles
  (Phase 3). Those were planned on Trino anyway.
- Two writers share one catalog (PyIceberg for bronze, Trino for silver/gold). Iceberg's atomic
  commits make that safe. Each layer has one writer, so they never commit to the same table.
- Memory is tight. If out-of-memory kills appear (`oom_kill > 0`), first set the DAG's
  `max_active_tasks` to 1, then revisit the caps.
- dbt's metadata columns and model SQL become the documented lineage from bronze to gold.
