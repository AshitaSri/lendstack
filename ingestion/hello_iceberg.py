"""Hello Iceberg: a tiny demo table that shows what Iceberg does. Run: make hello-iceberg

1. create the table sandbox.hello
2. write 3 rows        -> snapshot 1
3. write 3 more rows   -> snapshot 2
4. read it now (6 rows), and "as it was" at snapshot 1 (3 rows): time travel
5. list the actual files Iceberg created in RustFS
"""

import pyarrow as pa

from ingestion.catalog import WAREHOUSE_BUCKET, get_catalog
from ingestion.landing import S3Landing

ROWS = pa.table(
    {
        "id": pa.array([1, 2, 3], pa.int64()),
        "fruit": pa.array(["apple", "banana", "cherry"], pa.string()),
    }
)


def main() -> int:
    catalog = get_catalog()
    catalog.create_namespace_if_not_exists("sandbox")
    if catalog.table_exists("sandbox.hello"):
        catalog.purge_table("sandbox.hello")  # start fresh every time
    table = catalog.create_table("sandbox.hello", schema=ROWS.schema)

    table.append(ROWS)
    first_snapshot = table.current_snapshot().snapshot_id
    table.append(ROWS)

    print("rows now:                ", table.scan().to_arrow().num_rows)
    print("rows at the 1st snapshot:", table.scan(snapshot_id=first_snapshot).to_arrow().num_rows)
    print("snapshots (versions):    ", len(table.snapshots()))
    print(f"\nfiles in s3://{WAREHOUSE_BUCKET}/ for this table:")
    for key in S3Landing(bucket=WAREHOUSE_BUCKET).list_keys("sandbox/hello/"):
        print("  ", key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
