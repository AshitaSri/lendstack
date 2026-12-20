"""Run the lender one business day at a time.

Each business day (Monday to Friday), in this order:
1. Escrow bills. On the first business day of a month, mortgages whose anniversary month it is
   get their yearly property tax + insurance paid out of escrow (the pot can go negative).
2. Payments. Every active loan has a next unpaid installment. WHEN the borrower pays it is
   decided once per installment from the seed, so a re-run always makes the same decision:
     - reliable payers (most people): up to a week early, sometimes a few days late
     - often-late payers: 3 to 25 days late
     - struggling payers: very late, or they skip the installment entirely
   Paid more than 15 days after the due date -> a 5 % late fee.
3. Early payoffs. A borrower who is not behind may pay off the whole loan (refinance, sale).
4. Charge-offs. A loan 120+ days past due is written off and closed.
5. New loans. 2 to 8 new borrowers take out a loan.
6. Delinquency. Every loan still active gets today's row: days past due and amount past due.

Run:  make sim-run days=30    (simulates the next 30 business days)
"""

import argparse
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from pymongo.database import Database
from pymongo.errors import PyMongoError

from simulator import mess, settings
from simulator.amortization import split_payment, to_cents
from simulator.db import advance_id_counters, connect, insert_rows
from simulator.events import write_events
from simulator.fake_data import (
    PRODUCTS,
    add_months,
    at_nine_am,
    faker_for,
    make_borrower,
    make_escrow_account,
    make_loan,
    rng_for,
)
from simulator.mongo import DB_NAME, connect_mongo
from simulator.processor_file import write_processor_file

LATE_FEE_AFTER_DAYS = 15
LATE_FEE_RATE = Decimal("0.05")  # 5 % of the monthly payment
CHARGE_OFF_AFTER_DAYS = 120
PAYMENT_METHODS = {"ach": 70, "card": 15, "check": 10, "wire": 5}
# Chance per business day that a borrower who is up to date pays the whole loan off.
# About 1 % a month for mortgages (refinance, home sale), about 2 % for car/personal loans.
EARLY_PAYOFF_CHANCE = {True: 0.0004, False: 0.001}  # key: product has escrow (= mortgage)
NEW_LOANS_PER_DAY = (2, 8)
PROPERTY_TAX_SHARE = Decimal("0.75")  # the rest of the yearly escrow bill is insurance


@dataclass
class DaySummary:
    day: date
    payments: int = 0
    late_payments: int = 0
    late_fees: int = 0
    early_payoffs: int = 0
    paid_off: int = 0  # all loans closed as paid off today (final installment or early)
    charge_offs: int = 0
    new_loans: int = 0
    escrow_bills: int = 0
    collected: Decimal = Decimal(0)
    loans_30_plus_days_late: int = 0
    address_changes: int = 0
    # deliberate mess (only when messy=True)
    duplicate_payments: int = 0
    late_arriving_payments: int = 0
    missing_contact_fields: int = 0
    events: int = 0  # borrower activity events written to MongoDB


# ---------- calendar ----------


def next_business_day(day: date) -> date:
    day += timedelta(days=1)
    while day.weekday() >= 5:  # 5 = Saturday, 6 = Sunday
        day += timedelta(days=1)
    return day


def first_business_day(start: date) -> date:
    return start if start.weekday() < 5 else next_business_day(start)


def business_days_before(day: date, n: int) -> date:
    for _ in range(n):
        day -= timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
    return day


def is_first_business_day_of_month(day: date) -> bool:
    return day == first_business_day(day.replace(day=1))


def months_between(earlier: date, later: date) -> int:
    return (later.year - earlier.year) * 12 + later.month - earlier.month


# ---------- borrower behaviour (all decided by the seed) ----------


def payer_type(seed: int, loan_id: int, credit_score: int) -> str:
    """Each borrower's habit, fixed for the life of the loan. Low scores struggle more."""
    struggling = 0.03 + max(0, 680 - credit_score) * 0.0004  # e.g. score 580 -> 7 %
    roll = rng_for(seed, "payer", loan_id).random()
    if roll < struggling:
        return "struggling"
    if roll < struggling + 0.12:
        return "often_late"
    return "reliable"


def planned_payment_date(seed: int, loan_id: int, due: date, payer: str) -> date | None:
    """When this borrower pays the installment due on `due`. None = they skip it."""
    rng = rng_for(seed, "installment", loan_id, due)
    if payer == "reliable":  # mostly autopay: on or before the due date, sometimes a bit late
        offset = rng.randint(-7, 0) if rng.random() < 0.85 else rng.randint(1, 12)
    elif payer == "often_late":
        offset = rng.randint(3, 25)
    else:  # struggling
        if rng.random() < 0.5:
            return None
        offset = rng.randint(15, 45)
    return due + timedelta(days=offset)


# ---------- payments ----------


def payment_row(
    seed: int, loan: dict, today: date, paid_on: date | None = None, **amounts: Decimal
) -> dict:
    """A payment recorded today (created_at). paid_on = when the money was actually paid."""
    rng = rng_for(seed, "payment", loan["loan_id"], loan["next_due_date"])
    return {
        "loan_id": loan["loan_id"],
        "external_ref": f"TXN-{rng.getrandbits(48):012x}",
        "due_date": loan["next_due_date"],
        "payment_date": paid_on or today,
        "payment_method": rng.choices(list(PAYMENT_METHODS), list(PAYMENT_METHODS.values()))[0],
        "amount": sum(amounts.values()),
        **amounts,
        "created_at": at_nine_am(today),
    }


def installment_payment(seed: int, loan: dict, today: date, messy: bool = False) -> dict | None:
    """The installment payment that reaches the bank today, or None.

    Messy mode: a few payments arrive late, i.e. they were paid 1-3 business days ago but are
    only recorded today. Their payment_date is the real (earlier) date; created_at is today.
    """
    payer = payer_type(seed, loan["loan_id"], loan["credit_score"])
    planned = planned_payment_date(seed, loan["loan_id"], loan["next_due_date"], payer)
    if planned is None or planned > today:
        return None
    delay = mess.arrival_delay(seed, loan["loan_id"], loan["next_due_date"]) if messy else 0
    paid_on = business_days_before(today, delay)

    installment_number = months_between(loan["first_payment_date"], loan["next_due_date"]) + 1
    interest, principal = split_payment(
        loan["current_balance"],
        loan["interest_rate"],
        loan["monthly_payment"],
        is_final=installment_number >= loan["term_months"],
    )
    days_late = (paid_on - loan["next_due_date"]).days  # judged on when it was actually paid
    late_fee = Decimal(0)
    if days_late > LATE_FEE_AFTER_DAYS:
        late_fee = to_cents(loan["monthly_payment"] * LATE_FEE_RATE)
    return payment_row(
        seed,
        loan,
        today,
        paid_on,
        principal_amount=principal,
        interest_amount=interest,
        escrow_amount=loan["escrow_monthly"] or Decimal(0),
        late_fee_amount=late_fee,
    )


def early_payoff(seed: int, loan: dict, today: date) -> dict | None:
    """Maybe pay off the whole loan today (only borrowers who are not behind)."""
    if loan["next_due_date"] < today:
        return None
    chance = EARLY_PAYOFF_CHANCE[loan["escrow_account_id"] is not None]
    if rng_for(seed, "payoff", loan["loan_id"], today).random() >= chance:
        return None
    # Interest owed since the last due date: the balance x the yearly rate x days / 365.
    last_due = add_months(loan["next_due_date"], -1)
    days = max(0, (today - last_due).days)
    interest = to_cents(loan["current_balance"] * loan["interest_rate"] * days / 365)
    return payment_row(
        seed,
        loan,
        today,
        principal_amount=loan["current_balance"],
        interest_amount=interest,
        escrow_amount=Decimal(0),
        late_fee_amount=Decimal(0),
    )


def apply_payment(loan: dict, payment: dict, today: date) -> None:
    """Reduce the balance; move on to the next installment, or close the loan if fully paid."""
    loan["current_balance"] -= payment["principal_amount"]
    if loan["current_balance"] == 0:
        loan.update(status="paid_off", closed_date=today, next_due_date=None)
    else:
        loan["next_due_date"] = add_months(loan["next_due_date"], 1)


# ---------- other events ----------


def escrow_bills(conn: psycopg.Connection, seed: int, day: date) -> list[dict]:
    """Yearly tax + insurance for active mortgages whose anniversary month starts today.

    The bill is about 12 months of escrow, but taxes and insurance change: -5 % to +15 %.
    A bill bigger than what was saved pushes the pot below zero (an escrow shortage).
    """
    accounts = conn.execute(
        """
        select e.escrow_account_id, e.monthly_amount
        from lending.escrow_accounts e join lending.loans l using (loan_id)
        where l.status = 'active'
          and extract(month from l.origination_date) = %s
          and l.origination_date < %s
        order by e.escrow_account_id
        """,
        (day.month, day.replace(day=1)),
    ).fetchall()
    rows = []
    for account_id, monthly in accounts:
        change = Decimal(
            str(round(rng_for(seed, "escrow-bill", account_id, day).uniform(-0.05, 0.15), 3))
        )
        yearly = to_cents(monthly * 12 * (1 + change))
        tax = to_cents(yearly * PROPERTY_TAX_SHARE)
        for kind, amount in [("property_tax", tax), ("homeowners_insurance", yearly - tax)]:
            rows.append(
                {
                    "escrow_account_id": account_id,
                    "disbursement_date": day,
                    "disbursement_type": kind,
                    "amount": amount,
                    "created_at": at_nine_am(day),
                }
            )
    return rows


def originate_loans(conn: psycopg.Connection, seed: int, day: date):
    """Today's new borrowers, their loans, and escrow accounts for the mortgages."""
    rng = rng_for(seed, "new-loans", day)
    fake = faker_for(rng)
    next_borrower, next_loan, next_escrow = conn.execute(
        "select (select coalesce(max(borrower_id), 0) + 1 from lending.borrowers),"
        " (select coalesce(max(loan_id), 0) + 1 from lending.loans),"
        " (select coalesce(max(escrow_account_id), 0) + 1 from lending.escrow_accounts)"
    ).fetchone()

    borrowers, loans, escrows = [], [], []
    for i in range(rng.randint(*NEW_LOANS_PER_DAY)):
        borrower = make_borrower(rng, fake, next_borrower + i, as_of=day)
        loan = make_loan(rng, next_loan + i, borrower, day)
        borrowers.append(borrower)
        loans.append(loan)
        if PRODUCTS[loan["product_code"]].has_escrow:
            escrows.append(make_escrow_account(rng, next_escrow + len(escrows), loan))
    return borrowers, loans, escrows


def delinquency_row(loan: dict, today: date) -> dict:
    """Days past due = days since the oldest unpaid due date (0 if nothing is overdue)."""
    due = loan["next_due_date"]
    missed = 0
    while add_months(due, missed) < today:  # count overdue installments
        missed += 1
    owed_per_month = loan["monthly_payment"] + (loan["escrow_monthly"] or Decimal(0))
    return {
        "loan_id": loan["loan_id"],
        "as_of_date": today,
        "days_past_due": max(0, (today - due).days),
        "amount_past_due": missed * owed_per_month,
        "created_at": at_nine_am(today),
    }


# ---------- one day ----------

ACTIVE_LOANS = """
    select l.loan_id, l.interest_rate, l.monthly_payment, l.current_balance, l.term_months,
           l.first_payment_date, l.next_due_date, l.status, l.closed_date, b.credit_score,
           e.escrow_account_id, e.monthly_amount as escrow_monthly
    from lending.loans l
    join lending.borrowers b using (borrower_id)
    left join lending.escrow_accounts e using (loan_id)
    where l.status = 'active'
    order by l.loan_id
"""


def last_simulated_day(conn: psycopg.Connection) -> date | None:
    return conn.execute("select max(as_of_date) from lending.loan_delinquency_daily").fetchone()[0]


def expected_next_day(conn: psycopg.Connection, start_date: date) -> date:
    last = last_simulated_day(conn)
    return first_business_day(start_date) if last is None else next_business_day(last)


def run_day(
    conn: psycopg.Connection,
    day: date,
    seed: int = settings.SEED,
    start_date: date = settings.START_DATE,
    messy: bool = False,
) -> DaySummary:
    """Simulate `day` in one transaction. Days must be run in order, each exactly once.

    messy=True adds deliberate, realistic mistakes (see simulator/mess.py). Every mistake and
    every address change is written to the answer key, sim_truth.injected_events.
    """
    expected = expected_next_day(conn, start_date)
    if day != expected:
        raise RuntimeError(f"The next day to simulate is {expected}, not {day}.")

    summary = DaySummary(day)
    now = at_nine_am(day)
    with conn.transaction():
        loans = conn.cursor(row_factory=dict_row).execute(ACTIVE_LOANS).fetchall()
        escrow_change = defaultdict(Decimal)  # escrow_account_id -> money in (+) or out (-)
        payments, changed_loans, truth = [], [], []

        # 1. Escrow bills
        disbursements = escrow_bills(conn, seed, day) if is_first_business_day_of_month(day) else []
        for row in disbursements:
            escrow_change[row["escrow_account_id"]] -= row["amount"]
        summary.escrow_bills = len({row["escrow_account_id"] for row in disbursements})

        for loan in loans:
            # 2. Regular payment, or 3. early payoff
            payment = installment_payment(seed, loan, day, messy)
            is_early_payoff = False
            if payment is None:
                payment = early_payoff(seed, loan, day)
                is_early_payoff = payment is not None
            if payment:
                summary.payments += 1
                summary.collected += payment["amount"]
                # A due date on a weekend moves to the next business day, like at real lenders.
                late = payment["payment_date"] > first_business_day(loan["next_due_date"])
                summary.late_payments += late
                summary.late_fees += payment["late_fee_amount"] > 0
                summary.early_payoffs += is_early_payoff
                apply_payment(loan, payment, day)
                summary.paid_off += loan["status"] == "paid_off"
                payments.append(payment)
                changed_loans.append(loan)
                if payment["payment_date"] < day:  # late-arriving (messy mode only)
                    summary.late_arriving_payments += 1
                    truth.append(
                        mess.truth_row(
                            day,
                            "late_arriving_payment",
                            "payments",
                            payment["external_ref"],
                            payment_date=payment["payment_date"],
                            recorded_on=day,
                        )
                    )
                if messy and mess.is_duplicated(seed, payment["external_ref"]):
                    payments.append(dict(payment))  # same row again; the balance moves once
                    summary.duplicate_payments += 1
                    truth.append(
                        mess.truth_row(
                            day, "duplicate_payment", "payments", payment["external_ref"]
                        )
                    )
                if loan["escrow_account_id"]:
                    escrow_change[loan["escrow_account_id"]] += payment["escrow_amount"]

            # 4. Charge-off
            elif (day - loan["next_due_date"]).days >= CHARGE_OFF_AFTER_DAYS:
                loan.update(status="charged_off", closed_date=day, next_due_date=None)
                summary.charge_offs += 1
                changed_loans.append(loan)

        # 5. New loans (messy mode: some new borrowers are saved without an email or phone)
        new_borrowers, new_loans, new_escrows = originate_loans(conn, seed, day)
        summary.new_loans = len(new_loans)
        for borrower in new_borrowers if messy else []:
            for field in mess.drop_contact_info(seed, borrower):
                summary.missing_contact_fields += 1
                truth.append(
                    mess.truth_row(day, f"missing_{field}", "borrowers", borrower["borrower_id"])
                )

        # Address changes: some existing borrowers move (normal business, in both modes)
        movers = []
        borrower_ids = conn.execute(
            "select distinct borrower_id from lending.loans where status = 'active' order by 1"
        ).fetchall()
        for (borrower_id,) in borrower_ids:
            address = mess.new_address(seed, borrower_id, day)
            if address:
                movers.append({**address, "updated_at": now, "borrower_id": borrower_id})
                truth.append(
                    mess.truth_row(
                        day, "address_change", "borrowers", borrower_id, fields=",".join(address)
                    )
                )
        summary.address_changes = len(movers)

        # 6. Delinquency, for every loan still active at the end of the day
        still_active = [loan for loan in loans if loan["status"] == "active"]
        delinquency = [delinquency_row(loan, day) for loan in still_active]
        delinquency += [delinquency_row(loan | {"escrow_monthly": None}, day) for loan in new_loans]
        summary.loans_30_plus_days_late = sum(row["days_past_due"] >= 30 for row in delinquency)

        # Write everything
        insert_rows(conn, "payments", payments)
        insert_rows(conn, "escrow_disbursements", disbursements)
        with conn.cursor() as cur:
            cur.executemany(
                "update lending.loans set current_balance = %s, next_due_date = %s, status = %s,"
                " closed_date = %s, updated_at = %s where loan_id = %s",
                [
                    (
                        loan["current_balance"],
                        loan["next_due_date"],
                        loan["status"],
                        loan["closed_date"],
                        now,
                        loan["loan_id"],
                    )
                    for loan in changed_loans
                ],
            )
            cur.executemany(
                "update lending.escrow_accounts set balance = balance + %s, updated_at = %s"
                " where escrow_account_id = %s",
                [(change, now, account_id) for account_id, change in escrow_change.items()],
            )
            cur.executemany(
                "update lending.borrowers set address_line1 = %(address_line1)s, city = %(city)s,"
                " state = %(state)s, postal_code = %(postal_code)s, updated_at = %(updated_at)s"
                " where borrower_id = %(borrower_id)s",
                movers,
            )
        insert_rows(conn, "borrowers", new_borrowers)
        insert_rows(conn, "loans", new_loans)
        insert_rows(conn, "escrow_accounts", new_escrows)
        advance_id_counters(conn)
        insert_rows(conn, "loan_delinquency_daily", delinquency)
        insert_rows(conn, "injected_events", truth, schema="sim_truth")
    return summary


def run_days(
    conn: psycopg.Connection,
    n_days: int,
    seed: int = settings.SEED,
    start_date: date = settings.START_DATE,
    messy: bool = False,
    processor_dir: Path | None = None,
    mongo_db: Database | None = None,
) -> list[DaySummary]:
    """Simulate the next `n_days` business days after the last one already simulated.

    After each day is committed, optionally also write:
    - processor_dir: the payment processor's CSV file for the day
    - mongo_db: the day's borrower activity events in MongoDB
    (Neither can be part of the Postgres transaction; both are safe to write again.)
    """
    summaries = []
    for _ in range(n_days):
        day = expected_next_day(conn, start_date)
        summary = run_day(conn, day, seed, start_date, messy)
        if processor_dir:
            write_processor_file(conn, day, processor_dir, seed)
        if mongo_db is not None:
            summary.events = write_events(conn, mongo_db, day, seed)
        summaries.append(summary)
    return summaries


COLUMNS = [
    ("payments", "payments"),
    ("late", "late_payments"),
    ("fees", "late_fees"),
    ("payoffs", "early_payoffs"),
    ("chg-off", "charge_offs"),
    ("new", "new_loans"),
    ("bills", "escrow_bills"),
    ("30+late", "loans_30_plus_days_late"),
    ("moved", "address_changes"),
    ("dupes", "duplicate_payments"),
    ("late-in", "late_arriving_payments"),
    ("no-info", "missing_contact_fields"),
    ("events", "events"),
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=1, help="how many business days to run")
    parser.add_argument("--seed", type=int, default=settings.SEED)
    parser.add_argument("--clean", action="store_true", help="no deliberate mess")
    parser.add_argument(
        "--postgres-only",
        action="store_true",
        help="write only Postgres: no processor CSV files, no MongoDB events"
        " (used for the separate training database)",
    )
    args = parser.parse_args(argv)

    mongo = None
    if not args.postgres_only:
        try:
            mongo = connect_mongo(serverSelectionTimeoutMS=3000)
            mongo.admin.command("ping")
        except PyMongoError as exc:
            raise SystemExit(
                f"MongoDB is not reachable ({exc.__class__.__name__}).\n"
                'Start it first:  make up s="postgres mongo"'
            ) from exc

    print(f"{'day':<12}" + "".join(f"{title:>9}" for title, _ in COLUMNS))
    with connect(autocommit=True) as conn:
        days = run_days(
            conn,
            args.days,
            args.seed,
            messy=not args.clean,
            processor_dir=None if args.postgres_only else settings.PROCESSOR_DIR,
            mongo_db=None if mongo is None else mongo[DB_NAME],
        )
        for s in days:
            print(f"{s.day!s:<12}" + "".join(f"{getattr(s, field):>9}" for _, field in COLUMNS))
    if mongo is not None:
        mongo.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
