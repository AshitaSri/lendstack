"""Measure the three heaviest everyday queries without and with their indexes (migration 0006).

For each query, Postgres's EXPLAIN ANALYZE tells us:
- how it found the rows: "Seq Scan" (read the whole table) or "Index Scan" (jump via an index)
- pages read: how many 8 kB blocks of table/index it touched (grows with table size)
- time in milliseconds (median of a few runs, so one slow run doesn't skew it)

"Before" is measured inside a transaction that drops the indexes and is then rolled back, so the
database is never left without them. Q3 is also measured in its old form (the WHERE the bronze
loader used before), to show that the index alone doesn't help if the query hides the column.

Run: make db-tune
"""

import json
import statistics
from dataclasses import dataclass
from datetime import date

import psycopg

from ingestion.bronze_postgres import WHERE

INDEXES = [
    "lending.payments_loan_id_payment_date_idx",
    "lending.loan_delinquency_daily_day_dpd_idx",
    "lending.loan_delinquency_daily_created_at_idx",
]

OLD_ARRIVAL_WHERE = "where (created_at at time zone 'UTC')::date = %(day)s"


@dataclass(frozen=True)
class Query:
    name: str
    who: str
    sql: str
    index: str  # the index this query should use


DAY = date(2026, 4, 15)
PARAMS = {"loan_id": 500, "day": DAY}

QUERIES = [
    Query(
        "Q1 payment history of one loan",
        "borrower portal",
        "select payment_date, amount from lending.payments"
        " where loan_id = %(loan_id)s order by payment_date desc",
        "payments_loan_id_payment_date_idx",
    ),
    Query(
        "Q2 loans 30+ days late on one day",
        "collections team",
        "select loan_id, days_past_due, amount_past_due from lending.loan_delinquency_daily"
        " where as_of_date = %(day)s and days_past_due >= 30",
        "loan_delinquency_daily_day_dpd_idx",
    ),
    Query(
        "Q3 rows that arrived on one day",
        "nightly bronze load",
        f"select * from lending.loan_delinquency_daily {WHERE['arrival']}",
        "loan_delinquency_daily_created_at_idx",
    ),
]

Q3_OLD = Query(
    "Q3 old WHERE (column inside a function)",
    "nightly bronze load, before",
    f"select * from lending.loan_delinquency_daily {OLD_ARRIVAL_WHERE}",
    "loan_delinquency_daily_created_at_idx",
)


@dataclass(frozen=True)
class Measurement:
    scans: list[str]  # e.g. ["Seq Scan on payments"] or ["Index Scan using ...idx"]
    pages: int
    rows: int
    ms: float


def scan_nodes(node: dict) -> list[str]:
    """The plan steps that actually read a table or an index (the leaves of the plan tree)."""
    children = node.get("Plans", [])
    if not children:
        target = node.get("Index Name") or node.get("Relation Name", "?")
        word = "using" if "Index Name" in node else "on"
        return [f"{node['Node Type']} {word} {target}"]
    return [scan for child in children for scan in scan_nodes(child)]


def explain(conn: psycopg.Connection, sql: str, params: dict) -> dict:
    row = conn.execute(f"explain (analyze, buffers, format json) {sql}", params).fetchone()
    plan = row[0] if not isinstance(row[0], str) else json.loads(row[0])
    return plan[0]


def measure(conn: psycopg.Connection, query: Query, params: dict, runs: int = 5) -> Measurement:
    plans = [explain(conn, query.sql, params) for _ in range(runs)]
    top = plans[-1]["Plan"]
    return Measurement(
        scans=scan_nodes(top),
        pages=top.get("Shared Hit Blocks", 0) + top.get("Shared Read Blocks", 0),
        rows=top["Actual Rows"],
        ms=statistics.median(p["Execution Time"] for p in plans),
    )


def compare(
    conn: psycopg.Connection, params: dict = PARAMS
) -> list[tuple[Query, Measurement, Measurement]]:
    """(query, before, after) for each query. Leaves the database exactly as it was."""
    with conn.transaction(force_rollback=True):
        for index in INDEXES:
            conn.execute(f"drop index {index}")
        before = [measure(conn, q, params) for q in [*QUERIES, Q3_OLD]]
    after = [measure(conn, q, params) for q in [*QUERIES, Q3_OLD]]
    return list(zip([*QUERIES, Q3_OLD], before, after, strict=True))


def report(results) -> str:
    lines = []
    for query, before, after in results:
        lines.append(f"{query.name}  ({query.who}, {after.rows} rows)")
        for label, m in (("before", before), ("after ", after)):
            lines.append(f"  {label}: {', '.join(m.scans):58} {m.pages:>6} pages {m.ms:>8.3f} ms")
    return "\n".join(lines)


def main() -> None:
    from simulator.db import connect

    with connect() as conn:
        conn.execute("analyze lending.payments")  # fresh statistics for the planner
        conn.execute("analyze lending.loan_delinquency_daily")
        print(report(compare(conn)))


if __name__ == "__main__":
    main()
