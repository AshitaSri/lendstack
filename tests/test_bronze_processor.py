"""Processor CSVs: checked against the contract, then loaded into bronze or quarantined.

The quarantine is SCORED against the simulator's answer key: every broken file must be caught,
and no good file may be quarantined by mistake.
"""

from datetime import date

import pytest
from pyiceberg.expressions import EqualTo

from ingestion.bronze_processor import TABLE_NAME, check_contract, file_name, ingest_day
from ingestion.landing import MemoryLanding
from simulator.business_day import run_days
from simulator.loan_book import build_loan_book, load_loan_book

START = date(2026, 1, 1)
SEED = 42
DAYS = 15

HEADER = "txn_id,loan_no,paid_on,amount,method"
LINE_1 = 'TXN-1,LN-00000001,01/05/2026,"$1,896.20",ACH'
LINE_2 = 'TXN-2,LN-00000002,01/05/2026,"$612.00",CARD'
TRAILER_2 = 'TRAILER,2,,"$2,508.20",'


def csv_text(*lines: str) -> str:
    return "\n".join(lines) + "\n"


# ---------- the contract ----------


def test_a_good_file_passes():
    assert check_contract(csv_text(HEADER, LINE_1, LINE_2, TRAILER_2)) == []


def test_an_empty_day_passes():
    """A quiet day: no payments, but a correct "0 lines" trailer. Empty is not broken."""
    assert check_contract(csv_text(HEADER, 'TRAILER,0,,"$0.00",')) == []


def test_a_missing_column_fails():
    broken = csv_text("txn_id,loan_no,paid_on,method", "TXN-1,LN-00000001,01/05/2026,ACH")
    assert check_contract(broken) == ["header is not txn_id,loan_no,paid_on,amount,method"]


def test_a_cut_off_file_fails():
    assert check_contract(csv_text(HEADER, LINE_1, "TXN-2,LN-000")) == [
        "no TRAILER line: the file is incomplete (cut off)"
    ]


def test_a_trailer_count_that_does_not_match_fails():
    wrong_count = 'TRAILER,3,,"$2,508.20",'  # says 3 lines, but there are 2
    problems = check_contract(csv_text(HEADER, LINE_1, LINE_2, wrong_count))
    assert len(problems) == 1 and "3" in problems[0] and "2" in problems[0]


@pytest.mark.parametrize(
    "bad_line",
    [
        'TXN-1,LN-00000001,2026-01-05,"$1,896.20",ACH',  # date in the wrong format
        "TXN-1,LN-00000001,01/05/2026,lots,ACH",  # amount is not a number
        "TXN-1,LN-00000001,01/05/2026",  # too few fields
    ],
)
def test_a_bad_line_fails(bad_line):
    trailer = 'TRAILER,1,,"$0.00",'
    assert check_contract(csv_text(HEADER, bad_line, trailer)) != []


def test_row_level_mess_does_not_quarantine_the_file():
    blank_method = 'TXN-1,LN-00000001,01/05/2026,"$1,896.20",'
    repeated = csv_text(HEADER, blank_method, blank_method, 'TRAILER,2,,"$3,792.40",')
    assert check_contract(repeated) == []  # silver deals with these, not the contract


# ---------- 15 nights: land, check, load or quarantine ----------


@pytest.fixture(scope="module")
def nights(shared_db, shared_catalog, tmp_path_factory):
    inbox = tmp_path_factory.mktemp("processor_inbox")
    landing = MemoryLanding()
    load_loan_book(shared_db, build_loan_book(seed=SEED, start_date=START, n_loans=300))
    results = {}
    for _ in range(DAYS):
        (summary,) = run_days(shared_db, 1, SEED, START, messy=True, processor_dir=inbox)
        results[summary.day] = ingest_day(summary.day, inbox, landing, shared_catalog)
    return shared_db, shared_catalog, inbox, landing, results


def bronze_rows(catalog, day: date) -> list[dict]:
    table = catalog.load_table(f"bronze.{TABLE_NAME}")
    return table.scan(row_filter=EqualTo("_load_date", day.isoformat())).to_arrow().to_pylist()


def test_quarantine_catches_exactly_the_broken_files_in_the_answer_key(nights):
    pg, _, _, _, results = nights
    answer_key = {
        k
        for (k,) in pg.execute(
            "select record_key from sim_truth.injected_events where kind = 'file_broken'"
        )
    }
    quarantined = {file_name(day) for day, r in results.items() if r["status"] == "quarantined"}
    assert answer_key, "the simulation should have produced some broken files"
    assert quarantined == answer_key  # every broken file caught, no good file quarantined


def test_good_files_are_loaded_line_for_line_as_text(nights):
    _, catalog, inbox, _, results = nights
    for day, result in results.items():
        if result["status"] != "loaded":
            continue
        lines = (inbox / file_name(day)).read_text().splitlines()[1:-1]  # no header, no trailer
        rows = sorted(bronze_rows(catalog, day), key=lambda r: r["_line_number"])
        assert len(rows) == len(lines) == result["rows"]  # a quiet day may have 0 payments
        assert all(row["amount"].startswith("$") for row in rows)  # raw text, as received


def test_a_quarantined_day_loads_nothing_and_keeps_the_file_and_the_reason(nights):
    _, catalog, inbox, landing, results = nights
    day = next(d for d, r in results.items() if r["status"] == "quarantined")
    name = file_name(day)
    assert bronze_rows(catalog, day) == []
    assert landing.get_bytes(f"quarantine/processor/{name}") == (inbox / name).read_bytes()
    reason = landing.get_json(f"quarantine/processor/{name}.reason.json")
    assert reason["problems"] == results[day]["problems"] != []


def test_every_file_gets_a_raw_copy_good_or_broken(nights):
    _, _, _, landing, results = nights
    assert {f"processor/{file_name(d)}" for d in results} <= set(landing.list_keys("processor/"))


def test_reloading_a_good_day_gives_identical_rows(nights):
    _, catalog, inbox, landing, results = nights
    day = next(d for d, r in results.items() if r["status"] == "loaded")
    before = sorted(map(str, bronze_rows(catalog, day)))
    ingest_day(day, inbox, landing, catalog)
    assert sorted(map(str, bronze_rows(catalog, day))) == before


def test_a_file_that_never_arrived_is_reported(nights, tmp_path):
    _, catalog, _, landing, _ = nights
    result = ingest_day(date(2026, 3, 2), tmp_path, landing, catalog)
    assert result["status"] == "missing"
