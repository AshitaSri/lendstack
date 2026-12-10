"""Reconcile the source systems with the lakehouse: same rows, same money.

Each check runs one query on the source (Postgres or MongoDB) and one on the lakehouse (Trino)
and compares the two numbers. Counts must be equal; money must match to the cent. A difference
means rows were lost, duplicated, or changed on the way.

  bronze = an exact copy        -> row counts equal the source's
  silver = one row per real thing -> equal the source's DISTINCT records (duplicates removed)
  gold   = the business tables  -> totals equal silver's

Run: make reconcile (needs postgres + mongo + rustfs + trino, and silver/gold built)
"""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Check:
    name: str
    source: Decimal
    lakehouse: Decimal

    @property
    def difference(self) -> Decimal:
        return self.lakehouse - self.source

    @property
    def ok(self) -> bool:
        return self.difference == 0


# (name, query on Postgres, query on the lakehouse through Trino)
POSTGRES_CHECKS = [
    (
        "payments: rows (bronze = exact copy)",
        "select count(*) from lending.payments",
        "select count(*) from bronze.payments",
    ),
    (
        "payments: distinct payments (silver)",
        "select count(distinct external_ref) from lending.payments",
        "select count(*) from silver.payments",
    ),
    (
        "payments: money, duplicates counted once (gold)",
        "select sum(amount) from (select distinct on (external_ref) amount"
        " from lending.payments order by external_ref, payment_id) as p",
        "select sum(amount) from gold.fact_payment",
    ),
    (
        "borrowers: rows (silver, current version)",
        "select count(*) from lending.borrowers",
        "select count(*) from silver.borrowers",
    ),
    (
        "loans: rows (gold)",
        "select count(*) from lending.loans",
        "select count(*) from gold.dim_loan",
    ),
    (
        "loans: outstanding balance (gold)",
        "select sum(current_balance) from lending.loans",
        "select sum(current_balance) from gold.dim_loan",
    ),
    (
        "escrow accounts: balance (silver)",
        "select sum(balance) from lending.escrow_accounts",
        "select sum(balance) from silver.escrow_accounts",
    ),
    (
        "escrow disbursements: money (silver)",
        "select sum(amount) from lending.escrow_disbursements",
        "select sum(amount) from silver.escrow_disbursements",
    ),
    (
        "delinquency: loan-days (gold)",
        "select count(*) from lending.loan_delinquency_daily",
        "select count(*) from gold.fact_delinquency_daily",
    ),
]


def number(value) -> Decimal:
    return Decimal(str(value if value is not None else 0))


def lakehouse_value(trino_cursor, sql: str) -> Decimal:
    trino_cursor.execute(sql)
    return number(trino_cursor.fetchone()[0])


def run_checks(pg, trino_cursor, mongo_db) -> list[Check]:
    checks = [
        Check(
            name,
            number(pg.execute(source_sql).fetchone()[0]),
            lakehouse_value(trino_cursor, lakehouse_sql),
        )
        for name, source_sql, lakehouse_sql in POSTGRES_CHECKS
    ]
    checks.append(
        Check(
            "borrower events: rows (silver)",
            number(mongo_db["borrower_events"].count_documents({})),
            lakehouse_value(trino_cursor, "select count(*) from silver.borrower_events"),
        )
    )
    return checks


def report(checks: list[Check]) -> str:
    lines = [f"   {'check':48} {'source':>16} {'lakehouse':>16} {'difference':>11}"]
    for c in checks:
        mark = "OK " if c.ok else "!! "
        lines.append(f"{mark}{c.name:48} {c.source:>16,} {c.lakehouse:>16,} {c.difference:>11,}")
    return "\n".join(lines)


def main() -> int:
    from simulator.answer_key import trino_cursor
    from simulator.db import connect
    from simulator.mongo import DB_NAME, connect_mongo

    with connect() as pg:
        checks = run_checks(pg, trino_cursor(), connect_mongo()[DB_NAME])
    print(report(checks))
    return 0 if all(c.ok for c in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
