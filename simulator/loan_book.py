"""The starting loan book: loans the bank already has on the first simulated day.

Each loan was made 1 to 60 months before the start date, and every installment due BEFORE the
start date is assumed paid on time, so its balance is already paid down. (Their old payment rows
are not created: think of it as the bank moving its existing book into this system on day 0.)

Run:  make sim-init    (load the book into an empty database)
      make sim-reset   (wipe all simulated data, then load the book again)
"""

import argparse
import sys
from dataclasses import dataclass
from datetime import date, timedelta

import psycopg

from simulator import settings
from simulator.amortization import split_payment
from simulator.db import connect, insert_rows
from simulator.fake_data import (
    PRODUCTS,
    add_months,
    at_nine_am,
    faker_for,
    make_borrower,
    make_escrow_account,
    make_loan,
    pick_product,
    rng_for,
)

# Every table the simulator writes to (loan_products is fixed reference data, so it stays).
SIMULATED_TABLES = [
    "loan_delinquency_daily",
    "payments",
    "escrow_disbursements",
    "escrow_accounts",
    "loans",
    "borrowers",
]


@dataclass
class LoanBook:
    borrowers: list[dict]
    loans: list[dict]
    escrow_accounts: list[dict]


def due_date(loan: dict, n: int) -> date:
    """The due date of installment number n (0 = the first one). Always the 1st of a month."""
    return add_months(loan["first_payment_date"], n)


def installments_due_before(loan: dict, day: date) -> int:
    """How many installments were due before `day`."""
    count = 0
    while count < loan["term_months"] and due_date(loan, count) < day:
        count += 1
    return count


def apply_on_time_payments(loan: dict, count: int) -> None:
    """Pay down `loan` as if its first `count` installments were paid on their due dates."""
    balance = loan["principal_amount"]
    for _ in range(count):
        _, principal = split_payment(balance, loan["interest_rate"], loan["monthly_payment"])
        balance -= principal
    loan["current_balance"] = balance
    loan["next_due_date"] = due_date(loan, count)
    if count:
        loan["updated_at"] = at_nine_am(due_date(loan, count - 1))


def build_loan_book(
    seed: int = settings.SEED,
    start_date: date = settings.START_DATE,
    n_loans: int = settings.INITIAL_LOANS,
) -> LoanBook:
    """Create the starting book. Same arguments -> exactly the same book."""
    rng = rng_for(seed, "initial-loan-book")
    fake = faker_for(rng)
    book = LoanBook([], [], [])

    for loan_id in range(1, n_loans + 1):
        # Pick the product first, then an age that fits it: a 36-month loan made 5 years ago
        # would already be repaid, so it can be at most 34 months old (still active today).
        product_code = pick_product(rng)
        max_age = min(settings.MAX_LOAN_AGE_MONTHS, PRODUCTS[product_code].term_months - 2)
        months_ago = rng.randint(1, max_age)
        origination = start_date - timedelta(days=months_ago * 30 + rng.randint(0, 29))

        borrower = make_borrower(rng, fake, borrower_id=loan_id, as_of=origination)
        loan = make_loan(rng, loan_id, borrower, origination, product_code)

        apply_on_time_payments(loan, installments_due_before(loan, start_date))
        book.borrowers.append(borrower)
        book.loans.append(loan)

        if PRODUCTS[loan["product_code"]].has_escrow:
            escrow = make_escrow_account(rng, len(book.escrow_accounts) + 1, loan)
            # Money saved up since the last tax/insurance bill (1 to 12 months' worth).
            escrow["balance"] = escrow["monthly_amount"] * rng.randint(1, 12)
            escrow["updated_at"] = loan["updated_at"]
            book.escrow_accounts.append(escrow)

    return book


def reset(conn: psycopg.Connection) -> None:
    """Delete all simulated data (keeps the tables and the product list)."""
    tables = ", ".join(f"lending.{t}" for t in SIMULATED_TABLES)
    conn.execute(f"truncate {tables} restart identity")


def load_loan_book(conn: psycopg.Connection, book: LoanBook) -> None:
    """Insert the book in one transaction. Refuses if the database already has loans."""
    with conn.transaction():
        (existing,) = conn.execute("select count(*) from lending.loans").fetchone()
        if existing:
            raise RuntimeError(
                f"lending.loans already has {existing} rows. Use `make sim-reset` to start over."
            )
        insert_rows(conn, "borrowers", book.borrowers)
        insert_rows(conn, "loans", book.loans)
        insert_rows(conn, "escrow_accounts", book.escrow_accounts)
        # We chose the IDs ourselves, so move each ID counter past them; otherwise the next
        # row inserted without an ID would get id 1 and clash.
        for table, column in [
            ("borrowers", "borrower_id"),
            ("loans", "loan_id"),
            ("escrow_accounts", "escrow_account_id"),
        ]:
            conn.execute(
                f"select setval(pg_get_serial_sequence('lending.{table}', '{column}'),"
                f" (select coalesce(max({column}), 1) from lending.{table}))"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reset", action="store_true", help="wipe simulated data first")
    parser.add_argument("--seed", type=int, default=settings.SEED)
    parser.add_argument("--start-date", type=date.fromisoformat, default=settings.START_DATE)
    parser.add_argument("--loans", type=int, default=settings.INITIAL_LOANS)
    args = parser.parse_args(argv)

    book = build_loan_book(args.seed, args.start_date, args.loans)
    with connect(autocommit=True) as conn:
        if args.reset:
            reset(conn)
        load_loan_book(conn, book)
    print(
        f"Loaded {len(book.loans):,} loans, {len(book.borrowers):,} borrowers and "
        f"{len(book.escrow_accounts):,} escrow accounts as of {args.start_date} (seed {args.seed})."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
