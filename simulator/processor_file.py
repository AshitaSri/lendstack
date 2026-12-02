"""The payment processor's daily settlement file (CSV): an OUTSIDE company's format.

Each business day the processor sends one file listing the payments it settled that day
(= the payments our database recorded that day), each payment ONCE:

    txn_id,loan_no,paid_on,amount,method
    TXN-3f9a0c1d2e4b,LN-00000042,01/05/2026,"$1,896.20",ACH
    ...
    TRAILER,1342,,"$2,512,733.10",

The last line is a TRAILER (like real bank files): how many lines and the total amount. A file
without a correct trailer was cut short. Without it, a file cut exactly between two lines would
look complete.

Its format is not ours: other column names, US dates, money as text with "$" and commas.
On top of that, the file is sometimes messy, on purpose and seeded:
- a line repeated (1 % of lines)                         -> answer key: file_duplicate_row
- a line with an empty payment method (1 % of lines)     -> answer key: file_blank_method
- a broken file (~1 in 15 days): a missing column, or    -> answer key: file_broken
  cut off in the middle of a line

Writing a day's file again gives the same file and the same answer-key rows (idempotent).

Run:  make sim-run days=30    (writes a file per day to data/processor/)
"""

import csv
import io
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg

from simulator import settings
from simulator.db import connect, insert_rows
from simulator.fake_data import rng_for
from simulator.mess import truth_row

COLUMNS = ["txn_id", "loan_no", "paid_on", "amount", "method"]
DUPLICATE_ROW_CHANCE = 0.01
BLANK_METHOD_CHANCE = 0.01
BROKEN_FILE_CHANCE = 1 / 15
FILE_KINDS = ("file_duplicate_row", "file_blank_method", "file_broken")

SETTLED_TODAY = """
    select distinct on (p.external_ref)
           p.external_ref, l.loan_number, p.payment_date, p.amount, p.payment_method
    from lending.payments p join lending.loans l using (loan_id)
    where (p.created_at at time zone 'UTC')::date = %s
    order by p.external_ref
"""


def file_path(out_dir: Path, day: date) -> Path:
    return out_dir / f"payments_{day.isoformat()}.csv"


def to_processor_format(external_ref, loan_number, paid_on, amount, method) -> dict:
    """One payment in the processor's own format."""
    return {
        "txn_id": external_ref,
        "loan_no": loan_number,
        "paid_on": paid_on.strftime("%m/%d/%Y"),
        "amount": f"${amount:,.2f}",
        "method": method.upper(),
    }


def trailer(lines: list[dict]) -> dict:
    """The control line: number of payment lines and their total, in the processor's format."""
    total = sum(Decimal(line["amount"].lstrip("$").replace(",", "")) for line in lines)
    return {"txn_id": "TRAILER", "loan_no": str(len(lines)), "amount": f"${total:,.2f}"}


def build_file(seed: int, day: date, payments: list[tuple]) -> tuple[str, list[dict]]:
    """The file's text for `day`, plus the answer-key rows for every problem put into it."""
    lines, truth = [], []
    for payment in payments:
        line = to_processor_format(*payment)
        rng = rng_for(seed, "file-row", line["txn_id"])
        if rng.random() < BLANK_METHOD_CHANCE:
            line["method"] = ""
            truth.append(truth_row(day, "file_blank_method", "processor_file", line["txn_id"]))
        lines.append(line)
        if rng.random() < DUPLICATE_ROW_CHANCE:
            lines.append(dict(line))
            truth.append(truth_row(day, "file_duplicate_row", "processor_file", line["txn_id"]))

    columns = list(COLUMNS)
    rng = rng_for(seed, "file", day)
    broken = rng.random() < BROKEN_FILE_CHANCE
    how = rng.choice(["missing_column", "cut_off"]) if broken else None
    if how == "missing_column":
        columns.remove("amount")

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(lines)
    writer.writerow(trailer(lines))
    text = buffer.getvalue()

    if how == "cut_off":
        text = text[: int(len(text) * 0.6)]  # stops in the middle of a line
    if broken:
        truth.append(
            truth_row(day, "file_broken", "processor_file", file_path(Path(), day).name, how=how)
        )
    return text, truth


def write_processor_file(
    conn: psycopg.Connection, day: date, out_dir: Path, seed: int = settings.SEED
) -> Path:
    """Write `day`'s file and record its problems in the answer key. Safe to run again."""
    payments = conn.execute(SETTLED_TODAY, (day,)).fetchall()
    text, truth = build_file(seed, day, payments)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = file_path(out_dir, day)
    path.write_text(text)
    with conn.transaction():
        conn.execute(
            "delete from sim_truth.injected_events where simulated_day = %s and kind = any(%s)",
            (day, list(FILE_KINDS)),
        )
        insert_rows(conn, "injected_events", truth, schema="sim_truth")
    return path


def main(argv: list[str] | None = None) -> int:
    """Rewrite the file for one day: python -m simulator.processor_file 2026-01-05"""
    day = date.fromisoformat((argv or sys.argv[1:])[0])
    with connect(autocommit=True) as conn:
        print(write_processor_file(conn, day, settings.PROCESSOR_DIR))
    return 0


if __name__ == "__main__":
    sys.exit(main())
