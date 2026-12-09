# ADR 0002 — Local stack on a 4 GB Docker budget (Postgres, RustFS, Airflow)

- **Date:** 2026-11-29
- **Status:** Accepted

## Context

Everything must run locally with `make up` before any cloud work. The laptop is a MacBook Air
(arm64, 8 GB RAM) and Docker gets about 4 GB. Phase 0 needs three services: a relational
database, S3-compatible object storage for the lakehouse, and an orchestrator.

## Decisions

1. **One Postgres 17 server, two databases.** `lendstack` holds the lending OLTP tables;
   `airflow` holds Airflow's metadata, with its own login. An init script creates the second one
   the first time the data volume is made. One server instead of two saves memory.
2. **Airflow 3.3.2 in `standalone` mode with LocalExecutor.** Scheduler, API/UI, DAG processor and
   triggerer run in one container, and tasks run as local processes. No Celery, Redis or separate
   worker containers. Metadata lives in Postgres, not SQLite, so it behaves like a real deployment.
   API workers = 1, parallelism = 4, one DAG-parsing process.
3. **RustFS instead of MinIO for S3 storage.** On 2026-11-29, `minio/minio` and `minio/mc`
   returned 404 on Docker Hub: MinIO no longer publishes free community images. RustFS 1.0.7
   (Apache-2.0, arm64, released 2026-11-26) is an S3-compatible server built as a MinIO
   replacement. Spark, Iceberg and Trino only speak the S3 API to it, and the cloud phase uses real
   AWS S3, so swapping later means changing an endpoint and credentials, not code.
4. **A memory cap on every container:** Postgres 512 MB, RustFS 512 MB, Airflow 2 GB (3 GB total).
   A test fails if the caps add up to more than 3.5 GB.
5. **Ports bound to `127.0.0.1` only**, so nothing on the local network can reach the services.
   This is also why Airflow's login is turned off locally (`SIMPLE_AUTH_MANAGER_ALL_ADMINS`).
6. **Secrets generated, never written by hand.** `make env` copies `.env.example` to `.env` and
   replaces each placeholder with a random secret. `.env` is git-ignored and never overwritten,
   because Postgres stores its password when its volume is first created.
7. **Pinned image versions** (no `:latest`), so the stack does not change under us. A test
   enforces this.

**Update 2026-12-02:** MongoDB 8.0 added for borrower events (512 MB cap, WiredTiger cache 0.25 GB, the minimum). Caps now total 3.5 GB, exactly the test's budget, so the next service must come with a smaller cap elsewhere or run on its own. Laptop port 27018, because 27017 is often taken by a locally installed MongoDB.

## Alternatives considered

| Option | Why not |
|---|---|
| Airflow's official compose file | CeleryExecutor + Redis + ~6 containers; needs more than 4 GB on its own. |
| Airflow with SQLite metadata | Lighter, but unlike any real deployment, and we already run Postgres. |
| `pgsty/minio` (community MinIO fork) | Same MinIO code and the most tutorials, but kept alive by a small project; last build Aug 2026. Best fallback if RustFS has an S3 compatibility gap. |
| `bitnamilegacy/minio` | Frozen in Aug 2025 with no security fixes. |
| SeaweedFS / Garage | Mature, but more moving parts to set up for a single-node laptop stack. |

## Consequences

- `make up` starts everything and waits for all three health checks to pass.
- Measured on 2026-11-29 (images already downloaded): all healthy in ~23 s. Idle memory is
  ~1.2 GB in total: Airflow 1.04 GB, Postgres 88 MB, RustFS 40 MB. That leaves room under the
  3 GB of caps for Spark, Trino and others later.
- `standalone` is a development mode. In the cloud, Airflow's parts run separately
  (or as a managed service). This choice is local-only.
- RustFS is newer than MinIO. If Iceberg or Trino hits an S3 compatibility gap, switch the image
  to `pgsty/minio` (and the env var names), and record it in a new ADR.
- Only start what a task needs: `make up s=postgres`, and `make stop` when done.

## Update 2026-12-09: Trino added, caps rebalanced

Trino (768 MB) joined the stack for dbt. Caps were rebalanced from measured usage so the total
stays 3.5 GB: Postgres and RustFS 512 → 384 MB, Airflow 2 GB → 1.5 GB. A load test showed 0
out-of-memory kills. Details in [ADR 0008](0008-dbt-on-trino-for-silver-and-gold.md).
