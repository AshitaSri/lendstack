"""Shared pytest fixtures. Database tests run against a throwaway database per test.

If Postgres isn't running, database tests are SKIPPED locally (start it: `make up s=postgres`).
In CI we set REQUIRE_DB=1, so an unreachable database FAILS instead of silently skipping.
"""

import os
import uuid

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


@pytest.fixture
def empty_db(admin_conn):
    """A brand-new, empty database, dropped again after the test."""
    name = f"lendstack_test_{uuid.uuid4().hex[:8]}"
    quoted = sql.Identifier(name)  # safely quoted for use inside SQL text
    admin_conn.execute(sql.SQL("create database {}").format(quoted))
    try:
        with connect(dbname=name, autocommit=True) as conn:
            yield conn
    finally:
        admin_conn.execute(sql.SQL("drop database {} with (force)").format(quoted))


@pytest.fixture
def db(empty_db):
    """A throwaway database with all migrations applied."""
    migrate(empty_db)
    return empty_db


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


@pytest.fixture
def mongo_db(mongo_client):
    """A brand-new MongoDB database, dropped again after the test."""
    name = f"lendstack_test_{uuid.uuid4().hex[:8]}"
    yield mongo_client[name]
    mongo_client.drop_database(name)
