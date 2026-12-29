"""loansynth step 3: the 11 business rules and the three enforcement layers.

Needs the `privacy` dependency group (pandas, SDV); CI skips this file.
"""

import pytest

pd = pytest.importorskip("pandas")

from privacy.loansynth.rules import (  # noqa: E402
    ALL_RULES,
    CATALOG_RULES,
    all_rule_violations,
    broken_rows,
    derive_columns,
    formula_payment,
    sample_valid,
)


def a_valid_loan(**changes) -> dict:
    loan = {
        "product_code": "AUTO_60M",
        "principal_amount": 20_000.0,
        "interest_rate": 0.07,
        "term_months": 60,
        "monthly_payment": 0.0,  # set from the formula below
        "current_balance": 12_000.0,
        "status": "active",
        "months_on_book": 24,
        "credit_score": 710,
        "annual_income": 65_000.0,
        "state": "TX",
        "ever_30_days_late": False,
    } | changes
    if "monthly_payment" not in changes:
        loan["monthly_payment"] = float(formula_payment(pd.DataFrame([loan])).iloc[0])
    return loan


def test_payment_formula_matches_a_known_loan():
    # $20,000 at 7 % over 60 months: the standard answer is $396.02.
    assert formula_payment(pd.DataFrame([a_valid_loan()])).iloc[0] == 396.02


def test_twelve_rules_and_a_valid_loan_breaks_none():
    assert len(ALL_RULES) == 12
    data = pd.DataFrame([a_valid_loan()])
    assert set(all_rule_violations(data).values()) == {0}
    assert not broken_rows(data).any()


@pytest.mark.parametrize(
    ("rule", "bad_values"),
    [
        ("term matches the product", {"term_months": 36}),
        ("payment matches the loan formula", {"monthly_payment": 400.0}),
        ("rate is in 1/8 % steps", {"interest_rate": 0.0703}),
        ("active loans owe something", {"current_balance": 0.0}),
    ],
)
def test_each_catalog_rule_catches_its_broken_row(rule, bad_values):
    loan = a_valid_loan(**bad_values)
    if rule != "payment matches the loan formula":  # keep the payment consistent
        loan["monthly_payment"] = float(formula_payment(pd.DataFrame([loan])).iloc[0])
    counts = all_rule_violations(pd.DataFrame([a_valid_loan(), loan]))
    assert counts[rule] == 1
    assert sum(counts.values()) == 1, "only the intended rule should fire"
    assert rule in CATALOG_RULES


def test_unknown_product_breaks_the_term_rule():
    data = pd.DataFrame([a_valid_loan(product_code="CRYPTO_LOAN")])
    assert all_rule_violations(data)["term matches the product"] == 1


def test_missing_values_count_as_broken():
    data = pd.DataFrame([a_valid_loan(current_balance=float("nan"))])
    assert broken_rows(data).all()
    assert all_rule_violations(data)["no missing values"] == 1


# ---------- layer 2: compute, don't generate ----------


def test_derive_columns_fixes_formula_rules_and_nothing_else():
    messy = a_valid_loan(interest_rate=0.0703, monthly_payment=1.0)
    paid_off = a_valid_loan(status="paid_off", current_balance=5_000.0)
    fixed = derive_columns(pd.DataFrame([messy, paid_off]))

    assert fixed.interest_rate.iloc[0] == pytest.approx(0.07)  # nearest 1/8 % step
    assert fixed.monthly_payment.iloc[0] == 396.02
    assert fixed.current_balance.iloc[1] == 0.0
    assert fixed.principal_amount.tolist() == [20_000.0, 20_000.0]  # untouched
    assert not broken_rows(fixed).any()


# ---------- layer 3: reject and resample ----------


def test_sample_valid_drops_bad_rows_and_tops_up():
    batches = iter(
        [
            pd.DataFrame([a_valid_loan(), a_valid_loan(term_months=12), a_valid_loan()]),
            pd.DataFrame([a_valid_loan(), a_valid_loan(), a_valid_loan(term_months=12)]),
        ]
    )
    rows, rejected = sample_valid(lambda n: next(batches), n_rows=3)
    assert len(rows) == 3
    assert rejected == 2
    assert not broken_rows(rows).any()


def test_sample_valid_gives_up_when_rows_are_always_bad():
    always_bad = pd.DataFrame([a_valid_loan(term_months=12)])
    with pytest.raises(RuntimeError, match="valid rows after 3 rounds"):
        sample_valid(lambda n: always_bad, n_rows=1, max_rounds=3)


# ---------- layer 1: constraints inside the model (needs SDV) ----------


def test_constrained_model_never_breaks_the_constrained_rules():
    pytest.importorskip("sdv")
    from privacy.loansynth.baseline import build_metadata
    from privacy.loansynth.compare import make_synthesizer
    from privacy.loansynth.rules import model_constraints

    rows = [
        a_valid_loan(
            product_code=product,
            term_months=term,
            principal_amount=10_000.0 + 97 * i,
            current_balance=9_000.0 + 89 * i,  # close to the principal: easy to overshoot
        )
        for i, (product, term) in enumerate([("AUTO_60M", 60), ("PERSONAL_36M", 36)] * 100)
    ]
    train = pd.DataFrame(rows).drop(columns=["monthly_payment"])
    synthesizer = make_synthesizer("gaussian_copula", build_metadata(train))
    synthesizer.add_constraints(model_constraints())
    synthesizer.fit({"loans": train})
    fake = synthesizer.sample(num_rows=500)["loans"]

    assert (fake.current_balance <= fake.principal_amount).all()
    pairs = set(zip(fake.product_code, fake.term_months, strict=True))
    assert pairs <= {("AUTO_60M", 60), ("PERSONAL_36M", 36)}


# ---------- the step-3 report ----------


def test_layer1_skips_rules_that_need_the_payment():
    from privacy.loansynth.enforce import NEEDS_PAYMENT, layer1_violations

    no_payment = pd.DataFrame([a_valid_loan(current_balance=30_000.0)]).drop(
        columns=["monthly_payment"]
    )
    checked = layer1_violations(no_payment)
    assert not set(checked.columns) & NEEDS_PAYMENT
    assert checked["balance cannot exceed principal"].tolist() == [True]


def test_report_marks_payment_rules_not_checkable_at_layer1():
    from privacy.loansynth.enforce import RulesResult, report

    result = RulesResult(
        name="tvae",
        bad_rows_no_rules=100,
        bad_rows_layer1=40,
        bad_rows_layer2=5,
        rows_rejected=9,
        bad_rows_final=0,
        violations_no_rules={"payment matches the loan formula": 100, "rate is in 1/8 % steps": 90},
        violations_layer1={"rate is in 1/8 % steps": 40},
        violations_layer2={},
        fidelity_final={"overall": 0.89, "column_shapes": 0.9, "column_pair_trends": 0.88},
        late_share_real=0.034,
        late_share_final=0.03,
        fit_seconds=50.0,
        peak_memory_mb=450,
    )
    text = report([result], n_rows=100)
    payment_line = next(line for line in text.splitlines() if "loan formula" in line)
    assert payment_line.split()[-3:] == ["100", "n/a", "0"]
    assert "89.0%" in text
