"""Lakehouse clean-up: drop table versions older than N days, then delete files nothing uses.

Every load into an Iceberg table writes new files and a new version (snapshot); old files are
never edited or removed. So without clean-up, storage and metadata grow forever. This job:

1. keeps the versions from the last `keep` (default 7 days) plus the current version,
   and removes all older versions from the table's history (snapshot expiry);
2. follows every kept version to the files it uses: its metadata.json, its file lists (Avro),
   its data files (Parquet). That is the KEEP LIST;
3. lists every object in the table's folder and deletes the ones that are not on the keep list
   (orphan files), but only if they are older than a safety margin (default 1 day): a load that is
   running right now has uploaded files it has not added to the table yet.

Only the lakehouse (bronze for now) is cleaned. The landing zone is our raw backup and is never
touched. The current data of every table stays exactly the same; only "undo" further back than
`keep` is lost. See ADR 0006.

Run: make lakehouse-cleanup (dry=1 to only report what would be deleted)
"""

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

from pyiceberg.catalog import Catalog
from pyiceberg.table import Table

from ingestion.landing import S3Landing

KEEP_VERSIONS = timedelta(days=7)
SAFETY_MARGIN = timedelta(days=1)


@dataclass(frozen=True)
class StoredFile:
    path: str  # s3://bucket/key
    size: int  # bytes
    last_modified: datetime


@dataclass(frozen=True)
class CleanupResult:
    table: str
    versions_before: int
    versions_after: int
    files_deleted: int
    bytes_freed: int
    dry_run: bool


def normalize(uri: str) -> str:
    """One spelling for every path, so paths from metadata and from S3 listings compare equal."""
    parts = urlparse(uri)
    return f"s3://{parts.netloc}/{parts.path.lstrip('/')}"


def to_millis(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def kept_versions(table: Table, cutoff: datetime) -> list:
    """Versions younger than `cutoff`, plus the protected ones (the current version)."""
    protected = {ref.snapshot_id for ref in table.metadata.refs.values()}
    return [
        snapshot
        for snapshot in table.metadata.snapshots
        if snapshot.timestamp_ms >= to_millis(cutoff) or snapshot.snapshot_id in protected
    ]


def files_in_use(table: Table, versions: list, cutoff: datetime) -> set[str]:
    """The KEEP LIST: every file a kept version needs, found by following the pointers."""
    keep = {normalize(table.metadata_location)}
    for entry in table.metadata.metadata_log:  # earlier metadata.json files, i.e. old versions
        if entry.timestamp_ms >= to_millis(cutoff):
            keep.add(normalize(entry.metadata_file))
    for snapshot in versions:
        keep.add(normalize(snapshot.manifest_list))
        for manifest in snapshot.manifests(table.io):
            keep.add(normalize(manifest.manifest_path))
            for entry in manifest.fetch_manifest_entry(table.io, discard_deleted=True):
                keep.add(normalize(entry.data_file.file_path))
    return keep


def list_stored_files(s3, location: str) -> list[StoredFile]:
    """Every object in the table's folder (skipping empty 'folder marker' objects)."""
    parts = urlparse(location)
    bucket, prefix = parts.netloc, parts.path.strip("/") + "/"
    stored = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            if not obj["Key"].endswith("/"):
                path = f"s3://{bucket}/{obj['Key']}"
                stored.append(StoredFile(path, obj["Size"], obj["LastModified"]))
    return stored


def find_orphans(
    stored: list[StoredFile], keep: set[str], safety_cutoff: datetime
) -> list[StoredFile]:
    """The files to delete: in the folder, but not needed by any kept version."""
    # Both must be true: no kept version uses it, AND it is older than the safety margin
    # (a load running right now has uploaded files it has not added to the table yet).
    return [file for file in stored if file.path not in keep and file.last_modified < safety_cutoff]


def delete_files(s3, files: list[StoredFile]) -> None:
    for start in range(0, len(files), 1000):  # S3 deletes at most 1,000 objects per request
        batch = [urlparse(f.path) for f in files[start : start + 1000]]
        response = s3.delete_objects(
            Bucket=batch[0].netloc,
            Delete={"Objects": [{"Key": p.path.lstrip("/")} for p in batch], "Quiet": True},
        )
        if response.get("Errors"):
            raise RuntimeError(f"could not delete {len(response['Errors'])} files")


def clean_table(
    table: Table,
    name: str,
    s3,
    now: datetime,
    keep: timedelta = KEEP_VERSIONS,
    safety: timedelta = SAFETY_MARGIN,
    dry_run: bool = False,
) -> CleanupResult:
    cutoff = now - keep
    versions_before = len(table.metadata.snapshots)
    kept_ids = {s.snapshot_id for s in kept_versions(table, cutoff)}
    expired = [s.snapshot_id for s in table.metadata.snapshots if s.snapshot_id not in kept_ids]

    if expired and not dry_run:
        table.maintenance.expire_snapshots().by_ids(expired).commit()  # writes a new metadata.json
    kept = kept_versions(table, cutoff)

    orphans = find_orphans(
        list_stored_files(s3, table.location()), files_in_use(table, kept, cutoff), now - safety
    )
    if orphans and not dry_run:
        delete_files(s3, orphans)

    return CleanupResult(
        table=name,
        versions_before=versions_before,
        versions_after=len(kept),
        files_deleted=len(orphans),
        bytes_freed=sum(f.size for f in orphans),
        dry_run=dry_run,
    )


def clean_namespace(
    catalog: Catalog,
    s3,
    namespace: str = "bronze",
    now: datetime | None = None,
    keep: timedelta = KEEP_VERSIONS,
    safety: timedelta = SAFETY_MARGIN,
    dry_run: bool = False,
) -> list[CleanupResult]:
    now = now or datetime.now(UTC)
    results = []
    for _, name in sorted(catalog.list_tables(namespace)):
        table = catalog.load_table(f"{namespace}.{name}")
        results.append(clean_table(table, name, s3, now, keep, safety, dry_run))
    return results


def report(results: list[CleanupResult]) -> str:
    verb = "would delete" if results and results[0].dry_run else "deleted"
    lines = [f"{'table':24} {'versions':>16} {'files ' + verb:>20} {'MB':>7}"]
    for r in results:
        versions = f"{r.versions_before} -> {r.versions_after}"
        mb = r.bytes_freed / 1e6
        lines.append(f"{r.table:24} {versions:>16} {r.files_deleted:>20} {mb:>7.1f}")
    total_files = sum(r.files_deleted for r in results)
    total_mb = sum(r.bytes_freed for r in results) / 1e6
    lines.append(f"{'TOTAL':24} {'':>16} {total_files:>20} {total_mb:>7.1f}")
    return "\n".join(lines)


def main() -> None:
    from ingestion.catalog import WAREHOUSE_BUCKET, get_catalog

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="only report, delete nothing")
    parser.add_argument("--keep-days", type=float, default=KEEP_VERSIONS.days)
    parser.add_argument("--safety-hours", type=float, default=SAFETY_MARGIN.total_seconds() / 3600)
    args = parser.parse_args()

    results = clean_namespace(
        get_catalog(),
        S3Landing(bucket=WAREHOUSE_BUCKET).s3,
        keep=timedelta(days=args.keep_days),
        safety=timedelta(hours=args.safety_hours),
        dry_run=args.dry_run,
    )
    print(report(results))


if __name__ == "__main__":
    main()
