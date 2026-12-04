"""Copy MongoDB borrower activity events into the lakehouse table bronze.borrower_events.

Run:  make bronze-mongo day=2026-01-05

Events have different shapes (a call has a reason and a duration, an email has a subject...).
Bronze stores them with:
- shared columns that every event has: event_id, event_type, borrower_id, loan_id, occurred_at
- payload: every other field, kept as JSON text

This is "schema-on-read": bronze never breaks when a new field or a new event type appears,
because anything extra just goes into payload. Silver unpacks payload into typed columns later.

Copy rule: events are only ever added, so each load takes the events that happened on the
load day (occurred_at) and replaces that day's partition (safe to re-run).
"""

import json
import sys
import warnings
from datetime import UTC, date, datetime, time, timedelta

import pyarrow as pa
from pyiceberg.catalog import Catalog
from pyiceberg.expressions import EqualTo
from pymongo.database import Database

from ingestion.bronze_postgres import get_or_create
from ingestion.catalog import get_catalog
from simulator.mongo import DB_NAME, EVENTS, connect_mongo

TABLE_NAME = "borrower_events"
SOURCE = f"mongodb.{DB_NAME}.{EVENTS}"
SHARED_COLUMNS = ["event_id", "event_type", "borrower_id", "loan_id", "occurred_at"]

SCHEMA = pa.schema(
    [
        ("event_id", pa.string()),
        ("event_type", pa.string()),
        ("borrower_id", pa.int64()),
        ("loan_id", pa.int64()),  # empty for events not about a loan (e.g. profile_update)
        ("occurred_at", pa.timestamp("us", tz="UTC")),
        ("payload", pa.string()),  # every other field, as JSON text
        ("_load_date", pa.date32()),
        ("_source", pa.string()),
    ]
)


def to_bronze_row(event: dict) -> dict:
    """Turn one MongoDB event (a dict) into one bronze row with the SHARED_COLUMNS + payload.

    Example event:
        {"_id": "EVT-1f65...", "event_type": "call", "borrower_id": 729, "loan_id": 729,
         "occurred_at": datetime(...), "direction": "inbound", "reason": "escrow_question",
         "duration_minutes": 7}
    """
    shared_keys = {"_id", "event_type", "borrower_id", "loan_id", "occurred_at"}
    payload = {key: value for key, value in event.items() if key not in shared_keys}
    return {
        "event_id": event["_id"],
        "event_type": event["event_type"],
        "borrower_id": event["borrower_id"],
        "loan_id": event.get("loan_id"),  # profile updates have no loan
        "occurred_at": event["occurred_at"],
        "payload": json.dumps(payload, sort_keys=True),  # same event -> same text, every time
    }


def load_day(mongo_db: Database, catalog: Catalog, day: date) -> int:
    """Replace `day`'s partition of bronze.borrower_events. Returns the number of events."""
    start = datetime.combine(day, time(0), tzinfo=UTC)
    events = mongo_db[EVENTS].find(
        {"occurred_at": {"$gte": start, "$lt": start + timedelta(days=1)}}, sort=[("_id", 1)]
    )
    rows = [to_bronze_row(event) for event in events]
    for row in rows:
        row["_load_date"] = day
        row["_source"] = SOURCE

    table = get_or_create(catalog, TABLE_NAME, SCHEMA)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "Delete operation did not match any records")
        table.overwrite(
            pa.Table.from_pylist(rows, schema=SCHEMA),
            overwrite_filter=EqualTo("_load_date", day.isoformat()),
        )
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    day = date.fromisoformat((argv or sys.argv[1:])[0])
    with connect_mongo() as client:
        count = load_day(client[DB_NAME], get_catalog(), day)
    print(f"bronze.{TABLE_NAME}: {count} events loaded for {day}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
