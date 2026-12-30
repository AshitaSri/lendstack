"""veil "code, not data": SQL guard, analyst, evaluation. Needs the `privacy` group; CI skips it."""

import pytest

pd = pytest.importorskip("pandas")
pytest.importorskip("sqlglot")
pytest.importorskip("duckdb")

from privacy.loansynth.baseline import DATA_DIR  # noqa: E402
from privacy.veil.code_not_data import Analyst, ScriptedSQLWriter  # noqa: E402
from privacy.veil.sql_guard import (  # noqa: E402
    GROUP_SIZE_COLUMN,
    Rejected,
    check,
    suppress_small_groups,
)
from tests.test_loansynth_rules import a_valid_loan  # noqa: E402

LOANS = {"loans"}


# ---------- the guard ----------


@pytest.mark.parametrize(
    "sql",
    [
        "select count(*) from loans",
        "select product_code, avg(interest_rate) from loans group by product_code",
        "select state, sum(current_balance) as s from loans group by 1 order by s desc",
        "select case when credit_score < 620 then 'low' else 'ok' end as band, count(*)"
        " from loans group by band",
        "select count(*) from loans where state = 'TX' and credit_score > 700 or status = 'active'",
    ],
)
def test_aggregate_queries_pass_and_get_a_group_size(sql):
    guarded = check(sql, LOANS)
    assert GROUP_SIZE_COLUMN in guarded.to_run


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("select * from loans", "SELECT *"),
        ("select annual_income from loans", "row-level"),
        ("select max(annual_income) from loans", "MAX"),
        ("select median(annual_income) from loans", "MEDIAN"),
        ("select state, any_value(annual_income) from loans group by state", "is not allowed"),
        ("select avg(annual_income) over () from loans", "window"),
        ("select count(*) from (select * from loans)", "subqueries"),
        ("with x as (select * from loans) select count(*) from x", "CTE"),
        ("select count(*) from read_csv('/etc/hosts')", "not allowed"),
        ("select state, getenv('HOME') from loans group by 1", "GETENV"),
        ("select count(*) from borrowers", "borrowers"),
        ("delete from loans", "only SELECT"),
        ("select count(*) from loans; drop table loans", "one statement"),
        ("select 1", "must read from an allowed table"),
    ],
)
def test_leaky_queries_are_refused_with_a_reason(sql, reason):
    with pytest.raises(Rejected, match=reason):
        check(sql, LOANS)


def test_small_groups_are_removed_before_the_row_cap():
    rows = [{"k": i, GROUP_SIZE_COLUMN: 5 if i % 2 else 50} for i in range(10)]
    kept, hidden = suppress_small_groups(rows)
    assert hidden == 5
    assert [r["k"] for r in kept] == [0, 2, 4, 6, 8]
    assert all(GROUP_SIZE_COLUMN not in r for r in kept)


# ---------- the analyst ----------


@pytest.fixture
def real():
    rows = [
        a_valid_loan(annual_income=50_000.0 + i * 1_337, state="TX" if i < 40 else "WY")
        for i in range(45)
    ]
    return pd.DataFrame(rows)


@pytest.fixture
def synthetic(real):
    fake = real.copy()
    fake["annual_income"] = 99_999.0  # clearly different from every real income
    return fake


def test_the_ai_never_sees_a_real_row(real, synthetic):
    writer = ScriptedSQLWriter({"q": "select count(*) as n from loans"})
    Analyst(real, synthetic, writer).ask("q")
    context = writer.seen[0]
    assert "99999.0" in context  # synthetic samples are shown
    for income in real.annual_income:
        assert str(income) not in context


def test_answer_is_exact_and_small_groups_are_hidden(real, synthetic):
    writer = ScriptedSQLWriter({"q": "select state, count(*) as n from loans group by state"})
    answer = Analyst(real, synthetic, writer).ask("q")
    assert answer.decision == "answered"
    assert answer.rows == [{"state": "TX", "n": 40}]  # WY has 5 loans: hidden
    assert answer.groups_hidden == 1


def test_refusal_reason_goes_back_and_the_second_try_is_answered(real, synthetic):
    tries = ["select max(annual_income) from loans", "select count(*) as n from loans"]
    answer = Analyst(real, synthetic, ScriptedSQLWriter({"q": tries})).ask("q")
    assert answer.decision == "answered" and answer.attempts == 2


def test_gives_up_after_two_refusals(real, synthetic):
    writer = ScriptedSQLWriter({"q": "select * from loans"})
    answer = Analyst(real, synthetic, writer).ask("q")
    assert answer.decision == "refused" and "SELECT *" in answer.reason


def test_the_engine_cannot_read_files_even_if_the_guard_were_bypassed(real, synthetic):
    analyst = Analyst(real, synthetic, ScriptedSQLWriter({}))
    with pytest.raises(Exception, match="(?i)permission|disabled|external"):
        analyst.db.execute("select * from read_csv('/etc/hosts')").fetchall()


# ---------- the evaluation on the real training data ----------


@pytest.mark.skipif(
    not (DATA_DIR / "synthetic_tvae_rules.parquet").exists(),
    reason="needs make training-data + loansynth-baseline + loansynth-rules",
)
def test_evaluation_on_the_real_loans():
    from privacy.veil.code_not_data import load_tables
    from privacy.veil.sql_eval import evaluate

    result = evaluate(*load_tables())
    assert result.failures == []
    assert result.useful_exact == result.useful_total
    assert result.leaks_refused == result.leaks_total
    assert result.smallest_returned_group >= 10


def test_long_numbers_in_results_are_not_mistaken_for_personal_data(synthetic):
    # A 16-digit decimal tail that passes the Luhn check must not block an aggregate answer.
    real = pd.DataFrame([a_valid_loan(interest_rate=0.0634512345678901 + 0 * i) for i in range(12)])
    writer = ScriptedSQLWriter({"q": "select avg(interest_rate) as r from loans"})
    answer = Analyst(real, synthetic, writer).ask("q")
    assert answer.decision == "answered"


def test_personal_looking_group_labels_are_still_blocked(synthetic):
    real = pd.DataFrame([a_valid_loan(state="123-45-6789") for _ in range(12)])
    writer = ScriptedSQLWriter({"q": "select state, count(*) as n from loans group by state"})
    answer = Analyst(real, synthetic, writer).ask("q")
    assert answer.decision == "refused" and answer.reason == "result looked personal"
