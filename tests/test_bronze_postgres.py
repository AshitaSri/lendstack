"""bronze.* for all lending tables: the three copy rules (arrival / changed / snapshot).

The `nightly` fixture acts out real life, like Airflow will: run the bank for a day, then load
that day into bronze, then the next day... (with the deliberate mess switched on).
"""

from datetime import date

import pyarrow as pa
import pytest
from pyiceberg.expressions import EqualTo

from ingestion.bronze_postgres import SPECS, TABLES, arrow_type, load_day, load_table
from simulator.business_day import run_days
from simulator.loan_book import build_loan_book, load_loan_book

START = date(2026, 1, 1)
SEED = 42
DAYS = 10


@pytest.fixture(scope="module")
def nightly(shared_db, shared_catalog):
    """Built once for this file: the tests below only read it, or re-run loads that must not
    change it (so sharing is safe and keeps the file fast)."""
    load_loan_book(shared_db, build_loan_book(seed=SEED, start_date=START, n_loans=300))
    days = []
    for _ in range(DAYS):
        (summary,) = run_days(shared_db, 1, SEED, START, messy=True)
        load_day(shared_db, shared_catalog, summary.day)
        days.append(summary.day)
    return shared_db, shared_catalog, days


def rows(catalog, name: str, day: date | None = None) -> list[dict]:
    table = catalog.load_table(f"bronze.{name}")
    scan = table.scan(row_filter=EqualTo("_load_date", day.isoformat())) if day else table.scan()
    return scan.to_arrow().to_pylist()


def latest_versions(catalog, name: str, key: str) -> dict:
    """The newest bronze version of each row (by load date): what Postgres has now."""
    newest = {}
    for row in sorted(rows(catalog, name), key=lambda r: r["_load_date"]):
        newest[row[key]] = row
    return newest


# ---------- every table arrives ----------


def test_every_lending_table_has_a_bronze_copy(nightly):
    _, catalog, _ = nightly
    assert {t.name for t in TABLES} == {name for _, name in catalog.list_tables("bronze")}


@pytest.mark.parametrize(
    "postgres_type, arrow",
    [
        (("bigint", None, None), pa.int64()),
        (("numeric", 12, 2), pa.decimal128(12, 2)),
        (("timestamp with time zone", None, None), pa.timestamp("us", tz="UTC")),
        (("character", None, None), pa.string()),
    ],
)
def test_postgres_types_map_to_arrow_types(postgres_type, arrow):
    assert arrow_type(*postgres_type) == arrow


def test_an_unknown_type_fails_loudly():
    with pytest.raises(ValueError, match="no Arrow type"):
        arrow_type("jsonb", None, None)


# ---------- "changed" tables keep every version ----------


def test_first_load_takes_every_existing_borrower(nightly):
    pg, catalog, days = nightly
    (book_borrowers,) = pg.execute(
        "select count(*) from lending.borrowers where created_at < %s", (START,)
    ).fetchone()
    first_day = {r["borrower_id"] for r in rows(catalog, "borrowers", days[0])}
    assert book_borrowers == 300 and len(first_day) >= book_borrowers


def test_newest_bronze_version_equals_postgres_now(nightly):
    pg, catalog, _ = nightly
    for name, key in [("borrowers", "borrower_id"), ("loans", "loan_id")]:
        newest = latest_versions(catalog, name, key)
        columns = [c for c in newest[next(iter(newest))] if not c.startswith("_")]
        in_postgres = pg.execute(f"select {', '.join(columns)} from lending.{name}").fetchall()
        assert len(newest) == len(in_postgres)
        for values in in_postgres:
            row = dict(zip(columns, values, strict=True))
            assert {c: newest[row[key]][c] for c in columns} == row, f"{name} {row[key]}"


def test_address_changes_keep_both_old_and_new_address(nightly):
    pg, catalog, _ = nightly
    movers = {
        int(key)
        for (key,) in pg.execute(
            "select record_key from sim_truth.injected_events where kind = 'address_change'"
        )
    }
    assert movers, "the simulation should have produced some address changes"
    versions = {}
    for r in rows(catalog, "borrowers"):
        if r["borrower_id"] in movers:
            versions.setdefault(r["borrower_id"], set()).add(r["address_line1"])
    assert all(len(addresses) >= 2 for addresses in versions.values())


def test_loans_get_a_new_version_each_time_they_change(nightly):
    _, catalog, days = nightly
    loan_versions = rows(catalog, "loans")
    assert len(loan_versions) > len({r["loan_id"] for r in loan_versions})  # history kept


def test_later_loads_take_only_rows_that_changed_since_the_previous_load(nightly):
    _, catalog, days = nightly
    for name in ["borrowers", "loans", "escrow_accounts"]:
        for previous, day in zip(days, days[1:], strict=False):
            changed_dates = {r["updated_at"].date() for r in rows(catalog, name, day)}
            assert all(previous < d <= day for d in changed_dates), (
                f"bronze.{name} {day}: copied rows that did not change since {previous}"
            )


def test_a_later_load_is_much_smaller_than_the_first(nightly):
    _, catalog, days = nightly
    first, later = (
        len(rows(catalog, "borrowers", days[0])),
        len(rows(catalog, "borrowers", days[5])),
    )
    assert later < first / 10


# ---------- re-running ----------


def test_rerunning_the_newest_day_gives_identical_data(nightly):
    pg, catalog, days = nightly
    before = {t.name: sorted(map(str, rows(catalog, t.name, days[-1]))) for t in TABLES}
    load_day(pg, catalog, days[-1])
    after = {t.name: sorted(map(str, rows(catalog, t.name, days[-1]))) for t in TABLES}
    assert after == before


def test_rerunning_an_old_day_of_a_changed_table_leaves_it_unchanged(nightly):
    pg, catalog, days = nightly
    before = sorted(map(str, rows(catalog, "borrowers", days[3])))
    load_table(pg, catalog, SPECS["borrowers"], days[3])
    assert sorted(map(str, rows(catalog, "borrowers", days[3]))) == before


def test_an_old_day_that_was_never_loaded_is_refused(nightly):
    pg, catalog, days = nightly
    with pytest.raises(RuntimeError, match="was never loaded"):
        load_table(pg, catalog, SPECS["borrowers"], date(2025, 12, 31))


def test_an_old_day_of_an_arrival_table_can_be_rerun(nightly):
    pg, catalog, days = nightly
    before = sorted(map(str, rows(catalog, "payments", days[3])))
    load_table(pg, catalog, SPECS["payments"], days[3])
    assert sorted(map(str, rows(catalog, "payments", days[3]))) == before


# ---------- snapshot tables ----------


def test_small_reference_tables_are_copied_whole_every_day(nightly):
    _, catalog, days = nightly
    assert all(len(rows(catalog, "loan_products", d)) == 5 for d in days)
