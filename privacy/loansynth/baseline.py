"""loansynth step 1: the simplest synthetic-data baseline for the loans table.

1. Read one row per loan from the training database (lendstack_training, built by
   `make training-data`): the loan's terms plus a few borrower attributes. No names, IDs, SSNs,
   emails or addresses: the generator never sees direct identifiers.
2. Split it: 80 % trains the generator, 20 % is held back and never shown to it. Later steps
   measure usefulness and privacy against these unseen rows.
3. Fit a Gaussian copula (a statistical model: one distribution per column plus the
   correlations between columns) and sample as many fake loans as there are training rows.
4. Score fidelity with SDMetrics' quality report (column shapes + column-pair trends) and count
   business-rule violations.

Run: make loansynth-baseline   (needs `make up s=postgres` and `make training-data`)
Outputs go to data/loansynth/ (git-ignored).
"""

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import pandas as pd

DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "loansynth"
TRAINING_DB = "lendstack_training"
SEED = 42
HOLDOUT_SHARE = 0.2

# One row per loan. Money and rates as floats: the generator works on numbers, not decimals.
# months_on_book = full months between origination and the last simulated day.
LOANS_SQL = """
with snapshot as (
    select max(as_of_date) as day from lending.loan_delinquency_daily
),
worst as (
    select loan_id, max(days_past_due) as max_days_past_due
    from lending.loan_delinquency_daily
    group by loan_id
)
select
    l.product_code,
    l.principal_amount::float8                         as principal_amount,
    l.interest_rate::float8                            as interest_rate,
    l.term_months::int                                 as term_months,
    l.monthly_payment::float8                          as monthly_payment,
    l.current_balance::float8                          as current_balance,
    l.status,
    (extract(year from age(s.day, l.origination_date)) * 12
        + extract(month from age(s.day, l.origination_date)))::int as months_on_book,
    b.credit_score::int                                as credit_score,
    b.annual_income::float8                            as annual_income,
    b.state,
    coalesce(w.max_days_past_due, 0) >= 30             as ever_30_days_late
from lending.loans as l
join lending.borrowers as b using (borrower_id)
cross join snapshot as s
left join worst as w using (loan_id)
order by l.loan_id
"""

# Columns the generator must treat as categories, not numbers. term_months is a number, but
# only a few values exist (12, 36, 360...). As a number the model would invent terms like 47.
CATEGORICAL = ["product_code", "status", "state", "term_months"]


def read_loans(conn) -> pd.DataFrame:
    with conn.cursor() as cur:
        cur.execute(LOANS_SQL)
        columns = [c.name for c in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=columns)


def split(data: pd.DataFrame, holdout_share: float = HOLDOUT_SHARE, seed: int = SEED):
    """Seeded random split -> (train, holdout). Same seed, same split, every run."""
    holdout = data.sample(frac=holdout_share, random_state=seed)
    train = data.drop(holdout.index)
    return train.reset_index(drop=True), holdout.reset_index(drop=True)


# Business rules every real loan obeys: the source database's CHECK constraints.
# Each rule returns a True/False column: True = this row breaks the rule.
RULES = {
    "principal must be positive": lambda d: d.principal_amount <= 0,
    "rate must be between 0 and 1": lambda d: (d.interest_rate <= 0) | (d.interest_rate >= 1),
    "monthly payment must be positive": lambda d: d.monthly_payment <= 0,
    "balance cannot be negative": lambda d: d.current_balance < 0,
    "balance cannot exceed principal": lambda d: d.current_balance > d.principal_amount,
    "paid-off loans owe nothing": lambda d: (d.status == "paid_off") & (d.current_balance != 0),
    "credit score is 300-850": lambda d: ~d.credit_score.between(300, 850),
}


def rule_violations(data: pd.DataFrame) -> dict[str, int]:
    """How many rows break each business rule."""
    return {name: int(broken(data).sum()) for name, broken in RULES.items()}


def build_metadata(data: pd.DataFrame):
    from sdv.metadata import Metadata

    metadata = Metadata.detect_from_dataframes({"loans": data}, infer_keys=None)
    for column in CATEGORICAL:
        metadata.update_column(column, sdtype="categorical", table_name="loans")
    metadata.update_column("ever_30_days_late", sdtype="boolean", table_name="loans")
    return metadata


def fit_and_sample(train: pd.DataFrame, metadata) -> pd.DataFrame:
    """Fit on the training rows, then sample the same number of fake rows.

    SDV fixes its own random state, so a freshly fitted model on the same training rows gives
    the same fake rows. SDV 2 passes tables as {table name: DataFrame}.
    """
    from sdv.single_table import GaussianCopulaSynthesizer

    synthesizer = GaussianCopulaSynthesizer(metadata)
    synthesizer.fit({"loans": train})
    return synthesizer.sample(num_rows=len(train))["loans"]


def fidelity(real: pd.DataFrame, other: pd.DataFrame, metadata) -> dict[str, float]:
    """SDMetrics quality report: overall score + its two parts, each 0..1 (1 = identical)."""
    from sdv.evaluation import evaluate_quality

    report = evaluate_quality(real, other, metadata, verbose=False)
    properties = report.get_properties().set_index("Property")["Score"]
    return {
        "overall": round(float(report.get_score()), 4),
        "column_shapes": round(float(properties["Column Shapes"]), 4),
        "column_pair_trends": round(float(properties["Column Pair Trends"]), 4),
    }


@dataclass
class BaselineResult:
    rows_real: int
    rows_train: int
    rows_holdout: int
    rows_synthetic: int
    fidelity_synthetic: dict[str, float]  # fake rows vs the training rows
    fidelity_holdout: dict[str, float]  # real unseen rows vs training rows: the ceiling
    rule_violations_real: dict[str, int]
    rule_violations_synthetic: dict[str, int]


def run(conn, out_dir: Path = DATA_DIR) -> BaselineResult:
    real = read_loans(conn)
    train, holdout = split(real)
    metadata = build_metadata(train)
    synthetic = fit_and_sample(train, metadata)

    out_dir.mkdir(parents=True, exist_ok=True)
    train.to_parquet(out_dir / "train.parquet", index=False)
    holdout.to_parquet(out_dir / "holdout.parquet", index=False)
    synthetic.to_parquet(out_dir / "synthetic_gaussian_copula.parquet", index=False)

    result = BaselineResult(
        rows_real=len(real),
        rows_train=len(train),
        rows_holdout=len(holdout),
        rows_synthetic=len(synthetic),
        fidelity_synthetic=fidelity(train, synthetic, metadata),
        fidelity_holdout=fidelity(train, holdout, metadata),
        rule_violations_real=rule_violations(real),
        rule_violations_synthetic=rule_violations(synthetic),
    )
    (out_dir / "baseline_report.json").write_text(json.dumps(asdict(result), indent=2))
    return result


def report(r: BaselineResult) -> str:
    lines = [
        f"Real loans: {r.rows_real:,}  ->  train {r.rows_train:,} / held back {r.rows_holdout:,}"
        f"  ->  fake loans {r.rows_synthetic:,}",
        "",
        f"{'fidelity (vs training rows)':34} {'overall':>8} {'shapes':>8} {'pairs':>8}",
    ]
    for name, f in [
        ("fake (Gaussian copula)", r.fidelity_synthetic),
        ("real held-back rows (ceiling)", r.fidelity_holdout),
    ]:
        lines.append(
            f"{name:34} {f['overall']:>8.1%} {f['column_shapes']:>8.1%}"
            f" {f['column_pair_trends']:>8.1%}"
        )
    lines += ["", f"{'rule violations (rows)':34} {'real':>8} {'fake':>8}"]
    for rule in RULES:
        real_count = r.rule_violations_real[rule]
        fake_count = r.rule_violations_synthetic[rule]
        lines.append(f"{rule:34} {real_count:>8,} {fake_count:>8,}")
    return "\n".join(lines)


def main() -> int:
    from simulator.db import connect

    with connect(dbname=TRAINING_DB) as conn:
        result = run(conn)
    print(report(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
