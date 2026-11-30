"""Tests for the business-day simulator (payments + delinquency)."""

from datetime import date
from decimal import Decimal

import pytest

from simulator.business_day import (
    delinquency_row,
    next_business_day,
    payer_type,
    planned_payment_date,
    run_day,
    run_days,
)
from simulator.loan_book import build_loan_book, load_loan_book, reset

START = date(2026, 1, 1)  # a Thursday
SEED = 42

# One fingerprint of everything the simulator wrote: same data <=> same hash.
FINGERPRINT = """
    select md5(string_agg(x, '|' order by x)) from (
        select concat_ws(',', loan_id, external_ref, due_date, payment_date, amount) as x
            from lending.payments
        union all
        select concat_ws(',', loan_id, as_of_date, days_past_due, amount_past_due)
            from lending.loan_delinquency_daily
        union all
        select concat_ws(',', loan_id, current_balance, next_due_date, status) from lending.loans
    ) t
"""


@pytest.fixture
def bank(db):
    """A throwaway database with a 200-loan starting book, as of START."""
    load_loan_book(db, build_loan_book(seed=SEED, start_date=START, n_loans=200))
    return db


def opening_balances(conn) -> dict:
    loans = dict(conn.execute("select loan_id, current_balance from lending.loans"))
    escrow = dict(conn.execute("select loan_id, balance from lending.escrow_accounts"))
    return {"loans": loans, "escrow": escrow}


# ---------- calendar and rules ----------


def test_weekends_are_skipped():
    assert next_business_day(date(2026, 1, 2)) == date(2026, 1, 5)  # Friday -> Monday


def test_days_must_run_in_order_and_only_once(bank):
    with pytest.raises(RuntimeError, match="next day to simulate is 2026-01-01"):
        run_day(bank, date(2026, 1, 2), SEED, START)  # skipping day 1
    run_day(bank, START, SEED, START)
    with pytest.raises(RuntimeError, match="next day to simulate is 2026-01-02"):
        run_day(bank, START, SEED, START)  # the same day again


def test_borrower_decisions_are_fixed_by_the_seed():
    assert payer_type(SEED, 7, 700) == payer_type(SEED, 7, 700)
    due = date(2026, 2, 1)
    assert planned_payment_date(SEED, 7, due, "often_late") == planned_payment_date(
        SEED, 7, due, "often_late"
    )


def test_days_past_due_counts_from_the_oldest_unpaid_due_date():
    loan = {
        "loan_id": 1,
        "next_due_date": date(2026, 1, 1),
        "monthly_payment": Decimal(1000),
        "escrow_monthly": Decimal(200),
    }
    assert delinquency_row(loan, date(2026, 1, 1))["days_past_due"] == 0  # due today: not late
    late = delinquency_row(loan, date(2026, 2, 10))  # Jan and Feb both unpaid
    assert (late["days_past_due"], late["amount_past_due"]) == (40, 2400)


# ---------- 30 days: the money must add up ----------


@pytest.fixture
def after_30_days(bank):
    opening = opening_balances(bank)
    summaries = run_days(bank, 30, SEED, START)
    return bank, opening, summaries


def test_balances_drop_by_exactly_the_principal_paid(after_30_days):
    conn, opening, _ = after_30_days
    paid = dict(
        conn.execute("select loan_id, sum(principal_amount) from lending.payments group by 1")
    )
    for loan_id, balance in conn.execute("select loan_id, current_balance from lending.loans"):
        assert opening["loans"][loan_id] - paid.get(loan_id, 0) == balance


def test_escrow_grows_by_exactly_the_escrow_paid(after_30_days):
    conn, opening, _ = after_30_days
    paid = dict(conn.execute("select loan_id, sum(escrow_amount) from lending.payments group by 1"))
    for loan_id, balance in conn.execute("select loan_id, balance from lending.escrow_accounts"):
        assert opening["escrow"][loan_id] + paid.get(loan_id, 0) == balance


def test_each_installment_is_paid_at_most_once(after_30_days):
    conn, _, _ = after_30_days
    (duplicates,) = conn.execute(
        "select count(*) from (select loan_id, due_date from lending.payments"
        " group by 1, 2 having count(*) > 1) d"
    ).fetchone()
    assert duplicates == 0


def test_late_fees_only_when_more_than_15_days_late(after_30_days):
    conn, _, _ = after_30_days
    (wrong,) = conn.execute(
        "select count(*) from lending.payments"
        " where (late_fee_amount > 0) <> (payment_date - due_date > 15)"
    ).fetchone()
    assert wrong == 0


def test_every_active_loan_gets_a_delinquency_row_every_day(after_30_days):
    conn, _, summaries = after_30_days
    (days,) = conn.execute(
        "select count(distinct as_of_date) from lending.loan_delinquency_daily"
    ).fetchone()
    assert days == 30
    last = summaries[-1].day
    (rows,) = conn.execute(
        "select count(*) from lending.loan_delinquency_daily where as_of_date = %s", (last,)
    ).fetchone()
    (active,) = conn.execute(
        "select count(*) from lending.loans where status = 'active'"
    ).fetchone()
    assert rows == active


def test_the_month_looks_like_a_real_lender(after_30_days):
    _, _, summaries = after_30_days
    payments = sum(s.payments for s in summaries)
    late = sum(s.late_payments for s in summaries)
    with_fee = sum(s.late_fees for s in summaries)
    assert payments > 200  # about one installment per loan, plus some of February's
    assert 0 < late < payments * 0.4  # some pay after the due date, most don't
    assert 0 < with_fee < payments * 0.1  # few pay after the 15-day grace period
    assert summaries[-1].loans_30_plus_days_late > 0  # a few borrowers stopped paying


def test_rerunning_from_scratch_gives_identical_data(after_30_days):
    conn, _, _ = after_30_days
    first = conn.execute(FINGERPRINT).fetchone()[0]

    reset(conn)
    load_loan_book(conn, build_loan_book(seed=SEED, start_date=START, n_loans=200))
    run_days(conn, 30, SEED, START)

    assert conn.execute(FINGERPRINT).fetchone()[0] == first


def test_a_monday_payment_for_a_sunday_due_date_is_not_late(after_30_days):
    # Feb 1, 2026 is a Sunday, so paying February's installment on Monday Feb 2 is on time.
    # The only late payments on Feb 2 must be for January's installment.
    conn, _, summaries = after_30_days
    feb_2 = next(s for s in summaries if s.day == date(2026, 2, 2))
    (january_paid_feb_2,) = conn.execute(
        "select count(*) from lending.payments"
        " where payment_date = '2026-02-02' and due_date = '2026-01-01'"
    ).fetchone()
    assert feb_2.payments > feb_2.late_payments == january_paid_feb_2
