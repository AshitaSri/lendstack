"""Run the lender one business day at a time (v1: payments and delinquency).

Each business day (Monday to Friday):
1. Payments. Every active loan has a next unpaid installment. When the borrower pays it is
   decided ONCE per installment from the seed, so a re-run always makes the same decision:
     - reliable payers (most people): up to a week early, sometimes a few days late
     - often-late payers: 3 to 25 days late
     - struggling payers: very late, or they skip the installment entirely
   If that planned date has arrived, the payment happens today. Paid more than 15 days after
   the due date -> a 5 % late fee.
2. Delinquency. Every active loan gets today's row: how many days past due, and how much.

Run:  make sim-run days=30    (simulates the next 30 business days)
"""

import argparse
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import psycopg
from psycopg.rows import dict_row

from simulator import settings
from simulator.amortization import split_payment, to_cents
from simulator.db import connect, insert_rows
from simulator.fake_data import add_months, at_nine_am, rng_for

LATE_FEE_AFTER_DAYS = 15
LATE_FEE_RATE = Decimal("0.05")  # 5 % of the monthly payment
PAYMENT_METHODS = {"ach": 70, "card": 15, "check": 10, "wire": 5}


@dataclass
class DaySummary:
    day: date
    payments: int = 0
    late_payments: int = 0
    late_fees: int = 0
    paid_off: int = 0
    collected: Decimal = Decimal(0)
    loans_30_plus_days_late: int = 0


# ---------- calendar ----------


def next_business_day(day: date) -> date:
    day += timedelta(days=1)
    while day.weekday() >= 5:  # 5 = Saturday, 6 = Sunday
        day += timedelta(days=1)
    return day


def first_business_day(start: date) -> date:
    return start if start.weekday() < 5 else next_business_day(start)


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


# ---------- money ----------


def make_payment(seed: int, loan: dict, today: date) -> dict:
    """Today's payment row for the loan's next installment."""
    due = loan["next_due_date"]
    installment_number = months_between(loan["first_payment_date"], due) + 1
    interest, principal = split_payment(
        loan["current_balance"],
        loan["interest_rate"],
        loan["monthly_payment"],
        is_final=installment_number >= loan["term_months"],
    )
    escrow = loan["escrow_monthly"] or Decimal(0)
    days_late = (today - due).days
    late_fee = (
        to_cents(loan["monthly_payment"] * LATE_FEE_RATE)
        if days_late > LATE_FEE_AFTER_DAYS
        else Decimal(0)
    )
    rng = rng_for(seed, "payment", loan["loan_id"], due)
    return {
        "loan_id": loan["loan_id"],
        "external_ref": f"TXN-{rng.getrandbits(48):012x}",
        "due_date": due,
        "payment_date": today,
        "payment_method": rng.choices(list(PAYMENT_METHODS), list(PAYMENT_METHODS.values()))[0],
        "amount": interest + principal + escrow + late_fee,
        "principal_amount": principal,
        "interest_amount": interest,
        "escrow_amount": escrow,
        "late_fee_amount": late_fee,
        "created_at": at_nine_am(today),
    }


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
           l.first_payment_date, l.next_due_date, b.credit_score,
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
    conn: psycopg.Connection, day: date, seed: int = settings.SEED, start_date=settings.START_DATE
) -> DaySummary:
    """Simulate `day` in one transaction. Days must be run in order, each exactly once."""
    expected = expected_next_day(conn, start_date)
    if day != expected:
        raise RuntimeError(f"The next day to simulate is {expected}, not {day}.")

    summary = DaySummary(day)
    now = at_nine_am(day)
    with conn.transaction():
        loans = conn.cursor(row_factory=dict_row).execute(ACTIVE_LOANS).fetchall()
        payments, loan_updates, escrow_updates = [], [], []

        for loan in loans:
            payer = payer_type(seed, loan["loan_id"], loan["credit_score"])
            planned = planned_payment_date(seed, loan["loan_id"], loan["next_due_date"], payer)
            if planned is None or planned > day:
                continue  # no payment from this borrower today

            payment = make_payment(seed, loan, day)
            payments.append(payment)
            summary.payments += 1
            summary.collected += payment["amount"]
            # A due date on a weekend moves to the next business day, like at real lenders.
            summary.late_payments += day > first_business_day(loan["next_due_date"])
            summary.late_fees += payment["late_fee_amount"] > 0

            # Update the loan in memory too, so today's delinquency row sees the payment.
            loan["current_balance"] -= payment["principal_amount"]
            if loan["current_balance"] == 0:
                status, closed, loan["next_due_date"] = "paid_off", day, None
                summary.paid_off += 1
            else:
                status, closed = "active", None
                loan["next_due_date"] = add_months(loan["next_due_date"], 1)
            loan_updates.append(
                (
                    loan["current_balance"],
                    loan["next_due_date"],
                    status,
                    closed,
                    now,
                    loan["loan_id"],
                )
            )
            if loan["escrow_account_id"]:
                escrow_updates.append((payment["escrow_amount"], now, loan["escrow_account_id"]))

        delinquency = [delinquency_row(loan, day) for loan in loans if loan["next_due_date"]]
        summary.loans_30_plus_days_late = sum(row["days_past_due"] >= 30 for row in delinquency)

        insert_rows(conn, "payments", payments)
        with conn.cursor() as cur:
            cur.executemany(
                "update lending.loans set current_balance = %s, next_due_date = %s, status = %s,"
                " closed_date = %s, updated_at = %s where loan_id = %s",
                loan_updates,
            )
            cur.executemany(
                "update lending.escrow_accounts set balance = balance + %s, updated_at = %s"
                " where escrow_account_id = %s",
                escrow_updates,
            )
        insert_rows(conn, "loan_delinquency_daily", delinquency)
    return summary


def run_days(
    conn: psycopg.Connection, n_days: int, seed: int = settings.SEED, start_date=settings.START_DATE
) -> list[DaySummary]:
    """Simulate the next `n_days` business days after the last one already simulated."""
    summaries = []
    for _ in range(n_days):
        day = expected_next_day(conn, start_date)
        summaries.append(run_day(conn, day, seed, start_date))
    return summaries


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=1, help="how many business days to run")
    parser.add_argument("--seed", type=int, default=settings.SEED)
    args = parser.parse_args(argv)

    print(f"{'day':<12}{'payments':>9}{'late':>6}{'fees':>6}{'paid off':>9}{'30+ late':>9}")
    with connect(autocommit=True) as conn:
        for s in run_days(conn, args.days, args.seed):
            print(
                f"{s.day!s:<12}{s.payments:>9}{s.late_payments:>6}{s.late_fees:>6}"
                f"{s.paid_off:>9}{s.loans_30_plus_days_late:>9}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
