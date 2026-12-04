"""FRED and CFPB: landing files -> bronze, each file loaded exactly once, every copy kept."""

import json

import pytest

from ingestion.bronze_landing import CFPB, FRED, fetched_at, load_file, load_new_files, new_files
from ingestion.bronze_postgres import get_or_create
from ingestion.landing import MemoryLanding

FIRST = "fred/MORTGAGE30US/fetched=2026-12-02T06-57-57Z.json"
SECOND = "fred/MORTGAGE30US/fetched=2026-12-02T06-58-02Z.json"


def obs(day: str, value: str) -> dict:
    return {
        "date": day,
        "value": value,
        "realtime_start": "2026-12-02",
        "realtime_end": "2026-12-02",
    }


@pytest.fixture
def landing():
    store = MemoryLanding()
    store.put_json(FIRST, {"observations": [obs("2026-11-18", "7.30"), obs("2026-11-25", "7.21")]})
    store.put_json(SECOND, {"observations": [obs("2026-11-25", "7.19")]})  # a revised value!
    store.put_json("fred/_state.json", {"MORTGAGE30US": "2026-11-25"})  # bookmark, not data
    complaint = {
        "complaint_id": 101,
        "product": "Mortgage",
        "date_received": "2026-11-03T10:00:00.000Z",
        "issue": "Trouble during payment process",
    }
    store.put_json(
        "cfpb/mortgage/received=2026-11-01_2026-11-07/fetched=2026-12-03T09-00-00Z.json",
        {"complaints": [complaint]},
    )
    store.put_json(
        "cfpb/mortgage/received=2026-11-01_2026-11-07/fetched=2026-12-03T10-00-00Z.json",
        {"complaints": [complaint]},
    )
    return store


def bronze(catalog, source) -> list[dict]:
    return catalog.load_table(f"bronze.{source.table}").scan().to_arrow().to_pylist()


# ---------- picking the new files ----------


def test_only_files_not_yet_loaded_are_picked_in_order():
    assert new_files(["a", "b", "c", "d"], {"b", "d"}) == ["a", "c"]
    assert new_files(["a", "b"], {"a", "b"}) == []
    assert new_files(["a", "b"], set()) == ["a", "b"]


def test_the_download_time_comes_from_the_file_name():
    assert fetched_at(FIRST).isoformat() == "2026-12-02T06:57:57+00:00"


# ---------- FRED ----------


def test_every_copy_of_every_value_is_kept_with_its_file(landing, iceberg_catalog):
    assert load_new_files(landing, iceberg_catalog, FRED) == {"files": 2, "rows": 3}
    nov_25 = sorted(
        (r["_file"], r["value"]) for r in bronze(iceberg_catalog, FRED) if r["date"] == "2026-11-25"
    )
    assert nov_25 == [(FIRST, "7.21"), (SECOND, "7.19")]  # original and revision, side by side


def test_the_bookmark_file_is_not_loaded_as_data(landing, iceberg_catalog):
    load_new_files(landing, iceberg_catalog, FRED)
    assert "fred/_state.json" not in {r["_file"] for r in bronze(iceberg_catalog, FRED)}


def test_a_second_run_loads_nothing_new(landing, iceberg_catalog):
    load_new_files(landing, iceberg_catalog, FRED)
    assert load_new_files(landing, iceberg_catalog, FRED) == {"files": 0, "rows": 0}
    assert len(bronze(iceberg_catalog, FRED)) == 3


def test_a_new_download_is_picked_up_next_time(landing, iceberg_catalog):
    load_new_files(landing, iceberg_catalog, FRED)
    third = "fred/MORTGAGE30US/fetched=2026-12-03T06-00-00Z.json"
    landing.put_json(third, {"observations": [obs("2026-12-02", "7.15")]})
    assert load_new_files(landing, iceberg_catalog, FRED) == {"files": 1, "rows": 1}


def test_reloading_a_file_replaces_its_rows(landing, iceberg_catalog):
    load_new_files(landing, iceberg_catalog, FRED)
    table = get_or_create(iceberg_catalog, FRED.table, FRED.schema)
    load_file(landing, table, FRED, FIRST)
    assert len(bronze(iceberg_catalog, FRED)) == 3


def test_missing_values_are_kept_raw(iceberg_catalog):
    store = MemoryLanding()
    store.put_json(FIRST, {"observations": [obs("2026-11-27", ".")]})
    load_new_files(store, iceberg_catalog, FRED)
    assert bronze(iceberg_catalog, FRED)[0]["value"] == "."


# ---------- CFPB ----------


def test_complaints_keep_key_columns_and_the_full_record(landing, iceberg_catalog):
    assert load_new_files(landing, iceberg_catalog, CFPB) == {"files": 2, "rows": 2}
    rows = bronze(iceberg_catalog, CFPB)
    assert {r["complaint_id"] for r in rows} == {"101"}  # the same complaint, downloaded twice
    assert json.loads(rows[0]["payload"])["issue"] == "Trouble during payment process"
