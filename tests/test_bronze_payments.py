"""bronze.payments: loaded one day at a time, safe to re-run, nothing lost, nothing doubled.

The `daily` fixture acts out real life, like Airflow will: run the bank for a day, then load
that day into bronze, then the next day... (with the deliberate mess switched on).
"""

from collections import Counter
from datetime import date

import pytest
from pyiceberg.expressions import EqualTo

from ingestion.bronze_postgres import SPECS, load_table
from simulator.business_day import run_days
from simulator.loan_book import build_loan_book, load_loan_book

START = date(2026, 1, 1)
SEED = 42
DAYS = 15
TABLE = "bronze.payments"


def load_day(pg, catalog, day):
    return load_table(pg, catalog, SPECS["payments"], day)


@pytest.fixture
def daily(db, iceberg_catalog):
    load_loan_book(db, build_loan_book(seed=SEED, start_date=START, n_loans=300))
    days = []
    for _ in range(DAYS):
        (summary,) = run_days(db, 1, SEED, START, messy=True)  # the bank's day happens...
        load_day(db, iceberg_catalog, summary.day)  # ...then that night's load into bronze
        days.append(summary.day)
    return db, iceberg_catalog.load_table(TABLE), days


def bronze_rows(table, day=None) -> list[dict]:
    scan = table.scan(row_filter=EqualTo("_load_date", day.isoformat())) if day else table.scan()
    return scan.to_arrow().to_pylist()


# ---------- the most important rule ----------


def test_daily_loads_never_lose_or_repeat_a_payment(daily):
    pg, table, _ = daily
    in_postgres = Counter(pid for (pid,) in pg.execute("select payment_id from lending.payments"))
    in_bronze = Counter(row["payment_id"] for row in bronze_rows(table))
    lost = set(in_postgres) - set(in_bronze)
    repeated = {pid for pid, n in in_bronze.items() if n > 1}
    assert lost == set(), f"{len(lost)} payments never reached bronze"
    assert repeated == set(), f"{len(repeated)} payments were loaded more than once"


def test_late_arriving_payments_reach_bronze(daily):
    pg, table, _ = daily
    late = {
        pid
        for (pid,) in pg.execute(
            "select payment_id from lending.payments"
            " where (created_at at time zone 'UTC')::date > payment_date"
        )
    }
    assert late, "the simulation should have produced some late-arriving payments"
    assert late <= {row["payment_id"] for row in bronze_rows(table)}


# ---------- safe to re-run ----------


def test_reloading_a_day_gives_identical_rows(daily):
    pg, table, days = daily
    day = days[3]
    before = sorted(bronze_rows(table, day), key=lambda r: r["payment_id"])
    total_before = len(bronze_rows(table))

    load_day(pg, _catalog_of(table), day)
    load_day(pg, _catalog_of(table), day)

    table.refresh()
    assert sorted(bronze_rows(table, day), key=lambda r: r["payment_id"]) == before
    assert len(bronze_rows(table)) == total_before


def test_reloading_one_day_leaves_other_days_alone(daily):
    pg, table, days = daily
    others_before = {d: len(bronze_rows(table, d)) for d in days if d != days[5]}
    load_day(pg, _catalog_of(table), days[5])
    table.refresh()
    assert {d: len(bronze_rows(table, d)) for d in others_before} == others_before


def _catalog_of(table):
    return table.catalog


# ---------- bronze keeps the mess; one section per day ----------


def test_bronze_keeps_duplicate_payments_for_silver_to_clean(daily):
    pg, table, _ = daily
    (dupes_in_postgres,) = pg.execute(
        "select count(*) - count(distinct external_ref) from lending.payments"
    ).fetchone()
    refs = [row["external_ref"] for row in bronze_rows(table)]
    assert dupes_in_postgres > 0
    assert len(refs) - len(set(refs)) == dupes_in_postgres


def test_table_has_one_section_per_load_day(daily):
    _, table, days = daily
    assert [field.name for field in table.spec().fields] == ["_load_date"]
    assert {row["_load_date"] for row in bronze_rows(table)} <= set(days)
