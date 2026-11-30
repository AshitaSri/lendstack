"""The lending database must accept good rows and REJECT bad ones.

All values below are obviously fake (000-00-0000 is a never-issued SSN).
"""

import psycopg
import pytest
from psycopg import errors

from simulator.migrate import MigrationError, migrate, migration_files

T0 = "2026-01-01 09:00:00+00"  # a fixed simulated timestamp

EXPECTED_TABLES = {
    "loan_products",
    "borrowers",
    "loans",
    "escrow_accounts",
    "escrow_disbursements",
    "payments",
    "loan_delinquency_daily",
}


# ---------- helpers: insert one valid row, with optional overrides ----------


def insert(conn: psycopg.Connection, table: str, row: dict, returning: str = "1"):
    """Insert one row into lending.<table> and return the `returning` column."""
    columns = ", ".join(row)
    placeholders = ", ".join(["%s"] * len(row))
    query = f"insert into lending.{table} ({columns}) values ({placeholders}) returning {returning}"
    return conn.execute(query, list(row.values())).fetchone()[0]


def add_borrower(conn, **overrides) -> int:
    row = {
        "first_name": "Test",
        "last_name": "Person",
        "date_of_birth": "1990-01-01",
        "ssn": "000-00-0000",
        "email": "test@example.com",
        "phone": "555-0100",
        "address_line1": "1 Example St",
        "city": "Exampleville",
        "state": "CA",
        "postal_code": "00000",
        "annual_income": 85000,
        "credit_score": 720,
        "created_at": T0,
        "updated_at": T0,
    } | overrides
    return insert(conn, "borrowers", row, returning="borrower_id")


def add_loan(conn, **overrides) -> int:
    row = {
        "loan_number": "LN-00000001",
        "borrower_id": overrides.pop("borrower_id", None) or add_borrower(conn),
        "product_code": "MORTGAGE_30Y_FIXED",
        "principal_amount": 300000,
        "interest_rate": 0.065,
        "term_months": 360,
        "origination_date": "2026-01-01",
        "first_payment_date": "2026-02-01",
        "monthly_payment": 1896.20,
        "current_balance": 300000,
        "status": "active",
        "closed_date": None,
        "created_at": T0,
        "updated_at": T0,
    } | overrides
    if "next_due_date" not in overrides:
        row["next_due_date"] = "2026-02-01" if row["status"] == "active" else None
    return insert(conn, "loans", row, returning="loan_id")


def payment_row(loan_id, **overrides) -> dict:
    return {
        "loan_id": loan_id,
        "external_ref": "PAY-1",
        "due_date": "2026-02-01",
        "payment_date": "2026-02-01",
        "payment_method": "ach",
        "amount": 2246.20,
        "principal_amount": 271.20,
        "interest_amount": 1625.00,
        "escrow_amount": 350.00,
        "late_fee_amount": 0,
        "created_at": T0,
    } | overrides


# ---------- migrations ----------


def test_migrations_create_every_table(db):
    rows = db.execute(
        "select table_name from information_schema.tables where table_schema = 'lending'"
    ).fetchall()
    assert {name for (name,) in rows} == EXPECTED_TABLES


def test_running_migrations_twice_changes_nothing(db):
    assert migrate(db) == []


def test_every_migration_is_recorded(db):
    (count,) = db.execute("select count(*) from public.schema_migrations").fetchone()
    assert count == len(migration_files())


def test_editing_an_applied_migration_is_refused(empty_db, tmp_path):
    for path in migration_files():
        (tmp_path / path.name).write_text(path.read_text())
    migrate(empty_db, tmp_path)

    first = migration_files(tmp_path)[0]
    first.write_text(first.read_text() + "\n-- sneaky edit\n")

    with pytest.raises(MigrationError, match="changed after it was applied"):
        migrate(empty_db, tmp_path)


def test_loan_products_are_seeded(db):
    (count,) = db.execute("select count(*) from lending.loan_products").fetchone()
    assert count == 5


def test_pii_columns_are_tagged(db):
    rows = db.execute(
        """
        select column_name from information_schema.columns
        where table_schema = 'lending' and table_name = 'borrowers'
          and col_description('lending.borrowers'::regclass, ordinal_position) = 'pii'
        """
    ).fetchall()
    assert {name for (name,) in rows} == {
        "first_name",
        "last_name",
        "date_of_birth",
        "ssn",
        "email",
        "phone",
        "address_line1",
        "postal_code",
    }


# ---------- good data is accepted ----------


def test_a_valid_loan_with_a_payment_is_accepted(db):
    loan_id = add_loan(db)
    insert(db, "payments", payment_row(loan_id))
    (count,) = db.execute("select count(*) from lending.payments").fetchone()
    assert count == 1


# ---------- bad data is rejected ----------


def test_payment_for_a_loan_that_does_not_exist(db):
    with pytest.raises(errors.ForeignKeyViolation):
        insert(db, "payments", payment_row(loan_id=999_999))


def test_payment_parts_must_add_up_to_the_amount(db):
    loan_id = add_loan(db)
    with pytest.raises(errors.CheckViolation):
        insert(db, "payments", payment_row(loan_id, amount=9999.99))


def test_balance_can_never_be_negative(db):
    with pytest.raises(errors.CheckViolation):
        add_loan(db, current_balance=-1)


@pytest.mark.parametrize(
    "status, closed_date",
    [("active", "2026-06-01"), ("charged_off", None)],
    ids=["active loan with a close date", "closed loan without a close date"],
)
def test_close_date_matches_status(db, status, closed_date):
    with pytest.raises(errors.CheckViolation):
        add_loan(db, status=status, closed_date=closed_date)


def test_paid_off_loan_must_owe_nothing(db):
    with pytest.raises(errors.CheckViolation):
        add_loan(db, status="paid_off", closed_date="2026-06-01", current_balance=10)


def test_active_loan_must_have_a_next_due_date(db):
    with pytest.raises(errors.CheckViolation):
        add_loan(db, next_due_date=None)


def test_closed_loan_has_no_next_due_date(db):
    with pytest.raises(errors.CheckViolation):
        add_loan(
            db,
            status="paid_off",
            closed_date="2026-06-01",
            current_balance=0,
            next_due_date="2026-07-01",
        )


def test_first_payment_must_be_after_origination(db):
    with pytest.raises(errors.CheckViolation):
        add_loan(db, first_payment_date="2025-12-01")


@pytest.mark.parametrize("score", [299, 851])
def test_credit_score_must_be_between_300_and_850(db, score):
    with pytest.raises(errors.CheckViolation):
        add_borrower(db, credit_score=score)


def test_loan_numbers_are_unique(db):
    borrower_id = add_borrower(db)
    add_loan(db, borrower_id=borrower_id)
    with pytest.raises(errors.UniqueViolation):
        add_loan(db, borrower_id=borrower_id)


def test_only_one_escrow_account_per_loan(db):
    loan_id = add_loan(db)
    account = {"loan_id": loan_id, "monthly_amount": 350, "balance": 0}
    account |= {"created_at": T0, "updated_at": T0}
    insert(db, "escrow_accounts", account)
    with pytest.raises(errors.UniqueViolation):
        insert(db, "escrow_accounts", account)


def test_timestamps_have_no_default(db):
    # The simulator must always write its simulated clock; forgetting must fail loudly.
    with pytest.raises(errors.NotNullViolation):
        db.execute(
            "insert into lending.borrowers (first_name, last_name, date_of_birth, ssn, email,"
            " phone, address_line1, city, state, postal_code, annual_income, credit_score)"
            " values ('T', 'P', '1990-01-01', '000-00-0000', 'e', 'p', 'a', 'c', 'CA', '00000',"
            " 1, 700)"
        )


# ---------- computed column ----------


@pytest.mark.parametrize(
    "days, past_due, bucket",
    [
        (0, 0, "current"),
        (15, 100, "1-29"),
        (30, 100, "30-59"),
        (75, 100, "60-89"),
        (90, 100, "90-119"),
        (200, 100, "120+"),
    ],
)
def test_delinquency_bucket_is_computed_from_days_past_due(db, days, past_due, bucket):
    loan_id = add_loan(db)
    row = {
        "loan_id": loan_id,
        "as_of_date": "2026-03-01",
        "days_past_due": days,
        "amount_past_due": past_due,
        "created_at": T0,
    }
    insert(db, "loan_delinquency_daily", row)
    (got,) = db.execute("select delinquency_bucket from lending.loan_delinquency_daily").fetchone()
    assert got == bucket
