"""Score the lakehouse's cleaning against the simulator's answer key (sim_truth.injected_events).

The simulator recorded every problem it injected on purpose (ADR 0004). Each check compares
"what the answer key says" with "what silver found", by record key:

- caught:       in the answer key and found
- missed:       in the answer key but not found
- false alarms: found, but not in the answer key

The answer key is only read here, never by the pipeline itself, so the pipeline can't cheat.

Run: make silver-score (needs postgres + rustfs + trino, and silver built with make dbt-build)
"""

import os
from dataclasses import dataclass

import psycopg


@dataclass(frozen=True)
class Score:
    check: str
    expected: int
    caught: int
    missed: int
    false_alarms: int

    @property
    def perfect(self) -> bool:
        return self.missed == 0 and self.false_alarms == 0


def score(check: str, expected: set[str], found: set[str]) -> Score:
    return Score(
        check=check,
        expected=len(expected),
        caught=len(expected & found),
        missed=len(expected - found),
        false_alarms=len(found - expected),
    )


def answer_key(pg: psycopg.Connection, kind: str, days: set[str] | None = None) -> set[str]:
    """Record keys of one kind of injected problem; with `days`, only problems on those days."""
    rows = pg.execute(
        "select record_key, simulated_day from sim_truth.injected_events where kind = %s", (kind,)
    ).fetchall()
    return {key for key, day in rows if days is None or day.isoformat() in days}


def query_keys(trino_cursor, sql: str) -> set[str]:
    trino_cursor.execute(sql)
    return {str(row[0]) for row in trino_cursor.fetchall()}


def trino_cursor():
    import trino

    connection = trino.dbapi.connect(
        host=os.environ.get("TRINO_HOST", "localhost"),
        port=int(os.environ.get("TRINO_PORT", "8081")),
        user="lendstack",
        catalog="lakehouse",
    )
    return connection.cursor()


def silver_scores(pg: psycopg.Connection, cur) -> list[Score]:
    bronze_refs = query_keys(cur, "select distinct external_ref from bronze.payments")
    silver_refs = query_keys(cur, "select external_ref from silver.payments")
    return [
        score(
            "duplicate payments removed",
            answer_key(pg, "duplicate_payment"),
            query_keys(
                cur, "select external_ref from silver.payments where duplicates_removed > 0"
            ),
        ),
        # Nothing real may disappear: every payment in bronze must still be in silver.
        score("real payments lost", set(), bronze_refs - silver_refs),
        score(
            "late-arriving payments flagged",
            answer_key(pg, "late_arriving_payment"),
            query_keys(cur, "select external_ref from silver.payments where arrived_late"),
        ),
        *processor_scores(pg, cur),
        *borrower_scores(pg, cur),
    ]


def processor_scores(pg: psycopg.Connection, cur) -> list[Score]:
    # Broken files were quarantined and never loaded, so only expect problems from loaded files.
    loaded_days = query_keys(cur, "select distinct _load_date from bronze.processor_payments")
    bronze_txns = query_keys(cur, "select distinct txn_id from bronze.processor_payments")
    silver_txns = query_keys(cur, "select external_ref from silver.processor_payments")
    return [
        score(
            "processor: repeated lines removed",
            answer_key(pg, "file_duplicate_row", loaded_days),
            query_keys(
                cur,
                "select external_ref from silver.processor_payments"
                " where repeated_lines_removed > 0",
            ),
        ),
        score("processor: transactions lost", set(), bronze_txns - silver_txns),
        score(
            "processor: blank methods flagged",
            answer_key(pg, "file_blank_method", loaded_days),
            query_keys(
                cur, "select external_ref from silver.processor_payments where method_missing"
            ),
        ),
    ]


def borrower_scores(pg: psycopg.Connection, cur) -> list[Score]:
    return [
        score(
            "borrowers: missing emails flagged",
            answer_key(pg, "missing_email"),
            query_keys(cur, "select borrower_id from silver.borrowers where email_missing"),
        ),
        score(
            "borrowers: missing phones flagged",
            answer_key(pg, "missing_phone"),
            query_keys(cur, "select borrower_id from silver.borrowers where phone_missing"),
        ),
        # A move shows up as a second address hash for the same borrower.
        score(
            "borrowers: address changes detected",
            answer_key(pg, "address_change"),
            query_keys(
                cur,
                "select borrower_id from silver.borrower_versions"
                " group by borrower_id having count(distinct address_hash) > 1",
            ),
        ),
        # A second, independent source: the CRM logs a profile_update event when someone moves.
        score(
            "events: profile updates for movers",
            answer_key(pg, "address_change"),
            query_keys(
                cur,
                "select borrower_id from silver.borrower_events"
                " where event_type = 'profile_update'",
            ),
        ),
    ]


def report(scores: list[Score]) -> str:
    lines = [f"{'check':38} {'expected':>8} {'caught':>7} {'missed':>7} {'false alarms':>13}"]
    for s in scores:
        mark = "OK " if s.perfect else "!! "
        lines.append(
            f"{mark}{s.check:35} {s.expected:>8} {s.caught:>7} {s.missed:>7} {s.false_alarms:>13}"
        )
    return "\n".join(lines)


def main() -> int:
    from simulator.db import connect

    with connect() as pg:
        scores = silver_scores(pg, trino_cursor())
    print(report(scores))
    return 0 if all(s.perfect for s in scores) else 1


if __name__ == "__main__":
    raise SystemExit(main())
