"""Borrower activity events in MongoDB."""

from datetime import date

import pytest

from simulator.business_day import run_days
from simulator.events import EVENTS, crossed_today, day_events, reminder_day, write_events
from simulator.loan_book import build_loan_book, load_loan_book

START = date(2026, 1, 1)
SEED = 42
DAYS = 30

# ---------- rules (no database needed) ----------


def test_reminder_goes_out_five_days_before_or_the_business_day_before_that():
    assert reminder_day(date(2026, 2, 1)) == date(2026, 1, 27)  # 5 days before = a Tuesday
    assert reminder_day(date(2026, 2, 6)) == date(2026, 1, 30)  # 5 days before = Sunday -> Fri


def test_late_notices_are_not_lost_over_a_weekend():
    # Monday: 16 days late. On Friday it was 13. The 15-day notice must still go out on Monday.
    assert crossed_today(date(2026, 2, 9), days_past_due=16) == [15]
    assert crossed_today(date(2026, 2, 10), days_past_due=17) == []


def test_borrowers_who_are_behind_call_far_more_often():
    days = [date(2026, 1, 5 + i) for i in range(5)]
    loans_current = [(i, i, date(2026, 6, 1), 0) for i in range(2000)]
    loans_behind = [(i, i, date(2025, 12, 1), 20) for i in range(2000)]

    def inbound(loans):
        return sum(
            e["event_type"] == "call" and e["direction"] == "inbound"
            for d in days
            for e in day_events(SEED, d, loans, [])
        )

    assert inbound(loans_behind) > 5 * inbound(loans_current)


def test_each_kind_of_event_has_its_own_fields_and_no_pii():
    loans = [(i, i, date(2026, 1, 15), 12) for i in range(3000)]
    events = day_events(SEED, date(2026, 1, 12), loans, movers=[7])  # Jan 15 - 5 = Sat -> Fri 9
    events += day_events(SEED, date(2026, 1, 9), loans, movers=[])
    by_type = {}
    for e in events:
        by_type.setdefault(e["event_type"], set()).update(e)
    common = {"_id", "event_type", "borrower_id", "loan_id", "occurred_at"}
    assert by_type["portal_login"] - common == {"device", "session_minutes"}
    assert {"template", "subject", "opened"} <= by_type["email"] - common
    assert {"direction", "reason", "duration_minutes"} <= by_type["call"] - common
    assert by_type["profile_update"] - common == {"fields_changed"}
    all_fields = set().union(*by_type.values())
    assert not {"first_name", "last_name", "email", "phone", "ssn"} & all_fields


# ---------- written to MongoDB by the daily run ----------


@pytest.fixture
def bank(db, mongo_db):
    load_loan_book(db, build_loan_book(seed=SEED, start_date=START, n_loans=300))
    summaries = run_days(db, DAYS, SEED, START, messy=True, mongo_db=mongo_db)
    return db, mongo_db, summaries


def test_events_are_written_every_day(bank):
    _, mongo_db, summaries = bank
    assert mongo_db[EVENTS].count_documents({}) == sum(s.events for s in summaries) > 0


def test_every_event_points_at_a_real_borrower_and_loan(bank):
    pg, mongo_db, _ = bank
    borrowers = {b for (b,) in pg.execute("select borrower_id from lending.borrowers")}
    loans = {lid for (lid,) in pg.execute("select loan_id from lending.loans")}
    for event in mongo_db[EVENTS].find():
        assert event["borrower_id"] in borrowers
        assert event["loan_id"] is None or event["loan_id"] in loans


def test_every_address_change_has_a_profile_update_event(bank):
    pg, mongo_db, _ = bank
    moved = {
        str(b)
        for (b,) in pg.execute(
            "select record_key from sim_truth.injected_events where kind = 'address_change'"
        )
    }
    updates = {
        str(e["borrower_id"]) for e in mongo_db[EVENTS].find({"event_type": "profile_update"})
    }
    assert moved and updates == moved


def test_writing_a_day_again_changes_nothing(bank):
    pg, mongo_db, summaries = bank
    before = sorted(mongo_db[EVENTS].find(), key=lambda e: e["_id"])
    write_events(pg, mongo_db, summaries[-1].day, SEED)
    write_events(pg, mongo_db, summaries[-1].day, SEED)
    assert sorted(mongo_db[EVENTS].find(), key=lambda e: e["_id"]) == before
