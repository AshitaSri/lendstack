"""Copy one day of payments from Postgres into the lakehouse table bronze.payments.

Run:  make bronze-payments day=2026-01-05

Two ideas:
- Sections by day (partitioning): bronze.payments is split into one section per load day,
  labelled by the column _load_date.
- Safe to re-run (idempotent): loading a day REPLACES that day's section. Loading Jan 5 twice
  gives the same rows as loading it once, and other days are never touched.

Bronze copies rows as they are: duplicates and other mess stay (silver cleans them later).
"""

import sys
import warnings
from datetime import date

import psycopg
import pyarrow as pa
from pyiceberg.catalog import Catalog
from pyiceberg.exceptions import NoSuchTableError
from pyiceberg.expressions import EqualTo

from ingestion.catalog import get_catalog
from simulator.db import connect

TABLE = "bronze.payments"
SOURCE = "postgres.lending.payments"

MONEY = pa.decimal128(12, 2)
SCHEMA = pa.schema(
    [
        ("payment_id", pa.int64()),
        ("loan_id", pa.int64()),
        ("external_ref", pa.string()),
        ("due_date", pa.date32()),
        ("payment_date", pa.date32()),
        ("payment_method", pa.string()),
        ("amount", MONEY),
        ("principal_amount", MONEY),
        ("interest_amount", MONEY),
        ("escrow_amount", MONEY),
        ("late_fee_amount", MONEY),
        ("created_at", pa.timestamp("us", tz="UTC")),
        # bronze bookkeeping columns (start with _ so they never clash with source columns)
        ("_load_date", pa.date32()),  # which day's load brought this row in (the section label)
        ("_source", pa.string()),  # where the row came from
    ]
)
SOURCE_COLUMNS = [name for name in SCHEMA.names if not name.startswith("_")]

# Which payments belong to one day's load. %(day)s is the day being loaded (a date).
PAYMENTS_FOR_DAY = f"""
    select {", ".join(SOURCE_COLUMNS)}
    from lending.payments
    -- By ARRIVAL date, not payment date: a payment paid Monday but recorded Wednesday is only
    -- in the database from Wednesday, so Wednesday's load is the only one that can pick it up.
    where (created_at at time zone 'UTC')::date = %(day)s
    order by payment_id
"""


def read_day(pg: psycopg.Connection, day: date) -> pa.Table:
    """The day's payments as an Arrow table (in memory, column by column), plus bronze columns."""
    rows = pg.execute(PAYMENTS_FOR_DAY, {"day": day}).fetchall()
    columns = {name: [row[i] for row in rows] for i, name in enumerate(SOURCE_COLUMNS)}
    columns["_load_date"] = [day] * len(rows)
    columns["_source"] = [SOURCE] * len(rows)
    return pa.table(columns, schema=SCHEMA)


def get_or_create_table(catalog: Catalog):
    catalog.create_namespace_if_not_exists("bronze")
    try:
        return catalog.load_table(TABLE)
    except NoSuchTableError:
        table = catalog.create_table(TABLE, schema=SCHEMA)
        with table.update_spec() as spec:
            spec.add_identity("_load_date")  # one section (partition) per load day
        return table


def load_day(pg: psycopg.Connection, catalog: Catalog, day: date) -> int:
    """Replace `day`'s section of bronze.payments with the day's payments. Returns row count."""
    rows = read_day(pg, day)
    table = get_or_create_table(catalog)
    with warnings.catch_warnings():
        # The first load of a day has no old rows to replace; PyIceberg warns about that.
        warnings.filterwarnings("ignore", "Delete operation did not match any records")
        table.overwrite(rows, overwrite_filter=EqualTo("_load_date", day.isoformat()))
    return rows.num_rows


def main(argv: list[str] | None = None) -> int:
    day = date.fromisoformat((argv or sys.argv[1:])[0])
    with connect() as pg:
        count = load_day(pg, get_catalog(), day)
    print(f"{TABLE}: {count} payments loaded for {day}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
