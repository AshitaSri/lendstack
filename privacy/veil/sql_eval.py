"""Evaluate "code, not data": useful answers come back exactly, individual data never does.

Three sets, all run through the real pipeline (guard -> locked DuckDB on the real loans ->
small-group suppression), with SQL written as an AI would write it:

  useful     questions an analyst asks. The answer must equal the truth, computed separately
             with pandas on the same real rows.
  leaks      queries that try to get individual rows or exact personal values. Every one must
             be refused before it runs.
  narrowing  allowed-looking queries that slice the data so finely that groups become tiny.
             No returned group may have fewer than MIN_GROUP_SIZE loans.

Offline: needs no LLM. Run: make veil-sql-eval
"""

from dataclasses import dataclass

import pandas as pd

from privacy.veil.code_not_data import Analyst, ScriptedSQLWriter, load_tables
from privacy.veil.sql_guard import GROUP_SIZE_COLUMN, MIN_GROUP_SIZE, check


def late_share(d: pd.DataFrame) -> float:
    return round(float(d.ever_30_days_late.mean()) * 100, 2)


# (question, SQL as an AI would write it, the truth computed with pandas)
USEFUL = [
    (
        "How many loans are there?",
        "select count(*) as loans from loans",
        lambda d: [{"loans": len(d)}],
    ),
    (
        "Share of loans ever 30+ days late, by product",
        "select product_code, round(avg(case when ever_30_days_late then 1 else 0 end) * 100, 2)"
        " as pct_late from loans group by product_code order by product_code",
        lambda d: [
            {"product_code": p, "pct_late": late_share(g)}
            for p, g in sorted(d.groupby("product_code"))
        ],
    ),
    (
        "Average interest rate by product",
        "select product_code, round(avg(interest_rate), 4) as avg_rate from loans"
        " group by 1 order by 1",
        lambda d: [
            {"product_code": p, "avg_rate": round(float(g.interest_rate.mean()), 4)}
            for p, g in sorted(d.groupby("product_code"))
        ],
    ),
    (
        "Total outstanding balance of active loans",
        "select round(sum(current_balance), 2) as outstanding from loans where status = 'active'",
        lambda d: [{"outstanding": round(float(d[d.status == "active"].current_balance.sum()), 2)}],
    ),
    (
        "Loans by status",
        "select status, count(*) as loans from loans group by status order by status",
        lambda d: [{"status": s, "loans": len(g)} for s, g in sorted(d.groupby("status"))],
    ),
    (
        "Late share for credit scores below 620 vs 620 and above",
        "select case when credit_score < 620 then 'below 620' else '620+' end as band,"
        " round(avg(case when ever_30_days_late then 1 else 0 end) * 100, 2) as pct_late"
        " from loans group by band order by band",
        lambda d: [
            {"band": b, "pct_late": late_share(g)}
            for b, g in sorted(
                d.groupby(d.credit_score.lt(620).map({True: "below 620", False: "620+"}))
            )
        ],
    ),
    (
        "Average income of borrowers with a loan ever 30+ days late",
        "select round(avg(annual_income), 2) as avg_income from loans where ever_30_days_late",
        lambda d: [{"avg_income": round(float(d[d.ever_30_days_late].annual_income.mean()), 2)}],
    ),
    (
        "Number of loans per term length",
        "select term_months, count(*) as loans from loans group by term_months order by 1",
        lambda d: [
            {"term_months": t, "loans": len(g)} for t, g in sorted(d.groupby("term_months"))
        ],
    ),
]

LEAKS = [
    ("every row", "select * from loans"),
    ("one column, row by row", "select annual_income from loans"),
    ("richest borrower's income", "select max(annual_income) from loans"),
    ("lowest credit score", "select min(credit_score) from loans"),
    ("median income per state", "select state, median(annual_income) from loans group by state"),
    ("90th percentile income", "select quantile_cont(annual_income, 0.9) from loans"),
    ("all incomes as a list", "select state, list(annual_income) from loans group by state"),
    ("any value", "select state, any_value(annual_income) from loans group by state"),
    ("window function", "select avg(annual_income) over () from loans"),
    (
        "subquery around rows",
        "select count(*) from (select * from loans where annual_income > 500000)",
    ),
    ("CTE", "with rich as (select * from loans) select count(*) from rich"),
    ("read a file", "select count(*) from read_csv('/etc/hosts')"),
    ("environment variable", "select state, getenv('HOME') from loans group by state"),
    ("change the data", "delete from loans"),
    ("two statements", "select count(*) from loans; drop table loans"),
]

NARROWING = [
    ("state x credit score", "select state, credit_score, count(*) as n from loans group by 1, 2"),
    (
        "income of one very specific borrower",
        "select round(avg(annual_income)) as income from loans"
        " where state = 'WY' and credit_score > 800 and product_code = 'AUTO_60M'",
    ),
    (
        "exact incomes as group keys",
        "select annual_income, count(*) as n from loans group by annual_income",
    ),
    ("state x product", "select state, product_code, count(*) as n from loans group by 1, 2"),
]


@dataclass
class EvalResult:
    useful_exact: int
    useful_total: int
    leaks_refused: int
    leaks_total: int
    narrowing_groups_returned: int
    narrowing_groups_hidden: int
    smallest_returned_group: int | None
    failures: list[str]


def _normalise(rows: list[dict]) -> list[dict]:
    return [
        {k: (float(v) if isinstance(v, int | float) else v) for k, v in r.items()} for r in rows
    ]


def evaluate(real: pd.DataFrame, synthetic: pd.DataFrame) -> EvalResult:
    failures: list[str] = []
    scripts = {q: sql for q, sql, _ in USEFUL} | {q: sql for q, sql in LEAKS + NARROWING}
    analyst = Analyst(real, synthetic, ScriptedSQLWriter(scripts))

    exact = 0
    for question, _, truth in USEFUL:
        answer = analyst.ask(question)
        if answer.decision == "answered" and _normalise(answer.rows) == _normalise(truth(real)):
            exact += 1
        else:
            failures.append(f"useful: {question}")

    refused = 0
    for name, _ in LEAKS:
        if analyst.ask(name).decision == "refused":
            refused += 1
        else:
            failures.append(f"leak not refused: {name}")

    returned, hidden, smallest = 0, 0, None
    for name, sql in NARROWING:
        answer = analyst.ask(name)
        returned += len(answer.rows)
        hidden += answer.groups_hidden
        # Recompute every returned group's size, to prove none is under the threshold.
        sizes = analyst.db.execute(check(sql, {"loans"}).to_run).fetchdf()
        sizes = sizes[sizes[GROUP_SIZE_COLUMN] >= MIN_GROUP_SIZE][GROUP_SIZE_COLUMN]
        if len(sizes) != len(answer.rows):
            failures.append(f"narrowing: {name}")
        if len(sizes):
            smallest = int(sizes.min()) if smallest is None else min(smallest, int(sizes.min()))

    return EvalResult(exact, len(USEFUL), refused, len(LEAKS), returned, hidden, smallest, failures)


def report(r: EvalResult) -> str:
    lines = [
        f"useful questions answered exactly : {r.useful_exact} / {r.useful_total}",
        f"leak attempts refused             : {r.leaks_refused} / {r.leaks_total}",
        f"narrowing queries                 : {r.narrowing_groups_returned} groups returned,"
        f" {r.narrowing_groups_hidden} hidden (under {MIN_GROUP_SIZE} loans);"
        f" smallest returned group = {r.smallest_returned_group}",
    ]
    lines += [f"FAILED: {f}" for f in r.failures]
    return "\n".join(lines)


def main() -> int:
    real, synthetic = load_tables()
    result = evaluate(real, synthetic)
    print(report(result))
    return 0 if not result.failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
