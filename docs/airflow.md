# Airflow — the nightly pipeline

`airflow/dags/lendstack_daily.py`: one run = one business day of the fake bank, simulated and
then loaded into bronze. Open http://localhost:8080 → Dags → `lendstack_daily`.

```
simulate_bank_day ──┬──► bronze_postgres      (7 lending tables)
                    ├──► bronze_mongo         (borrower events)
                    └──► bronze_processor     (CSV: load or quarantine)

latest_only ──┬──► ingest_fred ──┐
              ├──► ingest_cfpb ──┴──► bronze_landing   (APIs → landing → bronze)
              ├──► dbt_build        (after ALL bronze loads: silver + gold + 118 tests on Trino)
              └──► clean_lakehouse  (after dbt_build: versions > 7 days + unused files)
```

## Design

| Choice | Why |
|---|---|
| **The run's date (`{{ ds }}`) is the bank's business day**; Monday–Friday; `max_active_runs=1` | each day builds on the previous one |
| **`start_date` 2026-01-01 → `end_date` 2026-05-06, `catchup=True`** | the bank lives on its own calendar (the first 90 business days of 2026). Catchup = Airflow's built-in backfill: one run per day, in order, then it stops. It never schedules real-calendar dates the bank isn't at. |
| **Tasks run in LendStack's own Python environment** (`@task.external_python`, `/opt/lendstack/.venv`, built from `uv.lock` in `infra/airflow/Dockerfile`) | our libraries (PyIceberg, PyArrow, Faker...) never clash with Airflow's. That environment also needs Airflow's runner helper `pendulum`, kept in the `airflow-task` dependency group. |
| **`latest_only` before the API tasks** | FRED and CFPB return *today's* data, so a backfill must not call them once per replayed day; they and `bronze_landing` are skipped on old runs |
| **`clean_lakehouse` last, newest run only** | "7 days" is real clock time, not the bank's day, so a 90-day backfill must not run it 90 times; and it must not delete files while a load is still writing (ADR 0006) |
| **Every task is safe to re-run** | `simulate_bank_day` does nothing if the day was already simulated; bronze loads replace their day's partition; for changed tables, an already-loaded old day is kept as it is |
| **`retries=0` on `simulate_bank_day`**, `retries=1` (1 min) elsewhere | "wrong day" never heals itself; network/IO hiccups can |
| `max_active_tasks=2` | memory: Airflow's container is capped at 2 GB |

## Results

- **90 business days** (2026-01-01 → 2026-05-06) simulated and loaded: 60 by catchup, then a
  backfill of 2026-01-01 → 2026-03-06 (30 never run by Airflow + 16 already done):
  **90 + 30 runs, all successful**, about 13 s per run.
- **Re-runs are identical:** every bronze table was fingerprinted per load day (row count + MD5 of
  the sorted rows) before and after the backfill: **715 of 715 fingerprints identical.**

Bronze after 90 days:

| table | days | rows |
|---|---|---|
| loan_delinquency_daily | 90 | 108,612 |
| borrower_events | 90 | 7,355 |
| loans | 90 | 5,936 |
| payments | 90 | 5,191 |
| processor_payments | 76 (14 quarantined) | 4,643 |
| escrow_accounts | 90 | 4,468 |
| borrowers | 90 | 1,525 |
| escrow_disbursements | 5 (first business day of a month) | 622 |
| loan_products | 90 | 450 |
| cfpb_complaints / fred_observations | per download | 30,406 / 2,679 |

## Lessons from the first attempt

1. Switching the DAG on first scheduled **today's real date** (Dec 3), which the bank can't
   simulate, and it blocked every other run. Fixed with `start_date`/`end_date` + catchup.
2. Every run failed at once: the separate environment lacked `pendulum`. Then: `ds` is a
   reserved name for task arguments. Both were found in seconds with
   `airflow tasks test lendstack_daily <task> <date>`, so **test one task before running many.**
3. Deleting failed runs doesn't move the scheduler's "next run" pointer back, so catchup
   resumed after January. `airflow backfill create` re-ran January explicitly.

## Commands

```bash
make up                                     # Postgres, MongoDB, RustFS, Airflow
make dag-test task=bronze_postgres day=2026-01-05   # run ONE task by hand
make backfill from=2026-01-01 to=2026-03-06         # re-run a range of days (already-done runs too)
make lakehouse-cleanup dry=1                        # what the clean-up would delete
```
