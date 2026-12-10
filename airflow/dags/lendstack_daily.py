"""LendStack nightly DAG: one run = one business day of the fake bank, simulated then loaded.

- Runs Monday to Friday. The run's date ({{ ds }}) IS the bank's business day.
- The bank lives on its own calendar: the first 90 business days of 2026. The DAG covers exactly
  that (start_date..end_date) with catchup=True, so switching it on replays every day in order,
  one at a time, then stops. It never schedules real-calendar dates the bank isn't at.
- One run at a time (max_active_runs=1), because each day builds on the previous one.
- Every task runs in LendStack's OWN Python environment (/opt/lendstack/.venv, built from
  uv.lock), not Airflow's, so our libraries can never clash with Airflow's.
- Every task is safe to re-run: clearing an old run changes nothing that's already right.
- The real-world APIs (FRED, CFPB) only run on the newest run (latest_only): a 90-day
  backfill must not call them 90 times for the same "today".
- Then, on the newest run only: dbt builds and tests silver and gold on Trino (a failed data
  test fails the task, so nothing downstream trusts bad numbers).
- Last, on the newest run only: clean the lakehouse (drop table versions older than 7 days and
  the files nothing uses any more). Housekeeping follows the real clock, not the bank's day.
"""

from datetime import datetime, timedelta

from airflow.providers.standard.operators.latest_only import LatestOnlyOperator
from airflow.sdk import dag, task

LENDSTACK_PYTHON = "/opt/lendstack/.venv/bin/python"


@dag(
    schedule="0 6 * * 1-5",  # 06:00 UTC, Monday to Friday
    start_date=datetime(2026, 1, 1),
    end_date=datetime(2026, 5, 6, 23, 59),  # the 90th business day of the simulation
    catchup=True,  # = Airflow's built-in backfill: one run per business day, in order
    max_active_runs=1,
    max_active_tasks=2,  # keep memory low on an 8 GB laptop
    default_args={"retries": 1, "retry_delay": timedelta(minutes=1)},
    tags=["lendstack"],
)
def lendstack_daily():
    # Each task imports inside itself: it runs in a separate Python process (our environment).

    @task.external_python(python=LENDSTACK_PYTHON, retries=0)
    def simulate_bank_day(business_day: str) -> str:
        """Run the bank's business day (Postgres), its processor file and its MongoDB events.

        No retries: if the run's day isn't the bank's next day, retrying won't change that.
        """
        import sys

        sys.path.insert(0, "/opt/lendstack")
        from datetime import date

        from simulator import settings
        from simulator.business_day import last_simulated_day, run_day
        from simulator.db import connect
        from simulator.events import write_events
        from simulator.mongo import DB_NAME, connect_mongo
        from simulator.processor_file import write_processor_file

        day = date.fromisoformat(business_day)
        with connect(autocommit=True) as pg, connect_mongo() as mongo:
            last = last_simulated_day(pg)
            if last is not None and last >= day:
                return f"{day} was already simulated: nothing to do"  # safe to re-run
            summary = run_day(pg, day, settings.SEED, messy=True)
            write_processor_file(pg, day, settings.PROCESSOR_DIR, settings.SEED)
            write_events(pg, mongo[DB_NAME], day, settings.SEED)
        return f"{day}: {summary.payments} payments, {summary.new_loans} new loans"

    @task.external_python(python=LENDSTACK_PYTHON)
    def bronze_postgres(business_day: str) -> dict:
        import sys

        sys.path.insert(0, "/opt/lendstack")
        from datetime import date

        from ingestion.bronze_postgres import load_day
        from ingestion.catalog import get_catalog
        from simulator.db import connect

        with connect() as pg:
            return load_day(pg, get_catalog(), date.fromisoformat(business_day))

    @task.external_python(python=LENDSTACK_PYTHON)
    def bronze_mongo(business_day: str) -> int:
        import sys

        sys.path.insert(0, "/opt/lendstack")
        from datetime import date

        from ingestion.bronze_mongo import load_day
        from ingestion.catalog import get_catalog
        from simulator.mongo import DB_NAME, connect_mongo

        with connect_mongo() as client:
            return load_day(client[DB_NAME], get_catalog(), date.fromisoformat(business_day))

    @task.external_python(python=LENDSTACK_PYTHON)
    def bronze_processor(business_day: str) -> dict:
        """Load the processor's file, or quarantine it. A quarantine is a handled outcome, not a
        task failure; a file that never arrived IS a failure."""
        import sys

        sys.path.insert(0, "/opt/lendstack")
        from datetime import date

        from ingestion.bronze_processor import ingest_day
        from ingestion.catalog import get_catalog
        from ingestion.landing import S3Landing
        from simulator import settings

        result = ingest_day(
            date.fromisoformat(business_day), settings.PROCESSOR_DIR, S3Landing(), get_catalog()
        )
        if result["status"] == "missing":
            raise RuntimeError(result["problems"][0])
        return result

    @task.external_python(python=LENDSTACK_PYTHON)
    def ingest_fred() -> dict:
        import sys

        sys.path.insert(0, "/opt/lendstack")
        import os
        from datetime import UTC, datetime

        import httpx

        from ingestion.fred import SERIES, load_series
        from ingestion.landing import S3Landing

        with httpx.Client() as http:
            summary = load_series(
                http, S3Landing(), list(SERIES), os.environ["FRED_API_KEY"], datetime.now(UTC)
            )
        return {series: count for series, (count, _) in summary.items()}

    @task.external_python(python=LENDSTACK_PYTHON)
    def ingest_cfpb() -> dict:
        import sys

        sys.path.insert(0, "/opt/lendstack")
        from datetime import UTC, date, datetime

        import httpx

        from ingestion.cfpb import load_complaints
        from ingestion.landing import S3Landing

        with httpx.Client() as http:
            return load_complaints(http, S3Landing(), date.today(), datetime.now(UTC))

    @task.external_python(python=LENDSTACK_PYTHON)
    def bronze_landing() -> dict:
        import sys

        sys.path.insert(0, "/opt/lendstack")
        from ingestion.bronze_landing import SOURCES, load_new_files
        from ingestion.catalog import get_catalog
        from ingestion.landing import S3Landing

        landing, catalog = S3Landing(), get_catalog()
        return {s.table: load_new_files(landing, catalog, s) for s in SOURCES}

    @task.bash
    def dbt_build() -> str:
        # Silver and gold are rebuilt from bronze (gold's big fact table incrementally), then
        # every dbt test runs. Exit code != 0 (a failed test) fails this task.
        return (
            "/opt/lendstack/.venv/bin/dbt build"
            " --project-dir /opt/lendstack/dbt --profiles-dir /opt/lendstack/dbt"
            " --target-path /tmp/dbt/target --log-path /tmp/dbt/logs"
        )

    @task.external_python(python=LENDSTACK_PYTHON)
    def clean_lakehouse() -> dict:
        import sys

        sys.path.insert(0, "/opt/lendstack")
        from ingestion.catalog import WAREHOUSE_BUCKET, get_catalog
        from ingestion.lakehouse_cleanup import clean_namespace, report
        from ingestion.landing import S3Landing

        results = clean_namespace(get_catalog(), S3Landing(bucket=WAREHOUSE_BUCKET).s3)
        print(report(results))
        return {
            r.table: {"files_deleted": r.files_deleted, "bytes_freed": r.bytes_freed}
            for r in results
        }

    simulate = simulate_bank_day("{{ ds }}")
    postgres = bronze_postgres("{{ ds }}")
    mongo = bronze_mongo("{{ ds }}")
    processor = bronze_processor("{{ ds }}")

    latest = LatestOnlyOperator(task_id="latest_only")
    fred = ingest_fred()
    cfpb = ingest_cfpb()
    landing = bronze_landing()
    transform = dbt_build()
    cleanup = clean_lakehouse()

    # Two independent chains: the bank's day, then its three bronze loads;
    # and (newest run only) the two API downloads, then their landing files into bronze.
    simulate >> [postgres, mongo, processor]
    latest >> [fred, cfpb] >> landing
    # Newest run only (latest_only skips these on old runs): once every bronze load is done,
    # dbt builds silver + gold, then the lakehouse is cleaned.
    latest >> [transform, cleanup]
    [postgres, mongo, processor, landing] >> transform >> cleanup


lendstack_daily()
