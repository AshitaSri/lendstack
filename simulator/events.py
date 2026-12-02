"""Borrower activity events, written to MongoDB (database `lendstack`, collection
`borrower_events`). Run automatically by `make sim-run`, after each business day.

Each business day:
- portal_login:   a borrower with an active loan logs in to the website (2 % a day)
- email:          the bank sends a payment_reminder 5 days before a due date, and a
                  late_notice when a loan reaches 15, 30 and 60 days past due (about half opened)
- call, inbound:  the borrower calls the bank: 0.2 % a day if up to date, 4 % if behind,
                  with reasons that fit (hardship and payment plans when behind)
- call, outbound: the collections team calls borrowers 10+ days past due (15 % a day)
- profile_update: a borrower changed their address today

Each kind has its own fields: that is why this lives in a document database.
Events never contain names, emails or phone numbers: only IDs.
Writing a day again replaces that day's events with identical ones (idempotent).
"""

import argparse
import sys
from datetime import UTC, date, datetime, time, timedelta

import psycopg
from pymongo.database import Database

from simulator.fake_data import at_nine_am, rng_for
from simulator.mongo import DB_NAME, EVENTS, connect_mongo

LOGIN_CHANCE = 0.02
INBOUND_CALL_CHANCE = {"current": 0.002, "behind": 0.04}
OUTBOUND_CALL_CHANCE = 0.15
OUTBOUND_AFTER_DAYS_PAST_DUE = 10
REMINDER_DAYS_BEFORE_DUE = 5
LATE_NOTICE_AT_DAYS = (15, 30, 60)  # after the 15-day grace period, like real lenders
EMAIL_OPEN_CHANCE = 0.5

INBOUND_REASONS = {
    "current": ["payoff_quote", "escrow_question", "autopay_setup", "general_question"],
    "behind": ["hardship", "payment_plan", "late_fee_question", "general_question"],
}
OUTBOUND_OUTCOMES = ["no_answer", "left_voicemail", "promise_to_pay", "refused_to_pay"]
DEVICES = {"phone": 60, "desktop": 30, "tablet": 10}

LOANS_TODAY = """
    select l.loan_id, l.borrower_id, l.next_due_date, coalesce(d.days_past_due, 0)
    from lending.loans l
    left join lending.loan_delinquency_daily d on d.loan_id = l.loan_id and d.as_of_date = %s
    where l.status = 'active'
    order by l.loan_id
"""
MOVED_TODAY = """
    select borrower_id from lending.borrowers
    where updated_at = %s and updated_at > created_at
    order by borrower_id
"""


# ---------- dates ----------


def previous_business_day(day: date) -> date:
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def reminder_day(due: date) -> date:
    """The business day the reminder goes out: 5 days before the due date, or the business
    day before that if it falls on a weekend."""
    day = due - timedelta(days=REMINDER_DAYS_BEFORE_DUE)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def crossed_today(day: date, days_past_due: int) -> list[int]:
    """Late-notice thresholds reached since the previous business day (weekends included)."""
    gap = (day - previous_business_day(day)).days
    return [t for t in LATE_NOTICE_AT_DAYS if days_past_due - gap < t <= days_past_due]


# ---------- building events (pure functions: no database needed) ----------


def new_event(seed: int, day: date, event_type: str, borrower_id: int, loan_id, n: int = 0):
    """The fields every event has. The id and time come from the seed (repeatable)."""
    rng = rng_for(seed, "event", event_type, borrower_id, day, n)
    start = datetime.combine(day, time(8), tzinfo=UTC)  # business hours from 08:00 UTC
    return rng, {
        "_id": f"EVT-{rng.getrandbits(48):012x}",
        "event_type": event_type,
        "borrower_id": borrower_id,
        "loan_id": loan_id,
        "occurred_at": start + timedelta(minutes=rng.randint(0, 600)),
    }


def day_events(seed: int, day: date, loans: list[tuple], movers: list[int]) -> list[dict]:
    """All events for `day`. loans = (loan_id, borrower_id, next_due_date, days_past_due)."""
    events = []
    for loan_id, borrower_id, next_due, days_past_due in loans:
        status = "behind" if days_past_due > 0 else "current"
        roll = rng_for(seed, "activity", loan_id, day)

        if roll.random() < LOGIN_CHANCE:
            rng, event = new_event(seed, day, "portal_login", borrower_id, loan_id)
            device = rng.choices(list(DEVICES), list(DEVICES.values()))[0]
            events.append(event | {"device": device, "session_minutes": rng.randint(1, 25)})

        if reminder_day(next_due) == day:
            rng, event = new_event(seed, day, "email", borrower_id, loan_id)
            events.append(
                event
                | {
                    "template": "payment_reminder",
                    "subject": f"Your payment is due on {next_due:%B %d}",
                    "opened": rng.random() < EMAIL_OPEN_CHANCE,
                }
            )
        for threshold in crossed_today(day, days_past_due):
            rng, event = new_event(seed, day, "email", borrower_id, loan_id, n=threshold)
            events.append(
                event
                | {
                    "template": "late_notice",
                    "subject": f"Your payment is {threshold} days past due",
                    "days_past_due": threshold,
                    "opened": rng.random() < EMAIL_OPEN_CHANCE,
                }
            )

        if roll.random() < INBOUND_CALL_CHANCE[status]:
            rng, event = new_event(seed, day, "call", borrower_id, loan_id)
            events.append(
                event
                | {
                    "direction": "inbound",
                    "reason": rng.choice(INBOUND_REASONS[status]),
                    "duration_minutes": rng.randint(2, 30),
                }
            )
        if days_past_due >= OUTBOUND_AFTER_DAYS_PAST_DUE and roll.random() < OUTBOUND_CALL_CHANCE:
            rng, event = new_event(seed, day, "call", borrower_id, loan_id, n=1)
            outcome = rng.choice(OUTBOUND_OUTCOMES)
            events.append(
                event
                | {
                    "direction": "outbound",
                    "reason": "collections",
                    "outcome": outcome,
                    "duration_minutes": 0 if outcome == "no_answer" else rng.randint(1, 15),
                    "days_past_due": days_past_due,
                }
            )

    for borrower_id in movers:
        _, event = new_event(seed, day, "profile_update", borrower_id, None)
        events.append(event | {"fields_changed": ["address_line1", "city", "state", "postal_code"]})
    return events


# ---------- reading the day from Postgres, writing to MongoDB ----------


def write_events(pg: psycopg.Connection, mongo_db: Database, day: date, seed: int) -> int:
    """Replace `day`'s events with freshly built ones. Returns how many were written."""
    loans = pg.execute(LOANS_TODAY, (day,)).fetchall()
    movers = [b for (b,) in pg.execute(MOVED_TODAY, (at_nine_am(day),))]
    events = day_events(seed, day, loans, movers)

    collection = mongo_db[EVENTS]
    collection.create_index("occurred_at")
    start = datetime.combine(day, time(0), tzinfo=UTC)
    collection.delete_many({"occurred_at": {"$gte": start, "$lt": start + timedelta(days=1)}})
    if events:
        collection.insert_many(events)
    return len(events)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Borrower activity events in MongoDB")
    parser.add_argument("--reset", action="store_true", help="delete all events")
    args = parser.parse_args(argv)
    if args.reset:
        with connect_mongo(serverSelectionTimeoutMS=3000) as client:
            client[DB_NAME][EVENTS].drop()
        print("Deleted all borrower events.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
