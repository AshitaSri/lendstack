"""The lakehouse works end to end: catalog in Postgres + files in RustFS + PyIceberg.

Each test gets a throwaway catalog database and bucket, removed afterwards.
"""

import uuid

import pyarrow as pa
import pytest
from psycopg import sql

from ingestion.catalog import get_catalog
from ingestion.landing import S3Landing
from simulator.db import connect

ROWS = pa.table({"id": pa.array([1, 2, 3], pa.int64()), "fruit": ["apple", "banana", "cherry"]})


@pytest.fixture
def catalog(admin_conn, s3_landing):
    name = f"iceberg_test_{uuid.uuid4().hex[:8]}"
    bucket = f"lake-{uuid.uuid4().hex[:8]}"
    yield get_catalog(db_name=name, bucket=bucket)
    store = S3Landing(bucket=bucket, client=s3_landing.s3)
    for key in store.list_keys():
        store.s3.delete_object(Bucket=bucket, Key=key)
    store.s3.delete_bucket(Bucket=bucket)
    admin_conn.execute(sql.SQL("drop database {} with (force)").format(sql.Identifier(name)))


def test_write_then_read_back(catalog):
    catalog.create_namespace("sandbox")
    table = catalog.create_table("sandbox.hello", schema=ROWS.schema)
    table.append(ROWS)
    assert table.scan().to_arrow().sort_by("id").to_pylist() == ROWS.to_pylist()


def test_time_travel_shows_the_table_as_it_was(catalog):
    catalog.create_namespace("sandbox")
    table = catalog.create_table("sandbox.hello", schema=ROWS.schema)
    table.append(ROWS)
    first = table.current_snapshot().snapshot_id
    table.append(ROWS)
    assert table.scan().to_arrow().num_rows == 6
    assert table.scan(snapshot_id=first).to_arrow().num_rows == 3


def test_another_reader_sees_the_same_table_through_the_catalog(catalog):
    catalog.create_namespace("sandbox")
    catalog.create_table("sandbox.hello", schema=ROWS.schema).append(ROWS)
    # A second, independent connection: it only knows the catalog, nothing else.
    same_catalog = get_catalog(db_name=catalog.engine.url.database, bucket=_bucket(catalog))
    assert same_catalog.load_table("sandbox.hello").scan().to_arrow().num_rows == 3


def _bucket(catalog) -> str:
    return catalog.properties["warehouse"].removeprefix("s3://")


def test_catalog_lives_in_its_own_database_not_the_lending_one(catalog):
    with connect() as conn:
        (tables,) = conn.execute(
            "select count(*) from information_schema.tables where table_name like 'iceberg_%'"
        ).fetchone()
    assert tables == 0
