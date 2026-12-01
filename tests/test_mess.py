"""Messy mode: every deliberate mistake is in the data AND in the answer key, and nothing else.

These tests are the model for Phase 2's data-quality checks: find the problem in the data,
then compare with sim_truth.injected_events.
"""

from datetime import date

import pytest

from simulator.business_day import run_days
from simulator.loan_book import build_loan_book, load_loan_book, reset

START = date(2026, 1, 1)
SEED = 42
DAYS = 30


def answer_key(conn, kind: str) -> set[str]:
    rows = conn.execute(
        "select record_key from sim_truth.injected_events where kind = %s", (kind,)
    ).fetchall()
    return {key for (key,) in rows}


def new_bank(conn, messy: bool):
    reset(conn)
    load_loan_book(conn, build_loan_book(seed=SEED, start_date=START, n_loans=300))
    return run_days(conn, DAYS, SEED, START, messy=messy)


@pytest.fixture
def messy_bank(db):
    summaries = new_bank(db, messy=True)
    return db, summaries


# ---------- each kind of mess: found in the data == listed in the answer key ----------


def test_duplicate_payments_match_the_answer_key(messy_bank):
    conn, summaries = messy_bank
    in_data = {
        ref
        for (ref,) in conn.execute(
            "select external_ref from lending.payments group by 1 having count(*) > 1"
        )
    }
    assert in_data  # there is something to find
    assert in_data == answer_key(conn, "duplicate_payment")
    assert len(in_data) == sum(s.duplicate_payments for s in summaries)


def test_late_arriving_payments_match_the_answer_key(messy_bank):
    conn, _ = messy_bank
    in_data = {
        ref
        for (ref,) in conn.execute(
            "select distinct external_ref from lending.payments"
            " where (created_at at time zone 'UTC')::date > payment_date"
        )
    }
    assert in_data
    assert in_data == answer_key(conn, "late_arriving_payment")


@pytest.mark.parametrize("field", ["email", "phone"])
def test_missing_contact_info_matches_the_answer_key(messy_bank, field):
    conn, _ = messy_bank
    in_data = {
        str(borrower_id)
        for (borrower_id,) in conn.execute(
            f"select borrower_id from lending.borrowers where {field} is null"
        )
    }
    assert in_data == answer_key(conn, f"missing_{field}")


def test_address_changes_match_the_answer_key(messy_bank):
    conn, _ = messy_bank
    # Only an address change ever updates a borrower after it is created.
    in_data = {
        str(borrower_id)
        for (borrower_id,) in conn.execute(
            "select borrower_id from lending.borrowers where updated_at > created_at"
        )
    }
    assert in_data
    assert in_data == answer_key(conn, "address_change")


def test_answer_key_holds_no_raw_pii(messy_bank):
    conn, _ = messy_bank
    (details,) = conn.execute(
        "select string_agg(details::text, ' ') from sim_truth.injected_events"
    ).fetchone()
    ssns_and_emails = conn.execute("select ssn, email from lending.borrowers").fetchall()
    leaked = [v for row in ssns_and_emails for v in row if v and v in details]
    assert leaked == []


# ---------- why the mess matters: naive totals break, deduplicated totals reconcile ----------


def test_balances_reconcile_only_after_removing_duplicates(db):
    reset(db)
    load_loan_book(db, build_loan_book(seed=SEED, start_date=START, n_loans=300))
    opening = dict(db.execute("select loan_id, current_balance from lending.loans"))
    run_days(db, DAYS, SEED, START, messy=True)

    def mismatches(payments_sql: str) -> int:
        paid = dict(
            db.execute(f"select loan_id, sum(principal_amount) from ({payments_sql}) p group by 1")
        )
        rows = db.execute("select loan_id, principal_amount, current_balance from lending.loans")
        return sum(
            opening.get(loan_id, principal) - paid.get(loan_id, 0) != balance
            for loan_id, principal, balance in rows
        )

    naive = mismatches("select * from lending.payments")
    deduplicated = mismatches("select distinct on (external_ref) * from lending.payments")
    assert naive > 0  # counting duplicates twice breaks the books...
    assert deduplicated == 0  # ...one row per external_ref reconciles to the cent


# ---------- clean mode stays clean; messy mode is still repeatable ----------


def test_clean_mode_has_no_mistakes_only_address_changes(db):
    new_bank(db, messy=False)
    kinds = {k for (k,) in db.execute("select distinct kind from sim_truth.injected_events")}
    assert kinds == {"address_change"}


def test_messy_runs_are_repeatable(db):
    fingerprint = (
        "select md5(string_agg(concat_ws(',', kind, record_key, simulated_day), '|'"
        " order by kind, record_key, simulated_day)) from sim_truth.injected_events"
    )
    new_bank(db, messy=True)
    first = db.execute(fingerprint).fetchone()[0]
    new_bank(db, messy=True)
    assert db.execute(fingerprint).fetchone()[0] == first
