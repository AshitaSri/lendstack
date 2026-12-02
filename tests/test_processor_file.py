"""The processor's daily CSV files: right content, and every problem listed in the answer key.

`read_strict` below is a tiny preview of Phase 2's data contract: a file is either usable
(all columns, every line complete) or broken.
"""

import contextlib
import csv
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from simulator.business_day import run_days
from simulator.loan_book import build_loan_book, load_loan_book
from simulator.processor_file import (
    COLUMNS,
    file_path,
    to_processor_format,
    trailer,
    write_processor_file,
)

START = date(2026, 1, 1)
SEED = 42
DAYS = 30


class BrokenFile(Exception):
    pass


def read_strict(path: Path) -> list[dict]:
    """Parse a processor file, or raise BrokenFile if it doesn't match the agreed format.

    Rules: the agreed columns, every line complete, and a last TRAILER line whose count
    matches the number of payment lines (otherwise the file was cut short).
    """
    rows = list(csv.DictReader(path.open()))
    if not rows or rows[-1]["txn_id"] != "TRAILER":
        raise BrokenFile("no trailer: file is incomplete")
    *rows, control = rows
    if control["loan_no"] != str(len(rows)):
        raise BrokenFile("trailer count does not match")
    for row in rows:
        if list(row) != COLUMNS or None in row.values():
            raise BrokenFile("wrong or missing columns")
        try:
            datetime.strptime(row["paid_on"], "%m/%d/%Y")
            Decimal(row["amount"].lstrip("$").replace(",", ""))
        except ValueError as exc:
            raise BrokenFile(f"line cut off: {exc}") from exc
    return rows


def answer_key(conn, kind: str) -> set[str]:
    rows = conn.execute(
        "select record_key from sim_truth.injected_events where kind = %s", (kind,)
    ).fetchall()
    return {key for (key,) in rows}


@pytest.fixture
def files(db, tmp_path):
    load_loan_book(db, build_loan_book(seed=SEED, start_date=START, n_loans=300))
    summaries = run_days(db, DAYS, SEED, START, messy=True, processor_dir=tmp_path)
    return db, tmp_path, [s.day for s in summaries]


def good_files(directory: Path, days: list[date]) -> dict[date, list[dict]]:
    result = {}
    for day in days:
        with contextlib.suppress(BrokenFile):  # skip broken files
            result[day] = read_strict(file_path(directory, day))
    return result


# ---------- one file per business day, in the processor's format ----------


def test_one_file_per_business_day(files):
    _, directory, days = files
    assert sorted(p.name for p in directory.iterdir()) == [file_path(Path(), d).name for d in days]


def test_processor_format():
    line = to_processor_format("TXN-1", "LN-00000001", date(2026, 1, 5), Decimal("21896.2"), "ach")
    assert line == {
        "txn_id": "TXN-1",
        "loan_no": "LN-00000001",
        "paid_on": "01/05/2026",
        "amount": "$21,896.20",
        "method": "ACH",
    }
    assert trailer([line, line]) == {
        "txn_id": "TRAILER",
        "loan_no": "2",
        "amount": "$43,792.40",
    }


def test_good_files_list_exactly_the_payments_settled_that_day(files):
    conn, directory, days = files
    for day, rows in good_files(directory, days).items():
        in_file = {(r["txn_id"], Decimal(r["amount"].lstrip("$").replace(",", ""))) for r in rows}
        in_db = set(
            conn.execute(
                "select external_ref, amount from lending.payments"
                " where (created_at at time zone 'UTC')::date = %s",
                (day,),
            ).fetchall()
        )
        assert in_file == in_db


def test_a_payment_duplicated_in_our_database_appears_once_in_the_file(files):
    # This is what reconciliation will catch in Phase 2: we have it twice, the processor once.
    conn, directory, days = files
    rows = [r for rs in good_files(directory, days).values() for r in rs]
    lines_per_txn = {}
    for r in rows:
        lines_per_txn[r["txn_id"]] = lines_per_txn.get(r["txn_id"], 0) + 1
    db_duplicates = answer_key(conn, "duplicate_payment") & set(lines_per_txn)
    assert db_duplicates  # there is something to reconcile
    file_duplicates = answer_key(conn, "file_duplicate_row")
    assert all(lines_per_txn[ref] == 1 for ref in db_duplicates - file_duplicates)


# ---------- every problem in the files is in the answer key, and nothing else ----------


def test_broken_files_match_the_answer_key(files):
    conn, directory, days = files
    broken = set()
    for day in days:
        try:
            read_strict(file_path(directory, day))
        except BrokenFile:
            broken.add(file_path(Path(), day).name)
    assert broken  # at least one broken file in 30 days
    assert broken == answer_key(conn, "file_broken")


def test_repeated_lines_match_the_answer_key(files):
    conn, directory, days = files
    repeated = set()
    for rows in good_files(directory, days).values():
        seen = set()
        for r in rows:
            if r["txn_id"] in seen:
                repeated.add(r["txn_id"])
            seen.add(r["txn_id"])
    in_good_files = {r["txn_id"] for rs in good_files(directory, days).values() for r in rs}
    assert repeated == answer_key(conn, "file_duplicate_row") & in_good_files


def test_blank_methods_match_the_answer_key(files):
    conn, directory, days = files
    rows = [r for rs in good_files(directory, days).values() for r in rs]
    blank = {r["txn_id"] for r in rows if r["method"] == ""}
    in_good_files = {r["txn_id"] for r in rows}
    assert blank == answer_key(conn, "file_blank_method") & in_good_files


# ---------- rewriting a day is safe ----------


def test_rewriting_a_day_gives_the_same_file_and_answer_key(files):
    conn, directory, days = files
    day = days[0]
    before_text = file_path(directory, day).read_text()
    (before_rows,) = conn.execute("select count(*) from sim_truth.injected_events").fetchone()

    write_processor_file(conn, day, directory, SEED)

    assert file_path(directory, day).read_text() == before_text
    assert conn.execute("select count(*) from sim_truth.injected_events").fetchone() == (
        before_rows,
    )
