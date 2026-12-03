"""The lakehouse catalog: the "front desk" that knows which Iceberg tables exist.

- Catalog: PyIceberg's SqlCatalog, kept in its own small Postgres database, `iceberg_catalog`.
  No extra container (Docker is at its memory budget). See ADR 0005.
- Files: each table's data (Parquet) and metadata (JSON/Avro) live in the RustFS bucket
  `lakehouse`, e.g. s3://lakehouse/bronze/payments/...

Every tool (PyIceberg now, Spark and Trino later) asks the catalog where a table's current
metadata file is, so they all see the same table.
"""

import os
from urllib.parse import quote_plus

from psycopg import sql
from pyiceberg.catalog.sql import SqlCatalog

from ingestion.landing import S3Landing
from simulator.db import connect

CATALOG_DB = "iceberg_catalog"
WAREHOUSE_BUCKET = "lakehouse"


def ensure_database(name: str) -> None:
    """Create the catalog's Postgres database if it doesn't exist yet."""
    with connect(dbname="postgres", autocommit=True) as conn:
        exists = conn.execute("select 1 from pg_database where datname = %s", (name,)).fetchone()
        if not exists:
            conn.execute(sql.SQL("create database {}").format(sql.Identifier(name)))


def get_catalog(db_name: str = CATALOG_DB, bucket: str = WAREHOUSE_BUCKET) -> SqlCatalog:
    ensure_database(db_name)
    S3Landing(bucket=bucket)  # creates the bucket if it doesn't exist yet
    user = os.environ.get("POSTGRES_USER", "lendstack")
    password = quote_plus(os.environ["POSTGRES_PASSWORD"])
    host = os.environ.get("POSTGRES_HOST", "localhost")
    port = os.environ.get("POSTGRES_PORT", "5432")
    return SqlCatalog(
        "lendstack",
        uri=f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{db_name}",
        warehouse=f"s3://{bucket}",
        **{
            "s3.endpoint": os.environ.get("S3_ENDPOINT", "http://localhost:9000"),
            "s3.access-key-id": os.environ["RUSTFS_ACCESS_KEY"],
            "s3.secret-access-key": os.environ["RUSTFS_SECRET_KEY"],
            "s3.region": "us-east-1",
        },
    )
