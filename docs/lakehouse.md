# The lakehouse — one place for all the data, as tables

Today the data lives in five places (Postgres, MongoDB, processor CSVs, raw FRED and CFPB files).
The lakehouse puts all of it in **one cheap storage area, as files, that can be queried like
database tables**.

Think of a **library**: the books (data files) sit on cheap shelves (RustFS / S3), and a
**catalog** at the front desk says which books make up each table.

## Layers: data gets cleaner as it moves along

| Layer | What's in it | Example | When |
|---|---|---|---|
| Landing | raw files, exactly as received | FRED's JSON answers | Week 3 ✅ |
| **Bronze** | the same raw data, as **tables**, nothing cleaned yet | `bronze.payments`, duplicates included | **Week 4** |
| Silver | cleaned: duplicates removed, types fixed, PII masked | one row per payment | Phase 2 |
| Gold | business-ready answers | delinquency rate by month | Phase 2 |

Bronze keeps the mess on purpose: if silver's cleaning has a bug, rebuild silver from bronze.

## Iceberg: a folder of files that behaves like a table

[Apache Iceberg](https://iceberg.apache.org/) is a set of rules for storing a table as files,
plus metadata files that list which data files belong to the table **right now**. That gives:

- **Safe changes:** a write either fully happens or not at all.
- **Time travel:** read the table as it was at an earlier version (a *snapshot*).
- **Replace part of a table safely**, e.g. just one day: the key to re-running a day.

`make hello-iceberg` shows it (needs `make up s="postgres rustfs"`): it writes 3 rows twice,
then reads **6 rows now** and **3 rows at the first snapshot**. These are the files it creates:

```
lakehouse/sandbox/hello/data/00000-0-0488….parquet           ← the rows (Parquet = columnar file)
lakehouse/sandbox/hello/data/00000-0-6744….parquet           ← second write: a NEW file
lakehouse/sandbox/hello/metadata/00000-….metadata.json       ← version 0: empty table
lakehouse/sandbox/hello/metadata/00001-….metadata.json       ← version 1: after write 1
lakehouse/sandbox/hello/metadata/00002-….metadata.json       ← version 2: after write 2 (current)
lakehouse/sandbox/hello/metadata/snap-….avro, …-m0.avro      ← lists of which data files each version uses
```

Old files are never changed: a write adds new files plus a new metadata file. That's why
time travel works, and why readers never see a half-written table.

## The catalog: the front desk

The catalog stores, for each table, **where its current metadata file is**. Ours is a tiny
Postgres database, `iceberg_catalog` ([ADR 0005](adr/0005-iceberg-catalog-in-postgres-with-pyiceberg.md)):

```
 table_namespace | table_name | metadata_location
 sandbox         | hello      | s3://lakehouse/sandbox/hello/metadata/00002-….metadata.json
```

A write = add files, then move that one pointer. Moving one row in a database is atomic, so
the whole table change is atomic.
