"""Tests for the fake-data generator and the loan math."""

from datetime import date
from decimal import Decimal

import pytest

from simulator.amortization import monthly_payment, split_payment
from simulator.db import insert_rows
from simulator.fake_data import (
    PRODUCTS,
    faker_for,
    first_of_month_after_next,
    make_borrower,
    make_escrow_account,
    make_loan,
    rng_for,
)

DAY = date(2026, 1, 15)


def make_book(seed: int, n: int) -> tuple[list[dict], list[dict], list[dict]]:
    """n borrowers, each with one loan; escrow accounts for the mortgages."""
    rng = rng_for(seed, "test-book")
    fake = faker_for(rng)
    borrowers = [make_borrower(rng, fake, i, DAY) for i in range(1, n + 1)]
    loans = [make_loan(rng, b["borrower_id"], b, DAY) for b in borrowers]
    escrows = [
        make_escrow_account(rng, loan["loan_id"], loan)
        for loan in loans
        if PRODUCTS[loan["product_code"]].has_escrow
    ]
    return borrowers, loans, escrows


# ---------- repeatable randomness ----------


def test_same_seed_gives_identical_data():
    assert make_book(seed=42, n=50) == make_book(seed=42, n=50)


def test_different_seed_gives_different_data():
    assert make_book(seed=42, n=50) != make_book(seed=7, n=50)


def test_each_day_gets_its_own_stream():
    day_1 = rng_for(42, "day", date(2026, 1, 1)).random()
    day_2 = rng_for(42, "day", date(2026, 1, 2)).random()
    assert day_1 != day_2
    assert day_1 == rng_for(42, "day", date(2026, 1, 1)).random()


# ---------- loan math ----------


def test_monthly_payment_matches_the_standard_formula():
    # $300,000 at 6.5 % for 30 years is a well-known figure: $1,896.20
    assert monthly_payment(Decimal(300_000), Decimal("0.065"), 360) == Decimal("1896.20")


def test_first_payment_split_is_mostly_interest():
    interest, principal = split_payment(Decimal(300_000), Decimal("0.065"), Decimal("1896.20"))
    assert (interest, principal) == (Decimal("1625.00"), Decimal("271.20"))


@pytest.mark.parametrize("code", list(PRODUCTS))
def test_paying_every_installment_repays_the_loan_exactly(code):
    principal, rate, term = Decimal(20_000), PRODUCTS[code].base_rate, PRODUCTS[code].term_months
    payment = monthly_payment(principal, rate, term)
    balance = principal
    for n in range(1, term + 1):
        _, paid = split_payment(balance, rate, payment, is_final=(n == term))
        balance -= paid
    assert balance == 0


def test_first_payment_is_due_on_the_first_of_the_month_after_next():
    assert first_of_month_after_next(date(2026, 1, 15)) == date(2026, 3, 1)
    assert first_of_month_after_next(date(2026, 11, 30)) == date(2027, 1, 1)


# ---------- generated rows look sensible ----------


def test_generated_values_stay_in_realistic_ranges():
    borrowers, loans, _ = make_book(seed=1, n=300)
    assert all(300 <= b["credit_score"] <= 850 for b in borrowers)
    assert all(18_000 <= b["annual_income"] <= 750_000 for b in borrowers)
    assert all(Decimal("0.02") <= loan["interest_rate"] < Decimal("0.25") for loan in loans)
    assert all(loan["monthly_payment"] > 0 for loan in loans)
    assert {loan["product_code"] for loan in loans} == set(PRODUCTS)  # every product appears


def test_emails_never_point_at_real_inboxes():
    borrowers, _, _ = make_book(seed=1, n=300)
    domains = {b["email"].split("@")[1] for b in borrowers}
    assert domains <= {"example.com", "example.org", "example.net"}


def test_ages_come_from_the_simulated_date_not_today():
    borrowers, _, _ = make_book(seed=1, n=300)
    ages = [(DAY - b["date_of_birth"]).days / 365.25 for b in borrowers]
    assert min(ages) > 20.9 and max(ages) < 75.1


# ---------- generated rows pass the database's rules ----------


def test_generated_rows_are_accepted_by_postgres(db):
    borrowers, loans, escrows = make_book(seed=3, n=300)
    insert_rows(db, "borrowers", borrowers)
    insert_rows(db, "loans", loans)
    insert_rows(db, "escrow_accounts", escrows)
    (count,) = db.execute("select count(*) from lending.loans").fetchone()
    assert count == 300


def test_products_in_code_match_products_in_the_database(db):
    rows = db.execute("select product_code, has_escrow from lending.loan_products").fetchall()
    assert dict(rows) == {code: p.has_escrow for code, p in PRODUCTS.items()}


def test_money_is_written_as_plain_numbers_not_scientific_notation():
    borrowers, loans, escrows = make_book(seed=1, n=300)
    money = [b["annual_income"] for b in borrowers]
    money += [loan[k] for loan in loans for k in ("principal_amount", "monthly_payment")]
    money += [e["monthly_amount"] for e in escrows]
    assert not [m for m in money if "E" in str(m)]
