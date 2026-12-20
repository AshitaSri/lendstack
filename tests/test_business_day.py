"""Tests for the business-day simulator (payments + delinquency)."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from simulator.business_day import (
    CHARGE_OFF_AFTER_DAYS,
    delinquency_row,
    is_first_business_day_of_month,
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
        union all
        select concat_ws(',', escrow_account_id, disbursement_date, disbursement_type, amount)
            from lending.escrow_disbursements
        union all
        select concat_ws(',', borrower_id, ssn, credit_score) from lending.borrowers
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
    loans = conn.execute("select loan_id, principal_amount, current_balance from lending.loans")
    for loan_id, principal, balance in loans:
        start = opening["loans"].get(loan_id, principal)  # new loans start at their principal
        assert start - paid.get(loan_id, 0) == balance


def test_escrow_changes_by_exactly_money_in_minus_bills_out(after_30_days):
    conn, opening, _ = after_30_days
    paid_in = dict(
        conn.execute("select loan_id, sum(escrow_amount) from lending.payments group by 1")
    )
    paid_out = dict(
        conn.execute(
            "select e.loan_id, sum(d.amount) from lending.escrow_disbursements d"
            " join lending.escrow_accounts e using (escrow_account_id) group by 1"
        )
    )
    accounts = conn.execute("select loan_id, monthly_amount, balance from lending.escrow_accounts")
    for loan_id, monthly, balance in accounts:
        start = opening["escrow"].get(loan_id, monthly * 2)  # new accounts start with the cushion
        assert start + paid_in.get(loan_id, 0) - paid_out.get(loan_id, 0) == balance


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


# ---------- loans arriving and leaving ----------


def test_new_loans_arrive_every_day(after_30_days):
    conn, _, summaries = after_30_days
    per_day = dict(
        conn.execute(
            "select origination_date, count(*) from lending.loans"
            " where origination_date >= %s group by 1",
            (START,),
        )
    )
    assert [per_day.get(s.day, 0) for s in summaries] == [s.new_loans for s in summaries]
    assert all(2 <= s.new_loans <= 8 for s in summaries)


def test_paid_off_loans_owe_nothing_and_get_no_more_payments(after_30_days):
    conn, _, summaries = after_30_days
    assert sum(s.early_payoffs for s in summaries) > 0
    (wrong,) = conn.execute(
        "select count(*) from lending.loans l where status = 'paid_off'"
        " and (current_balance <> 0 or exists (select 1 from lending.payments p"
        "      where p.loan_id = l.loan_id and p.payment_date > l.closed_date))"
    ).fetchone()
    assert wrong == 0


def test_escrow_bills_only_on_the_first_business_day_of_a_month(after_30_days):
    conn, _, _ = after_30_days
    rows = conn.execute("select distinct disbursement_date from lending.escrow_disbursements")
    days = [d for (d,) in rows]
    assert days and all(is_first_business_day_of_month(d) for d in days)
    # Each bill goes to a mortgage whose anniversary month it is.
    (wrong_month,) = conn.execute(
        "select count(*) from lending.escrow_disbursements d"
        " join lending.escrow_accounts e using (escrow_account_id)"
        " join lending.loans l using (loan_id)"
        " where extract(month from l.origination_date) <> extract(month from d.disbursement_date)"
    ).fetchone()
    assert wrong_month == 0


def test_a_loan_120_days_behind_is_charged_off(bank):
    # Find a borrower the seed says will NOT pay an installment that is 130 days overdue
    # (someone who pays would catch up a month, and must not be written off).
    overdue_since = START - timedelta(days=CHARGE_OFF_AFTER_DAYS + 10)
    scores = dict(
        bank.execute(
            "select loan_id, credit_score from lending.loans join lending.borrowers"
            " using (borrower_id)"
        )
    )
    loan_id = next(
        loan
        for loan, score in sorted(scores.items())
        if planned_payment_date(SEED, loan, overdue_since, payer_type(SEED, loan, score)) is None
    )
    bank.execute(
        "update lending.loans set next_due_date = %s where loan_id = %s", (overdue_since, loan_id)
    )

    summary = run_day(bank, START, SEED, START)

    status, closed = bank.execute(
        "select status, closed_date from lending.loans where loan_id = %s", (loan_id,)
    ).fetchone()
    (rows_today,) = bank.execute(
        "select count(*) from lending.loan_delinquency_daily where loan_id = %s", (loan_id,)
    ).fetchone()
    assert (status, closed, rows_today) == ("charged_off", START, 0)
    assert summary.charge_offs == 1


def test_postgres_only_never_touches_mongo_or_files(monkeypatch):
    """The training database run (make training-data) must not mix files/events into main data."""
    import contextlib

    import simulator.business_day as bd

    def no_mongo(**_):
        raise AssertionError("MongoDB must not be contacted with --postgres-only")

    calls = {}

    def fake_run_days(conn, n_days, seed, messy, processor_dir, mongo_db):
        calls.update(n_days=n_days, processor_dir=processor_dir, mongo_db=mongo_db)
        return []

    monkeypatch.setattr(bd, "connect_mongo", no_mongo)
    monkeypatch.setattr(bd, "connect", lambda **_: contextlib.nullcontext())
    monkeypatch.setattr(bd, "run_days", fake_run_days)

    assert bd.main(["--days", "3", "--clean", "--postgres-only"]) == 0
    assert calls == {"n_days": 3, "processor_dir": None, "mongo_db": None}
