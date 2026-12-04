"""The payment processor's daily CSV: check it against the contract, then load or quarantine.

Run:  make bronze-processor day=2026-01-05

Every night, for the processor's file of that day:
1. Keep a raw copy in the landing zone, always (good or broken): landing/processor/<file>
2. Check the file against the CONTRACT (the format agreed with the processor):
   - the header is exactly the agreed 5 columns
   - the last line is a TRAILER, and its count matches the number of payment lines
   - every line has 5 fields, a MM/DD/YYYY date and a "$1,234.56" amount
3. Broken (file-level problem)  -> QUARANTINE: don't load anything for that day; store the file
                                   and the reasons in landing/quarantine/processor/
   OK                           -> load every line into bronze.processor_payments, as text,
                                   exactly as received (repeated lines and blanks included:
                                   row-level mess is silver's job)

The contract is written out here on purpose, NOT imported from the simulator's code: a
consumer checks a file against what was agreed, not against the producer's own code.
"""

import csv
import io
import sys
import warnings
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pyarrow as pa
from pyiceberg.catalog import Catalog
from pyiceberg.expressions import EqualTo

from ingestion.bronze_postgres import get_or_create
from ingestion.catalog import get_catalog
from ingestion.landing import S3Landing
from simulator import settings

# ---------- the contract: what the processor agreed to send ----------

CONTRACT_COLUMNS = ["txn_id", "loan_no", "paid_on", "amount", "method"]
DATE_FORMAT = "%m/%d/%Y"  # e.g. 01/05/2026

TABLE_NAME = "processor_payments"
SCHEMA = pa.schema(
    [
        *[(column, pa.string()) for column in CONTRACT_COLUMNS],  # raw text, as received
        ("_line_number", pa.int32()),
        ("_file", pa.string()),
        ("_load_date", pa.date32()),
        ("_source", pa.string()),
    ]
)


def parse_amount(text: str) -> Decimal:
    """'$1,234.56' -> Decimal('1234.56'); raises ValueError if it isn't a valid amount."""
    try:
        return Decimal(text.removeprefix("$").replace(",", ""))
    except InvalidOperation as exc:
        raise ValueError(f"not an amount: {text!r}") from exc


def check_contract(text: str) -> list[str]:
    """Every way `text` breaks the contract. An empty list means the file is OK to load."""
    lines = text.splitlines()
    if not lines or lines[0] != ",".join(CONTRACT_COLUMNS):
        return [f"header is not {','.join(CONTRACT_COLUMNS)}"]
    rows = list(csv.reader(lines[1:]))
    if not rows or rows[-1][0] != "TRAILER":
        return ["no TRAILER line: the file is incomplete (cut off)"]

    *payment_rows, trailer = rows
    problems = []

    expected = int(trailer[1])  # what the trailer claims
    if expected != len(payment_rows):  # what the file actually has
        problems.append(
            f"trailer says {expected} lines, but the file has {len(payment_rows)} lines"
        )

    for line_number, row in enumerate(payment_rows, start=2):
        if len(row) != len(CONTRACT_COLUMNS):
            problems.append(
                f"line {line_number}: {len(row)} fields, expected {len(CONTRACT_COLUMNS)}"
            )
            continue
        try:
            datetime.strptime(row[2], DATE_FORMAT)
            parse_amount(row[3])
        except ValueError as exc:
            problems.append(f"line {line_number}: {exc}")
    return problems


# ---------- one day: land, check, then load or quarantine ----------


def file_name(day: date) -> str:
    return f"payments_{day.isoformat()}.csv"


def ingest_day(day: date, inbox: Path, landing, catalog: Catalog) -> dict:
    """Returns {"status": "loaded" | "quarantined" | "missing", "rows": int, "problems": [...]}."""
    name = file_name(day)
    path = inbox / name
    if not path.exists():
        return {"status": "missing", "rows": 0, "problems": [f"{name} did not arrive"]}

    raw = path.read_bytes()
    landing.put_bytes(f"processor/{name}", raw, "text/csv")  # 1. always keep the raw copy

    text = raw.decode("utf-8", errors="replace")
    problems = check_contract(text)  # 2. check the contract
    if problems:  # 3a. quarantine
        landing.put_bytes(f"quarantine/processor/{name}", raw, "text/csv")
        landing.put_json(
            f"quarantine/processor/{name}.reason.json",
            {"file": name, "day": day.isoformat(), "problems": problems},
        )
        return {"status": "quarantined", "rows": 0, "problems": problems}

    payment_rows = list(csv.DictReader(io.StringIO(text)))[:-1]  # 3b. load (without the trailer)
    rows = [
        {**row, "_line_number": n, "_file": name, "_load_date": day, "_source": "processor.sftp"}
        for n, row in enumerate(payment_rows, start=2)
    ]
    table = get_or_create(catalog, TABLE_NAME, SCHEMA)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "Delete operation did not match any records")
        table.overwrite(
            pa.Table.from_pylist(rows, schema=SCHEMA),
            overwrite_filter=EqualTo("_load_date", day.isoformat()),
        )
    return {"status": "loaded", "rows": len(rows), "problems": []}


def main(argv: list[str] | None = None) -> int:
    day = date.fromisoformat((argv or sys.argv[1:])[0])
    result = ingest_day(day, settings.PROCESSOR_DIR, S3Landing(), get_catalog())
    print(f"{file_name(day)}: {result['status']}, {result['rows']} rows")
    for problem in result["problems"][:5]:
        print("  -", problem)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
