"""loansynth step 3: the business rules every fake loan must obey, and how to enforce them.

The 12 rules hold for all 10,632 real loans (0 exceptions). Steps 1-2 counted the first 7 (the
source database's CHECK constraints); step 3 adds 4 from the bank's product catalog and
lending conventions, plus "no missing values".

Enforcement in three layers, each catching what the previous one can't:
  1. Constraints inside the model (SDV): it only ever produces real product/term pairs, and it
     models "principal - balance" as a positive gap, so balance <= principal by construction.
  2. Compute, don't generate: columns that follow from others by a formula are recalculated
     after sampling (the monthly payment, the 1/8 % rate step, paid-off -> balance 0).
  3. Reject and resample: any row that still breaks a rule is dropped and replaced.
"""

import pandas as pd

from privacy.loansynth.baseline import RULES as DATABASE_RULES
from simulator.fake_data import EIGHTH_OF_A_PERCENT, PRODUCTS

# The bank's product catalog: each product has exactly one term (e.g. AUTO_60M -> 60 months).
PRODUCT_TERMS = {code: product.term_months for code, product in PRODUCTS.items()}
RATE_STEP = float(EIGHTH_OF_A_PERCENT)  # lenders quote rates in steps of 1/8 %
# Columns computed from others in layer 2, so the generator is not trained on them.
DERIVED_COLUMNS = ["monthly_payment"]


def formula_payment(data: pd.DataFrame) -> pd.Series:
    """Loan payment to the cent: P * r / (1 - (1 + r)^-n), r = monthly rate, n = months."""
    r = data.interest_rate / 12
    n = data.term_months.astype(float)
    return (data.principal_amount * r / (1 - (1 + r) ** -n)).round(2)


def _not_a_rate_step(rate: pd.Series) -> pd.Series:
    steps = rate / RATE_STEP
    return (steps - steps.round()).abs() > 1e-6


CATALOG_RULES = {
    "term matches the product": lambda d: d.term_months != d.product_code.map(PRODUCT_TERMS),
    "payment matches the loan formula": lambda d: (
        (d.monthly_payment - formula_payment(d)).abs() > 0.005
    ),
    "rate is in 1/8 % steps": lambda d: _not_a_rate_step(d.interest_rate),
    "active loans owe something": lambda d: (d.status == "active") & (d.current_balance <= 0),
}

# Comparisons with a missing value are False ("not broken") in pandas, so a row with a gap
# would pass every rule above. This rule catches it.
COMPLETENESS_RULE = {"no missing values": lambda d: d.isna().any(axis=1)}

ALL_RULES = DATABASE_RULES | CATALOG_RULES | COMPLETENESS_RULE


def broken_rows(data: pd.DataFrame) -> pd.Series:
    """True for every row that breaks at least one rule."""
    broken = pd.Series(False, index=data.index)
    for rule in ALL_RULES.values():
        broken |= rule(data)
    return broken


def all_rule_violations(data: pd.DataFrame) -> dict[str, int]:
    """How many rows break each of the 12 rules."""
    return {name: int(rule(data).sum()) for name, rule in ALL_RULES.items()}


# ---------- layer 1: constraints inside the model ----------


def model_constraints() -> list:
    from sdv.cag import FixedCombinations, Inequality

    return [
        FixedCombinations(column_names=["product_code", "term_months"]),
        Inequality(low_column_name="current_balance", high_column_name="principal_amount"),
    ]


# ---------- layer 2: compute, don't generate ----------


def derive_columns(data: pd.DataFrame) -> pd.DataFrame:
    """Recalculate the columns that follow from others by a formula."""
    data = data.copy()
    data["interest_rate"] = (data.interest_rate / RATE_STEP).round() * RATE_STEP
    data["monthly_payment"] = formula_payment(data)
    data.loc[data.status == "paid_off", "current_balance"] = 0.0
    return data


# ---------- layer 3: reject and resample ----------


def sample_valid(sample, n_rows: int, max_rounds: int = 20) -> tuple[pd.DataFrame, int]:
    """Keep only rows that obey every rule; sample again until there are n_rows.

    `sample(n)` returns n raw fake rows. Returns (valid rows, how many rows were rejected).
    """
    kept, rejected = [], 0
    for _ in range(max_rounds):
        batch = derive_columns(sample(n_rows))
        bad = broken_rows(batch)
        rejected += int(bad.sum())
        kept.append(batch[~bad])
        if sum(len(k) for k in kept) >= n_rows:
            return pd.concat(kept).head(n_rows).reset_index(drop=True), rejected
    raise RuntimeError(
        f"Only {sum(len(k) for k in kept)} valid rows after {max_rounds} rounds: "
        "the generator breaks the rules too often for rejection to fix."
    )
