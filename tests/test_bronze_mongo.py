"""bronze.borrower_events: events of different shapes stored as shared columns + JSON payload."""

import json
from datetime import UTC, date, datetime

import pytest
from pyiceberg.expressions import EqualTo

from ingestion.bronze_mongo import SCHEMA, TABLE_NAME, load_day, to_bronze_row
from simulator.business_day import run_days
from simulator.loan_book import build_loan_book, load_loan_book
from simulator.mongo import EVENTS

START = date(2026, 1, 1)
SEED = 42
DAYS = 8

CALL = {
    "_id": "EVT-1",
    "event_type": "call",
    "borrower_id": 729,
    "loan_id": 729,
    "occurred_at": datetime(2026, 1, 5, 15, 20, tzinfo=UTC),
    "direction": "inbound",
    "reason": "escrow_question",
    "duration_minutes": 7,
}


# ---------- your function: one event -> one bronze row ----------


def test_shared_fields_become_columns():
    row = to_bronze_row(CALL)
    assert row["event_id"] == "EVT-1"
    assert row["event_type"] == "call"
    assert (row["borrower_id"], row["loan_id"]) == (729, 729)
    assert row["occurred_at"] == CALL["occurred_at"]


def test_type_specific_fields_go_into_the_payload():
    payload = json.loads(to_bronze_row(CALL)["payload"])
    assert payload == {"direction": "inbound", "reason": "escrow_question", "duration_minutes": 7}


def test_nothing_is_lost_or_duplicated():
    row = to_bronze_row(CALL)
    rebuilt = {"_id": row["event_id"], **{k: row[k] for k in SCHEMA.names[1:5]}}
    rebuilt |= json.loads(row["payload"])
    assert rebuilt == CALL


def test_an_event_without_a_loan_has_an_empty_loan_id():
    profile = {k: CALL[k] for k in ["_id", "event_type", "borrower_id", "occurred_at"]}
    profile |= {"event_type": "profile_update", "fields_changed": ["city"]}
    row = to_bronze_row(profile | {"loan_id": None})
    assert row["loan_id"] is None
    assert json.loads(row["payload"]) == {"fields_changed": ["city"]}


def test_the_same_event_always_gives_the_same_payload_text():
    # Key order in a dict can differ; the JSON text must not (identical reruns).
    shuffled = dict(reversed(list(CALL.items())))
    assert to_bronze_row(shuffled)["payload"] == to_bronze_row(CALL)["payload"]


# ---------- loading days from MongoDB ----------


@pytest.fixture(scope="module")
def loaded(shared_db, shared_mongo_db, shared_catalog):
    load_loan_book(shared_db, build_loan_book(seed=SEED, start_date=START, n_loans=300))
    days = [s.day for s in run_days(shared_db, DAYS, SEED, START, mongo_db=shared_mongo_db)]
    for day in days:
        load_day(shared_mongo_db, shared_catalog, day)
    return shared_mongo_db, shared_catalog, days


def bronze(catalog, day=None) -> list[dict]:
    table = catalog.load_table(f"bronze.{TABLE_NAME}")
    scan = table.scan(row_filter=EqualTo("_load_date", day.isoformat())) if day else table.scan()
    return scan.to_arrow().to_pylist()


def test_every_event_reaches_bronze_exactly_once(loaded):
    mongo_db, catalog, _ = loaded
    in_mongo = sorted(e["_id"] for e in mongo_db[EVENTS].find({}, {"_id": 1}))
    assert in_mongo
    assert sorted(r["event_id"] for r in bronze(catalog)) == in_mongo


def test_every_event_type_fits_in_the_same_table(loaded):
    mongo_db, catalog, _ = loaded
    assert {r["event_type"] for r in bronze(catalog)} == set(
        mongo_db[EVENTS].distinct("event_type")
    )


def test_reloading_a_day_gives_identical_rows(loaded):
    mongo_db, catalog, days = loaded
    before = sorted(map(str, bronze(catalog, days[2])))
    load_day(mongo_db, catalog, days[2])
    assert sorted(map(str, bronze(catalog, days[2]))) == before


def test_a_brand_new_field_does_not_break_bronze(loaded):
    # Schema drift: the website team starts sending app_version on logins. Bronze must cope.
    mongo_db, catalog, days = loaded
    day = days[-1]
    new = CALL | {
        "_id": "EVT-NEW",
        "event_type": "portal_login",
        "occurred_at": datetime.combine(day, datetime.min.time(), tzinfo=UTC).replace(hour=12),
        "app_version": "4.2.0",
    }
    mongo_db[EVENTS].insert_one(new)
    try:
        load_day(mongo_db, catalog, day)
        (row,) = [r for r in bronze(catalog, day) if r["event_id"] == "EVT-NEW"]
        assert json.loads(row["payload"])["app_version"] == "4.2.0"
        assert (
            catalog.load_table(f"bronze.{TABLE_NAME}").schema().column_names[:6] == SCHEMA.names[:6]
        )
    finally:
        mongo_db[EVENTS].delete_one({"_id": "EVT-NEW"})
        load_day(mongo_db, catalog, day)
