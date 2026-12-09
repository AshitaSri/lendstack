"""Tests for the lakehouse clean-up (ingestion/lakehouse_cleanup.py).

The story in every test: a small bronze table with two days, where day 1 was re-run once.
So day 1 has an OLD copy (only old versions use it) and a NEW copy (the current version uses it).
"""

import warnings
from datetime import UTC, date, datetime, timedelta

import pyarrow as pa
import pytest
from pyiceberg.expressions import EqualTo

from ingestion.bronze_postgres import get_or_create
from ingestion.lakehouse_cleanup import (
    StoredFile,
    clean_namespace,
    clean_table,
    find_orphans,
    list_stored_files,
    normalize,
)

SCHEMA = pa.schema(
    [("payment_id", pa.int64()), ("amount", pa.int64()), ("_load_date", pa.date32())]
)
DAY_1, DAY_2 = date(2026, 1, 1), date(2026, 1, 2)
LATER = timedelta(days=8)  # "8 days from now": every version written by the test is then old


def load_day(table, day: date, ids: list[int]) -> None:
    rows = pa.table(
        {"payment_id": ids, "amount": [100] * len(ids), "_load_date": [day] * len(ids)},
        schema=SCHEMA,
    )
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "Delete operation did not match any records")
        table.overwrite(rows, overwrite_filter=EqualTo("_load_date", day.isoformat()))


def current_files(table) -> set[str]:
    return {normalize(task.file.file_path) for task in table.scan().plan_files()}


def rows(table) -> list[dict]:
    return sorted(table.scan().to_arrow().to_pylist(), key=lambda r: r["payment_id"])


@pytest.fixture
def payments(iceberg_catalog):
    """bronze.payments: day 1 loaded, day 2 loaded, then day 1 re-run (same rows, new file)."""
    table = get_or_create(iceberg_catalog, "payments", SCHEMA)
    load_day(table, DAY_1, [1, 2, 3])
    old_day_1 = current_files(table)
    load_day(table, DAY_2, [4, 5])
    load_day(table, DAY_1, [1, 2, 3])  # the re-run
    return table, old_day_1


# --- the decision rule on its own (no services needed) -------------------------------------------

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def stored(path: str, age: timedelta) -> StoredFile:
    return StoredFile(path=path, size=10, last_modified=NOW - age)


def test_find_orphans_picks_only_old_files_that_nothing_uses():
    used_old = stored("s3://lake/t/data/used.parquet", timedelta(days=30))
    unused_old = stored("s3://lake/t/data/replaced.parquet", timedelta(days=30))
    unused_new = stored("s3://lake/t/data/in-flight.parquet", timedelta(minutes=5))
    keep = {used_old.path}

    orphans = find_orphans([used_old, unused_old, unused_new], keep, NOW - timedelta(days=1))

    assert orphans == [unused_old]


def test_find_orphans_with_nothing_to_delete():
    used = stored("s3://lake/t/data/used.parquet", timedelta(days=30))
    assert find_orphans([used], {used.path}, NOW - timedelta(days=1)) == []


def test_normalize_gives_one_spelling_per_path():
    assert normalize("s3://lake//bronze/x.parquet") == "s3://lake/bronze/x.parquet"
    assert normalize("s3a://lake/bronze/x.parquet") == "s3://lake/bronze/x.parquet"


# --- against a real Iceberg table on RustFS ------------------------------------------------------


def test_recent_versions_are_kept(payments, s3_client):
    table, _ = payments
    versions = len(table.metadata.snapshots)

    result = clean_table(table, "payments", s3_client, now=datetime.now(UTC))

    assert result.versions_before == result.versions_after == versions
    assert result.files_deleted == 0


def test_dry_run_reports_but_deletes_nothing(payments, s3_client):
    table, _ = payments
    versions = len(table.metadata.snapshots)
    files = list_stored_files(s3_client, table.location())

    result = clean_table(table, "payments", s3_client, now=datetime.now(UTC) + LATER, dry_run=True)

    assert result.files_deleted > 0
    assert len(table.metadata.snapshots) == versions
    assert list_stored_files(s3_client, table.location()) == files


def test_old_versions_and_their_files_are_removed(payments, s3_client):
    table, old_day_1 = payments
    before = rows(table)

    result = clean_table(table, "payments", s3_client, now=datetime.now(UTC) + LATER)

    stored_paths = {f.path for f in list_stored_files(s3_client, table.location())}
    assert result.versions_after == 1  # only the current version is left
    assert len(table.metadata.snapshots) == 1
    assert not old_day_1 & stored_paths  # the replaced copy of day 1 is gone
    assert current_files(table) <= stored_paths  # every file the table reads is still there
    assert rows(table) == before  # the data itself didn't change


def test_table_still_works_after_cleanup(payments, s3_client, iceberg_catalog):
    table, _ = payments
    clean_table(table, "payments", s3_client, now=datetime.now(UTC) + LATER)

    reloaded = iceberg_catalog.load_table("bronze.payments")  # fresh from the catalog
    load_day(reloaded, DAY_2, [4, 5, 6])  # the next load / re-run still works

    assert [r["payment_id"] for r in rows(reloaded)] == [1, 2, 3, 4, 5, 6]


def test_unused_files_younger_than_the_safety_margin_are_kept(payments, s3_client):
    table, old_day_1 = payments
    bucket_and_key = table.location().removeprefix("s3://") + "/data/in-flight.parquet"
    bucket, key = bucket_and_key.split("/", 1)
    s3_client.put_object(Bucket=bucket, Key=key, Body=b"a load that has not committed yet")

    # keep=0: every older version expires now; but every file is minutes old (< 1 day margin)
    result = clean_table(table, "payments", s3_client, now=datetime.now(UTC), keep=timedelta(0))

    stored_paths = {f.path for f in list_stored_files(s3_client, table.location())}
    assert result.versions_after == 1
    assert result.files_deleted == 0
    assert f"s3://{bucket}/{key}" in stored_paths
    assert old_day_1 <= stored_paths


def test_cleanup_is_safe_to_rerun(payments, s3_client, iceberg_catalog):
    table, _ = payments
    later = datetime.now(UTC) + LATER
    first = clean_namespace(iceberg_catalog, s3_client, now=later)
    second = clean_namespace(iceberg_catalog, s3_client, now=later)

    assert first[0].files_deleted > 0
    assert second[0].versions_before == second[0].versions_after == 1
    assert second[0].files_deleted == 0
