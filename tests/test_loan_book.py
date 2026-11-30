"""Tests for the starting loan book (simulator/loan_book.py)."""

from datetime import date
from decimal import Decimal

import pytest

from simulator.fake_data import PRODUCTS
from simulator.loan_book import (
    build_loan_book,
    due_date,
    installments_due_before,
    load_loan_book,
    reset,
)

START = date(2026, 1, 1)


@pytest.fixture(scope="module")
def book():
    return build_loan_book(seed=42, start_date=START, n_loans=500)


def test_same_seed_gives_the_same_book(book):
    assert build_loan_book(seed=42, start_date=START, n_loans=500) == book


def test_every_loan_was_made_before_the_start_and_is_still_active(book):
    for loan in book.loans:
        assert loan["origination_date"] < START
        assert loan["status"] == "active"
        assert 0 < loan["current_balance"] <= loan["principal_amount"]
        assert installments_due_before(loan, START) < loan["term_months"]


def test_balance_reflects_the_payments_already_made(book):
    for loan in book.loans:
        paid_any = installments_due_before(loan, START) > 0
        assert (loan["current_balance"] < loan["principal_amount"]) == paid_any


def test_loans_have_a_mix_of_ages(book):
    paid = [installments_due_before(loan, START) for loan in book.loans]
    assert min(paid) == 0  # some are so new that nothing was due yet
    assert max(paid) > 48  # some are years old


def test_only_mortgages_have_escrow(book):
    with_escrow = {e["loan_id"] for e in book.escrow_accounts}
    for loan in book.loans:
        assert (loan["loan_id"] in with_escrow) == PRODUCTS[loan["product_code"]].has_escrow


def test_due_dates_are_monthly_on_the_first():
    loan = {"first_payment_date": date(2025, 11, 1), "term_months": 360}
    assert [due_date(loan, n) for n in range(3)] == [
        date(2025, 11, 1),
        date(2025, 12, 1),
        date(2026, 1, 1),
    ]
    assert installments_due_before(loan, date(2026, 1, 1)) == 2  # Nov + Dec; Jan is due today


# ---------- loading into Postgres ----------


def test_book_loads_into_postgres(db, book):
    load_loan_book(db, book)
    counts = db.execute(
        "select (select count(*) from lending.borrowers), (select count(*) from lending.loans),"
        " (select count(*) from lending.escrow_accounts)"
    ).fetchone()
    assert counts == (500, 500, len(book.escrow_accounts))


def test_loading_twice_is_refused_and_changes_nothing(db, book):
    load_loan_book(db, book)
    with pytest.raises(RuntimeError, match="already has 500 rows"):
        load_loan_book(db, book)
    (count,) = db.execute("select count(*) from lending.loans").fetchone()
    assert count == 500


def test_reset_then_reload_gives_identical_totals(db, book):
    load_loan_book(db, book)
    totals = "select sum(current_balance), sum(principal_amount) from lending.loans"
    before = db.execute(totals).fetchone()
    reset(db)
    assert db.execute("select count(*) from lending.loans").fetchone() == (0,)
    load_loan_book(db, book)
    assert db.execute(totals).fetchone() == before
    assert before[0] > Decimal(0)


def test_id_counters_continue_after_the_book(db, book):
    load_loan_book(db, book)
    (next_id,) = db.execute(
        "select nextval(pg_get_serial_sequence('lending.loans', 'loan_id'))"
    ).fetchone()
    assert next_id == 501
