"""Shared pytest fixtures. Database tests run against a throwaway database per test.

If Postgres isn't running, database tests are SKIPPED locally (start it: `make up s=postgres`).
In CI we set REQUIRE_DB=1, so an unreachable database FAILS instead of silently skipping.
"""

import os
import uuid
from contextlib import contextmanager

import psycopg
import pytest
from psycopg import sql
from pymongo.errors import PyMongoError

from simulator.db import connect
from simulator.migrate import migrate
from simulator.mongo import connect_mongo


@pytest.fixture(scope="session")
def admin_conn():
    try:
        conn = connect(dbname="postgres", autocommit=True, connect_timeout=3)
    except (psycopg.OperationalError, RuntimeError) as exc:
        if os.environ.get("REQUIRE_DB") == "1":
            raise
        pytest.skip(f"Postgres not reachable ({exc.__class__.__name__}): run `make up s=postgres`")
    yield conn
    conn.close()


@contextmanager
def throwaway_database(admin_conn):
    """Create a brand-new, empty database; drop it again afterwards."""
    name = f"lendstack_test_{uuid.uuid4().hex[:8]}"
    quoted = sql.Identifier(name)  # safely quoted for use inside SQL text
    admin_conn.execute(sql.SQL("create database {}").format(quoted))
    try:
        with connect(dbname=name, autocommit=True) as conn:
            yield conn
    finally:
        admin_conn.execute(sql.SQL("drop database {} with (force)").format(quoted))


@pytest.fixture
def empty_db(admin_conn):
    """A brand-new, empty database, dropped again after the test."""
    with throwaway_database(admin_conn) as conn:
        yield conn


@pytest.fixture
def db(empty_db):
    """A throwaway database with all migrations applied."""
    migrate(empty_db)
    return empty_db


@pytest.fixture(scope="module")
def shared_db(admin_conn):
    """Like `db`, but shared by all tests in one file (for slow setups the tests only read)."""
    with throwaway_database(admin_conn) as conn:
        migrate(conn)
        yield conn


@pytest.fixture(scope="session")
def mongo_client():
    try:
        client = connect_mongo(serverSelectionTimeoutMS=2000)
        client.admin.command("ping")
    except (PyMongoError, RuntimeError) as exc:
        if os.environ.get("REQUIRE_DB") == "1":
            raise
        pytest.skip(f"MongoDB not reachable ({exc.__class__.__name__}): run `make up s=mongo`")
    yield client
    client.close()


@pytest.fixture(scope="module")
def shared_mongo_db(mongo_client):
    """Like `mongo_db`, but shared by all tests in one file."""
    name = f"lendstack_test_{uuid.uuid4().hex[:8]}"
    yield mongo_client[name]
    mongo_client.drop_database(name)


@pytest.fixture
def mongo_db(mongo_client):
    """A brand-new MongoDB database, dropped again after the test."""
    name = f"lendstack_test_{uuid.uuid4().hex[:8]}"
    yield mongo_client[name]
    mongo_client.drop_database(name)


@pytest.fixture(scope="session")
def s3_client():
    """A boto3 S3 client for the local RustFS (skips tests if RustFS isn't running)."""
    import boto3
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        client = boto3.client(
            "s3",
            endpoint_url=os.environ.get("S3_ENDPOINT", "http://localhost:9000"),
            aws_access_key_id=os.environ["RUSTFS_ACCESS_KEY"],
            aws_secret_access_key=os.environ["RUSTFS_SECRET_KEY"],
            region_name="us-east-1",
            config=Config(connect_timeout=2, retries={"max_attempts": 1}),
        )
        client.list_buckets()
    except (BotoCoreError, ClientError, KeyError) as exc:
        if os.environ.get("REQUIRE_DB") == "1":
            raise
        pytest.skip(f"RustFS not reachable ({exc.__class__.__name__}): run `make up s=rustfs`")
    return client


def empty_and_delete_bucket(client, bucket: str) -> None:
    from ingestion.landing import S3Landing

    store = S3Landing(bucket=bucket, client=client)
    for key in store.list_keys():
        client.delete_object(Bucket=bucket, Key=key)
    client.delete_bucket(Bucket=bucket)


@pytest.fixture
def s3_landing(s3_client):
    """A real S3Landing on RustFS, in a throwaway bucket that is emptied and deleted after."""
    from ingestion.landing import S3Landing

    bucket = f"test-{uuid.uuid4().hex[:8]}"
    yield S3Landing(bucket=bucket, client=s3_client)
    empty_and_delete_bucket(s3_client, bucket)


@contextmanager
def throwaway_lakehouse(admin_conn, s3_client):
    """A lakehouse with its own catalog database and bucket, removed afterwards."""
    from ingestion.catalog import get_catalog

    name = f"iceberg_test_{uuid.uuid4().hex[:8]}"
    bucket = f"lake-{uuid.uuid4().hex[:8]}"
    try:
        yield get_catalog(db_name=name, bucket=bucket)
    finally:
        empty_and_delete_bucket(s3_client, bucket)
        admin_conn.execute(sql.SQL("drop database {} with (force)").format(sql.Identifier(name)))


@pytest.fixture
def iceberg_catalog(admin_conn, s3_client):
    with throwaway_lakehouse(admin_conn, s3_client) as catalog:
        yield catalog


@pytest.fixture(scope="module")
def shared_catalog(admin_conn, s3_client):
    """Like `iceberg_catalog`, but shared by all tests in one file."""
    with throwaway_lakehouse(admin_conn, s3_client) as catalog:
        yield catalog
