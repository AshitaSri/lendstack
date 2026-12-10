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


def answer_key(pg: psycopg.Connection, kind: str) -> set[str]:
    rows = pg.execute(
        "select record_key from sim_truth.injected_events where kind = %s", (kind,)
    ).fetchall()
    return {row[0] for row in rows}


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
    ]


def report(scores: list[Score]) -> str:
    lines = [f"{'check':34} {'expected':>8} {'caught':>7} {'missed':>7} {'false alarms':>13}"]
    for s in scores:
        mark = "OK " if s.perfect else "!! "
        lines.append(
            f"{mark}{s.check:31} {s.expected:>8} {s.caught:>7} {s.missed:>7} {s.false_alarms:>13}"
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
