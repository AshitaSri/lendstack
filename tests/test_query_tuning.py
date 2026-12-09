"""Tests for the performance indexes (migration 0006) and the rewritten bronze WHERE."""

from datetime import date

import pytest

from ingestion.bronze_postgres import WHERE
from simulator.query_tuning import (
    INDEXES,
    OLD_ARRIVAL_WHERE,
    PARAMS,
    Q3_OLD,
    QUERIES,
    compare,
    measure,
)

DAY = date(2026, 4, 15)


def test_migration_creates_the_performance_indexes(db):
    names = {
        f"lending.{row[0]}"
        for row in db.execute("select indexname from pg_indexes where schemaname = 'lending'")
    }
    assert set(INDEXES) <= names


@pytest.mark.parametrize("timezone", ["UTC", "America/New_York", "Asia/Kolkata"])
def test_new_arrival_where_picks_exactly_the_same_rows_as_the_old_one(db, timezone):
    """Edge cases around midnight UTC, written in other time zones too, in any session zone."""
    db.execute(f"set timezone = '{timezone}'")
    old = OLD_ARRIVAL_WHERE.removeprefix("where ")
    new = WHERE["arrival"].strip().removeprefix("where")
    rows = db.execute(
        f"""
        with t(created_at) as (values
            (timestamptz '2026-04-14 23:59:59.999999+00'),
            (timestamptz '2026-04-15 00:00:00+00'),
            (timestamptz '2026-04-15 12:00:00+00'),
            (timestamptz '2026-04-15 23:59:59.999999+00'),
            (timestamptz '2026-04-16 00:00:00+00'),
            (timestamptz '2026-04-15 22:30:00-05'),
            (timestamptz '2026-04-15 02:00:00+05'))
        select ({old}) as old, ({new}) as new from t
        """,
        {"day": DAY},
    ).fetchall()
    assert [r[0] for r in rows] == [r[1] for r in rows]
    assert sum(r[1] for r in rows) == 3


@pytest.fixture
def busy_db(db):
    """200 loans x 60 days of delinquency rows (12,000), many of them 30+ days late.

    Foreign keys are switched off for this session (replica mode) so we can fill the table
    quickly without creating borrowers and loans first.
    """
    db.execute("set session_replication_role = replica")
    db.execute(
        """
        insert into lending.loan_delinquency_daily
            (loan_id, as_of_date, days_past_due, amount_past_due, created_at)
        select l, d::date, l % 120, case when l % 120 = 0 then 0 else 100 end,
               d + interval '18 hours'
        from generate_series(timestamptz '2026-03-01', '2026-04-29', interval '1 day') d,
             generate_series(1, 200) l
        order by d, l  -- day by day, like the real nightly inserts
        """
    )
    db.execute(
        """
        insert into lending.payments (loan_id, external_ref, due_date, payment_date,
            payment_method, amount, principal_amount, interest_amount, escrow_amount,
            late_fee_amount, created_at)
        select l % 1000, 'REF', d::date, d::date, 'ach', 100, 100, 0, 0, 0, d
        from generate_series(1, 5000) l,
             generate_series(timestamptz '2026-01-01', '2026-01-02', interval '1 day') d
        """
    )
    db.execute("analyze lending.loan_delinquency_daily")
    db.execute("analyze lending.payments")
    return db


@pytest.mark.parametrize("query", QUERIES, ids=lambda q: q.name[:2])
def test_each_query_uses_its_index_and_reads_far_less(busy_db, query):
    before, after = next((b, a) for q, b, a in compare(busy_db) if q == query)
    assert any(query.index in scan for scan in after.scans)
    assert after.rows == before.rows  # same answer
    assert after.pages * 5 < before.pages  # at least 5x fewer pages read


def test_old_where_cannot_use_the_index_even_when_it_exists(busy_db):
    busy_db.execute("set enable_seqscan = off")  # push Postgres towards any usable index
    scans = measure(busy_db, Q3_OLD, PARAMS, runs=1).scans
    assert not any(Q3_OLD.index in scan for scan in scans)


def test_compare_leaves_the_indexes_in_place(busy_db):
    compare(busy_db)
    names = {
        f"lending.{row[0]}"
        for row in busy_db.execute("select indexname from pg_indexes where schemaname = 'lending'")
    }
    assert set(INDEXES) <= names
