"""Deliberate, realistic mistakes (and address changes): test material for data quality.

Every decision is seeded (repeatable), and every one is written to the answer key,
sim_truth.injected_events, so later checks can be scored: "found 37 of 37 duplicates".

- duplicate_payment (0.5 % of payments): the same payment row is written twice, as an
  integration bug would. The loan balance only goes down once.
- late_arriving_payment (3 % of payments): paid 1-3 business days ago, but only reaches the
  database today, so payment_date is earlier than created_at.
- missing_email / missing_phone (2 % each): a new borrower saved without it.
- address_change (~1 % of borrowers a month): a borrower moves. Normal business, not a
  mistake, but logged so the address history (SCD2) can be checked later.
"""

from datetime import date

from psycopg.types.json import Jsonb

from simulator.fake_data import at_nine_am, faker_for, rng_for

DUPLICATE_PAYMENT_CHANCE = 0.005
LATE_ARRIVAL_CHANCE = 0.03
LATE_ARRIVAL_DELAY = (1, 3)  # business days
MISSING_CONTACT_CHANCE = 0.02  # per field (email, phone), for new borrowers
ADDRESS_CHANGE_CHANCE = 0.0005  # per borrower per business day: about 1 % a month


def arrival_delay(seed: int, loan_id: int, due: date) -> int:
    """How many business days late this payment reaches the database (0 = on time)."""
    rng = rng_for(seed, "late-arrival", loan_id, due)
    return rng.randint(*LATE_ARRIVAL_DELAY) if rng.random() < LATE_ARRIVAL_CHANCE else 0


def is_duplicated(seed: int, external_ref: str) -> bool:
    return rng_for(seed, "duplicate", external_ref).random() < DUPLICATE_PAYMENT_CHANCE


def drop_contact_info(seed: int, borrower: dict) -> list[str]:
    """Blank out email and/or phone on a new borrower. Returns the fields that were dropped."""
    rng = rng_for(seed, "missing-contact", borrower["borrower_id"])
    dropped = [field for field in ("email", "phone") if rng.random() < MISSING_CONTACT_CHANCE]
    for field in dropped:
        borrower[field] = None
    return dropped


def new_address(seed: int, borrower_id: int, day: date) -> dict | None:
    """A new address if this borrower moves today, else None."""
    rng = rng_for(seed, "move", borrower_id, day)
    if rng.random() >= ADDRESS_CHANGE_CHANCE:
        return None
    fake = faker_for(rng)
    return {
        "address_line1": fake.street_address(),
        "city": fake.city(),
        "state": fake.state_abbr(include_territories=False),
        "postal_code": fake.zipcode(),
    }


def truth_row(day: date, kind: str, table: str, key: object, **details) -> dict:
    """One answer-key entry. `details` must never hold raw PII (dates, counts, field names only)."""
    return {
        "simulated_day": day,
        "kind": kind,
        "table_name": table,
        "record_key": str(key),
        "details": Jsonb({k: str(v) for k, v in details.items()}),
        "created_at": at_nine_am(day),
    }
