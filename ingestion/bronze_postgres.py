"""Copy the bank's Postgres tables into the lakehouse (bronze), one load day at a time.

Run:  make bronze-postgres day=2026-01-05

Each table has one of three copy rules, depending on how its rows behave:
- arrival:  rows are only ever added (payments...). Copy rows that ARRIVED on the load day
            (created_at). Any day can be re-loaded, because the source keeps every row.
- changed:  rows are updated in place (borrowers, loans...). Copy rows that CHANGED since the
            previous load (updated_at). Each changed row is a new version in bronze, so bronze
            keeps every version, even though Postgres only keeps the latest one.
- snapshot: tiny reference tables. Copy the whole table every load.

Every table is partitioned by _load_date and each load REPLACES its day's partition (safe to
re-run). One limit: for "changed" tables, Postgres has already overwritten older versions, so an
older day can't be rebuilt. Re-running one that was loaded keeps it unchanged (a no-op);
loading one that never was fails, instead of silently missing history.
"""

import sys
import warnings
from dataclasses import dataclass
from datetime import date

import psycopg
import pyarrow as pa
from pyiceberg.catalog import Catalog
from pyiceberg.exceptions import NoSuchTableError
from pyiceberg.expressions import EqualTo

from ingestion.catalog import get_catalog
from simulator.db import connect

NO_PREVIOUS_LOAD = date(1, 1, 1)  # "since the beginning of time": the first load takes everything


@dataclass(frozen=True)
class SourceTable:
    name: str  # lending.<name> in Postgres -> bronze.<name> in the lakehouse
    rule: str  # "arrival" | "changed" | "snapshot"
    order_by: str


TABLES = [
    SourceTable("loan_products", "snapshot", "product_code"),
    SourceTable("borrowers", "changed", "borrower_id"),
    SourceTable("loans", "changed", "loan_id"),
    SourceTable("escrow_accounts", "changed", "escrow_account_id"),
    SourceTable("payments", "arrival", "payment_id"),
    SourceTable("escrow_disbursements", "arrival", "disbursement_id"),
    SourceTable("loan_delinquency_daily", "arrival", "loan_id, as_of_date"),
]
SPECS = {t.name: t for t in TABLES}

WHERE = {
    # By ARRIVAL date, not payment date: a payment paid Monday but recorded Wednesday is only
    # in the database from Wednesday, so Wednesday's load is the only one that can pick it up.
    # Written as a time range on the bare column (midnight to midnight, UTC), not as
    # "(created_at at time zone 'UTC')::date = day": same rows, but only this form can use the
    # index on created_at (migration 0006, docs/performance.md).
    "arrival": """
        where created_at >= %(day)s::timestamp at time zone 'UTC'
          and created_at < (%(day)s::date + 1)::timestamp at time zone 'UTC'
    """,
    # Rows that changed after the previous load and up to this load's day.
    # %(since)s = the previous load's day (NO_PREVIOUS_LOAD on the first load), %(day)s = this day.
    "changed": """
        where (updated_at at time zone 'UTC')::date > %(since)s
          and (updated_at at time zone 'UTC')::date <= %(day)s
    """,
    "snapshot": "",
}


# ---------- Postgres types -> Arrow/Iceberg types ----------


def arrow_type(data_type: str, precision: int | None, scale: int | None) -> pa.DataType:
    """Map a Postgres column type to the matching Arrow type (Iceberg stores it the same way)."""
    match data_type:
        case "bigint":
            return pa.int64()
        case "integer":
            return pa.int32()
        case "smallint":
            return pa.int16()
        case "boolean":
            return pa.bool_()
        case "date":
            return pa.date32()
        case "numeric":
            return pa.decimal128(precision, scale)
        case "timestamp with time zone":
            return pa.timestamp("us", tz="UTC")
        case "text" | "character" | "character varying":
            return pa.string()
    raise ValueError(f"no Arrow type for Postgres type {data_type!r}: add it to arrow_type()")


def bronze_schema(pg: psycopg.Connection, table: str) -> pa.Schema:
    """The source table's columns (read from Postgres itself) + bronze bookkeeping columns."""
    columns = pg.execute(
        """
        select column_name, data_type, numeric_precision, numeric_scale
        from information_schema.columns
        where table_schema = 'lending' and table_name = %s
        order by ordinal_position
        """,
        (table,),
    ).fetchall()
    fields = [(name, arrow_type(kind, p, s)) for name, kind, p, s in columns]
    return pa.schema([*fields, ("_load_date", pa.date32()), ("_source", pa.string())])


# ---------- one table, one day ----------


def get_or_create(catalog: Catalog, name: str, schema: pa.Schema):
    catalog.create_namespace_if_not_exists("bronze")
    try:
        return catalog.load_table(f"bronze.{name}")
    except NoSuchTableError:
        table = catalog.create_table(f"bronze.{name}", schema=schema)
        with table.update_spec() as spec:
            spec.add_identity("_load_date")  # one section (partition) per load day
        return table


def load_dates(table) -> list[date]:
    rows = table.scan(selected_fields=("_load_date",)).to_arrow()
    return sorted(set(rows.column("_load_date").to_pylist()))


def previous_load(table, day: date) -> date:
    earlier = [d for d in load_dates(table) if d < day]
    return earlier[-1] if earlier else NO_PREVIOUS_LOAD


def load_table(pg: psycopg.Connection, catalog: Catalog, spec: SourceTable, day: date) -> int:
    """Replace `day`'s partition of bronze.<table>. Returns the number of rows loaded."""
    schema = bronze_schema(pg, spec.name)
    table = get_or_create(catalog, spec.name, schema)

    dates = load_dates(table)
    if spec.rule == "changed" and any(d > day for d in dates):
        # Postgres has already overwritten the versions from that day, so re-loading it would
        # lose them. If the day was loaded back then, keep it exactly as it is (a safe no-op,
        # e.g. when an Airflow run is cleared); if it never was, that history is gone: fail.
        if day in dates:
            return len(table.scan(row_filter=EqualTo("_load_date", day.isoformat())).to_arrow())
        raise RuntimeError(
            f"bronze.{spec.name}: {day} was never loaded and is older than the newest load. "
            "Postgres has already overwritten the versions from that day."
        )

    source_columns = [n for n in schema.names if not n.startswith("_")]
    query = (
        f"select {', '.join(source_columns)} from lending.{spec.name} "
        f"{WHERE[spec.rule]} order by {spec.order_by}"
    )
    rows = pg.execute(query, {"day": day, "since": previous_load(table, day)}).fetchall()
    data = {name: [row[i] for row in rows] for i, name in enumerate(source_columns)}
    data["_load_date"] = [day] * len(rows)
    data["_source"] = [f"postgres.lending.{spec.name}"] * len(rows)

    with warnings.catch_warnings():
        # The first load of a day has no old rows to replace; PyIceberg warns about that.
        warnings.filterwarnings("ignore", "Delete operation did not match any records")
        table.overwrite(
            pa.table(data, schema=schema), overwrite_filter=EqualTo("_load_date", day.isoformat())
        )
    return len(rows)


def load_day(
    pg: psycopg.Connection, catalog: Catalog, day: date, tables: list[SourceTable] = TABLES
) -> dict[str, int]:
    """Load every table for `day`. Returns {table: rows loaded}."""
    return {spec.name: load_table(pg, catalog, spec, day) for spec in tables}


def main(argv: list[str] | None = None) -> int:
    day = date.fromisoformat((argv or sys.argv[1:])[0])
    with connect() as pg:
        counts = load_day(pg, get_catalog(), day)
    for name, count in counts.items():
        print(f"bronze.{name:<24} {count:>6} rows for {day}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
