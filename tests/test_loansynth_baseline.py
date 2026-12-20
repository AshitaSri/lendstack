"""loansynth step 1: the training table, the split, the rule checks and the generator.

Needs the `privacy` dependency group (pandas, SDV, PyTorch): `uv sync --group privacy`.
CI does not install it (PyTorch is large), so CI skips this file; run it locally.
"""

from datetime import date

import pytest

pd = pytest.importorskip("pandas")

from privacy.loansynth.baseline import (  # noqa: E402
    CATEGORICAL,
    RULES,
    read_loans,
    rule_violations,
    split,
)
from simulator.business_day import run_days  # noqa: E402
from simulator.loan_book import build_loan_book, load_loan_book  # noqa: E402

TRAINING_COLUMNS = {
    "product_code",
    "principal_amount",
    "interest_rate",
    "term_months",
    "monthly_payment",
    "current_balance",
    "status",
    "months_on_book",
    "credit_score",
    "annual_income",
    "state",
    "ever_30_days_late",
}


def a_good_loan(**changes) -> dict:
    loan = {
        "product_code": "AUTO_60",
        "principal_amount": 20_000.0,
        "interest_rate": 0.07,
        "term_months": 60,
        "monthly_payment": 396.0,
        "current_balance": 12_000.0,
        "status": "active",
        "months_on_book": 24,
        "credit_score": 710,
        "annual_income": 65_000.0,
        "state": "TX",
        "ever_30_days_late": False,
    }
    return loan | changes


# ---------- the training table (needs Postgres) ----------


@pytest.fixture
def small_bank(db):
    load_loan_book(db, build_loan_book(seed=7, start_date=date(2026, 1, 1), n_loans=100))
    run_days(db, 25, seed=7, start_date=date(2026, 1, 1))
    return db


def test_one_row_per_loan_with_no_identifiers(small_bank):
    loans = read_loans(small_bank)
    total = small_bank.execute("select count(*) from lending.loans").fetchone()[0]
    assert len(loans) == total
    # Exactly these columns: no IDs, names, SSNs, emails, phones or addresses.
    assert set(loans.columns) == TRAINING_COLUMNS


def test_late_flag_matches_the_daily_status_rows(small_bank):
    loans = read_loans(small_bank)
    late_loans = small_bank.execute(
        "select count(distinct loan_id) from lending.loan_delinquency_daily"
        " where days_past_due >= 30"
    ).fetchone()[0]
    assert int(loans.ever_30_days_late.sum()) == late_loans


# ---------- the split ----------


def test_split_is_80_20_disjoint_and_repeatable():
    data = pd.DataFrame({"row": range(1_000)})
    train, holdout = split(data)
    assert (len(train), len(holdout)) == (800, 200)
    assert set(train.row).isdisjoint(holdout.row)
    assert set(train.row) | set(holdout.row) == set(range(1_000))
    again_train, _ = split(data)
    assert train.equals(again_train)


# ---------- the rule checks ----------


def test_a_good_loan_breaks_no_rule():
    assert set(rule_violations(pd.DataFrame([a_good_loan()])).values()) == {0}


@pytest.mark.parametrize(
    ("rule", "bad_values"),
    [
        ("principal must be positive", {"principal_amount": 0.0, "current_balance": 0.0}),
        ("rate must be between 0 and 1", {"interest_rate": 1.2}),
        ("monthly payment must be positive", {"monthly_payment": -5.0}),
        ("balance cannot be negative", {"current_balance": -1.0}),
        ("balance cannot exceed principal", {"current_balance": 25_000.0}),
        ("paid-off loans owe nothing", {"status": "paid_off", "current_balance": 10.0}),
        ("credit score is 300-850", {"credit_score": 900}),
    ],
)
def test_each_rule_catches_its_broken_row(rule, bad_values):
    data = pd.DataFrame([a_good_loan(), a_good_loan(**bad_values)])
    counts = rule_violations(data)
    assert counts[rule] == 1
    assert sum(counts.values()) == 1, "only the intended rule should fire"


def test_every_rule_is_tested():
    tested = {
        "principal must be positive",
        "rate must be between 0 and 1",
        "monthly payment must be positive",
        "balance cannot be negative",
        "balance cannot exceed principal",
        "paid-off loans owe nothing",
        "credit score is 300-850",
    }
    assert set(RULES) == tested


# ---------- the generator (needs SDV) ----------


def test_generator_makes_repeatable_rows_from_known_categories():
    pytest.importorskip("sdv")
    from privacy.loansynth.baseline import build_metadata, fit_and_sample

    rows = [
        a_good_loan(term_months=term, product_code=product, credit_score=600 + i % 200)
        for i, (term, product) in enumerate([(60, "AUTO_60"), (360, "MORTGAGE_30")] * 150)
    ]
    train = pd.DataFrame(rows)
    metadata = build_metadata(train)

    fake = fit_and_sample(train, metadata)
    assert len(fake) == len(train)
    assert set(fake.columns) == set(train.columns)
    # Categories are only ever values seen in training: no invented 47-month terms.
    for column in CATEGORICAL:
        assert set(fake[column]) <= set(train[column])
    assert fake.equals(fit_and_sample(train, metadata))
