"""Invent fake borrowers, loans and escrow accounts: random-looking but repeatable.

Every function takes `rng` (a seeded random.Random) and/or `fake` (a seeded Faker), never the
global random module, so the same seed always produces the same rows.

Rows are plain dicts whose keys match the lending.* table columns, so they can be inserted as-is.
"""

import random
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from faker import Faker

from simulator.amortization import monthly_payment, to_cents


def rng_for(seed: int, *parts: object) -> random.Random:
    """A random generator for one specific thing, e.g. rng_for(42, "day", date(2026, 1, 5)).

    Same seed + same parts -> same numbers, so each business day gets its own repeatable stream.
    """
    return random.Random(":".join(str(p) for p in (seed, *parts)))


def faker_for(rng: random.Random) -> Faker:
    """A Faker (fake names, addresses...) seeded from `rng`, so it is repeatable too."""
    fake = Faker("en_US")
    fake.seed_instance(rng.getrandbits(64))
    return fake


@dataclass(frozen=True)
class Product:
    term_months: int
    base_rate: Decimal  # yearly rate for a borrower with a 720 credit score
    weight: int  # how often it is sold, relative to the others
    has_escrow: bool


# Must match simulator/migrations/0002_seed_loan_products.sql (a test checks this).
PRODUCTS = {
    "MORTGAGE_30Y_FIXED": Product(360, Decimal("0.0650"), 45, True),
    "MORTGAGE_15Y_FIXED": Product(180, Decimal("0.0575"), 15, True),
    "MORTGAGE_5_1_ARM": Product(360, Decimal("0.0600"), 10, True),
    "AUTO_60M": Product(60, Decimal("0.0700"), 15, False),
    "PERSONAL_36M": Product(36, Decimal("0.1100"), 15, False),
}

EIGHTH_OF_A_PERCENT = Decimal("0.00125")  # lenders quote rates in steps of 1/8 %
ESCROW_CUSHION_MONTHS = 2  # lenders keep ~2 extra months in escrow as a safety buffer


def at_nine_am(day: date) -> datetime:
    """Simulated clock: things 'happen' at 09:00 UTC on their business day."""
    return datetime.combine(day, time(9), tzinfo=UTC)


def add_months(day: date, months: int) -> date:
    """The first of the month, `months` months after `day`'s month (e.g. Jan 15 + 2 -> Mar 1)."""
    month_index = day.year * 12 + day.month - 1 + months
    return date(month_index // 12, month_index % 12 + 1, 1)


def first_of_month_after_next(day: date) -> date:
    """First payment date: e.g. a loan made on Jan 15 is first due on Mar 1."""
    return add_months(day, 2)


def make_borrower(rng: random.Random, fake: Faker, borrower_id: int, as_of: date) -> dict:
    """One fake borrower, as of a given date (age is computed from it, not from 'today')."""
    age_days = rng.randint(21 * 365, 75 * 365)
    income = Decimal(round(rng.lognormvariate(11.2, 0.5), -2))  # median ~ $73k
    now = at_nine_am(as_of)
    return {
        "borrower_id": borrower_id,
        "first_name": fake.first_name(),
        "last_name": fake.last_name(),
        "date_of_birth": as_of - timedelta(days=age_days),
        "ssn": fake.ssn(),
        "email": fake.safe_email(),  # example.com/.org/.net only: never a real inbox
        "phone": fake.numerify("###-555-01##"),  # 555-01xx numbers are reserved as fictional
        "address_line1": fake.street_address(),
        "city": fake.city(),
        "state": fake.state_abbr(include_territories=False),
        "postal_code": fake.zipcode(),
        "annual_income": min(max(income, Decimal(18_000)), Decimal(750_000)),
        "credit_score": min(max(round(rng.gauss(700, 60)), 300), 850),
        "created_at": now,
        "updated_at": now,
    }


def pick_product(rng: random.Random) -> str:
    codes = list(PRODUCTS)
    return rng.choices(codes, weights=[PRODUCTS[c].weight for c in codes])[0]


def loan_amount(rng: random.Random, product_code: str, income: Decimal) -> Decimal:
    if PRODUCTS[product_code].has_escrow:  # mortgage: 2.5x to 4.5x yearly income
        amount = income * Decimal(str(round(rng.uniform(2.5, 4.5), 2)))
        # Round to whole thousands (round(amount, -3) gives "4.69E+5": right value, ugly form).
        amount = (amount / 1000).quantize(Decimal(1)) * 1000
        return min(max(amount, Decimal(60_000)), Decimal(1_500_000))
    if product_code == "AUTO_60M":
        return Decimal(rng.randrange(12_000, 60_000, 500))
    return Decimal(rng.randrange(3_000, 35_000, 500))


def interest_rate(rng: random.Random, product_code: str, credit_score: int) -> Decimal:
    """Base rate + 0.01 % per point below a 720 score (or minus, above it) + small noise."""
    rate = PRODUCTS[product_code].base_rate
    rate += Decimal(720 - credit_score) * Decimal("0.0001")
    rate += Decimal(str(round(rng.uniform(-0.002, 0.002), 4)))
    rate = (rate / EIGHTH_OF_A_PERCENT).quantize(Decimal(1)) * EIGHTH_OF_A_PERCENT
    return max(rate, Decimal("0.0200"))


def make_loan(
    rng: random.Random,
    loan_id: int,
    borrower: dict,
    origination_date: date,
    product_code: str | None = None,
) -> dict:
    """A new loan for `borrower`, as it looks on the day it is made (random product if None)."""
    code = product_code or pick_product(rng)
    principal = loan_amount(rng, code, borrower["annual_income"])
    rate = interest_rate(rng, code, borrower["credit_score"])
    term = PRODUCTS[code].term_months
    now = at_nine_am(origination_date)
    return {
        "loan_id": loan_id,
        "loan_number": f"LN-{loan_id:08d}",
        "borrower_id": borrower["borrower_id"],
        "product_code": code,
        "principal_amount": principal,
        "interest_rate": rate,
        "term_months": term,
        "origination_date": origination_date,
        "first_payment_date": first_of_month_after_next(origination_date),
        "monthly_payment": monthly_payment(principal, rate, term),
        "current_balance": principal,
        "status": "active",
        "closed_date": None,
        "next_due_date": first_of_month_after_next(origination_date),
        "created_at": now,
        "updated_at": now,
    }


def make_escrow_account(rng: random.Random, escrow_account_id: int, loan: dict) -> dict:
    """Monthly escrow = (property tax ~1.1 % + insurance ~0.35 % of home value) / 12."""
    home_value = loan["principal_amount"] / Decimal("0.8")  # assume a 20 % down payment
    yearly_rate = Decimal(str(round(rng.uniform(0.008, 0.022), 4)))  # tax + insurance together
    monthly = to_cents(home_value * yearly_rate / 12)
    return {
        "escrow_account_id": escrow_account_id,
        "loan_id": loan["loan_id"],
        "monthly_amount": monthly,
        "balance": monthly * ESCROW_CUSHION_MONTHS,  # cushion collected when the loan closes
        "created_at": loan["created_at"],
        "updated_at": loan["created_at"],
    }
