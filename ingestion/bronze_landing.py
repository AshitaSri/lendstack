"""Load the API downloads (FRED, CFPB) from the landing zone into bronze.

Run:  make bronze-landing          (loads every landing file not yet in bronze)

File-based incremental load: each landing file is loaded exactly once.
- Every bronze row has `_file` (the landing file it came from) and `_fetched_at` (when it was
  downloaded). The list of `_file` values already in bronze is the bookmark.
- Each run lists the landing files, keeps only the ones bronze hasn't seen, and loads those.
- Re-loading a file replaces that file's rows (safe to re-run).

Downloads overlap (each run re-fetches a 30-day look-back), so the same FRED date or CFPB
complaint can appear in several files. Bronze keeps every copy, as received. Picking the newest
value per date or complaint is silver's job.
"""

import json
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import pyarrow as pa
from pyiceberg.catalog import Catalog
from pyiceberg.expressions import EqualTo

from ingestion.bronze_postgres import get_or_create
from ingestion.catalog import get_catalog
from ingestion.landing import S3Landing

BOOKKEEPING = [
    ("_file", pa.string()),
    ("_fetched_at", pa.timestamp("us", tz="UTC")),
    ("_load_date", pa.date32()),
    ("_source", pa.string()),
]


@dataclass(frozen=True)
class LandingSource:
    table: str  # bronze.<table>
    prefix: str  # landing files under this folder
    schema: pa.Schema
    to_rows: Callable[[str, dict], list[dict]]  # (file key, file content) -> bronze rows


# ---------- FRED: one row per observation, raw text values ----------


def fred_rows(key: str, data: dict) -> list[dict]:
    series_id = key.split("/")[1]  # fred/<series>/fetched=...json
    return [
        {
            "series_id": series_id,
            "date": obs["date"],
            "value": obs["value"],  # raw text: "." means missing, kept as is
            "realtime_start": obs.get("realtime_start"),
            "realtime_end": obs.get("realtime_end"),
        }
        for obs in data["observations"]
    ]


FRED = LandingSource(
    table="fred_observations",
    prefix="fred/",
    schema=pa.schema(
        [
            ("series_id", pa.string()),
            ("date", pa.string()),
            ("value", pa.string()),
            ("realtime_start", pa.string()),
            ("realtime_end", pa.string()),
            *BOOKKEEPING,
        ]
    ),
    to_rows=fred_rows,
)


# ---------- CFPB: key columns + the whole complaint as JSON ----------


def cfpb_rows(key: str, data: dict) -> list[dict]:
    return [
        {
            "complaint_id": str(c["complaint_id"]),
            "product": c.get("product"),
            "date_received": c.get("date_received"),
            "payload": json.dumps(c, sort_keys=True),
        }
        for c in data["complaints"]
    ]


CFPB = LandingSource(
    table="cfpb_complaints",
    prefix="cfpb/",
    schema=pa.schema(
        [
            ("complaint_id", pa.string()),
            ("product", pa.string()),
            ("date_received", pa.string()),
            ("payload", pa.string()),
            *BOOKKEEPING,
        ]
    ),
    to_rows=cfpb_rows,
)

SOURCES = [FRED, CFPB]


# ---------- which files, and loading one file ----------


def fetched_at(key: str) -> datetime:
    """fred/X/fetched=2026-12-02T06-57-57Z.json -> 2026-12-02 06:57:57 UTC"""
    stamp = key.rsplit("fetched=", 1)[1].removesuffix(".json")
    return datetime.strptime(stamp, "%Y-%m-%dT%H-%M-%SZ").replace(tzinfo=UTC)


def data_files(landing, source: LandingSource) -> list[str]:
    """All downloaded data files of a source (not the bookmark files like _state.json)."""
    return [k for k in landing.list_keys(source.prefix) if "fetched=" in k]


def loaded_files(table) -> set[str]:
    return set(table.scan(selected_fields=("_file",)).to_arrow().column("_file").to_pylist())


def new_files(all_files: list[str], already_loaded: set[str]) -> list[str]:
    """The landing files bronze hasn't loaded yet, in their original (sorted) order."""
    return [file for file in all_files if file not in already_loaded]


def load_file(landing, table, source: LandingSource, key: str) -> int:
    """Replace this file's rows in bronze. Returns the number of rows."""
    when = fetched_at(key)
    rows = source.to_rows(key, landing.get_json(key))
    for row in rows:
        row |= {"_file": key, "_fetched_at": when, "_load_date": when.date()}
        row["_source"] = f"landing/{source.prefix.rstrip('/')}"
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "Delete operation did not match any records")
        table.overwrite(
            pa.Table.from_pylist(rows, schema=source.schema), overwrite_filter=EqualTo("_file", key)
        )
    return len(rows)


def load_new_files(landing, catalog: Catalog, source: LandingSource) -> dict:
    """Load every landing file of `source` that bronze hasn't seen. Returns counts."""
    table = get_or_create(catalog, source.table, source.schema)
    todo = new_files(data_files(landing, source), loaded_files(table))
    rows = sum(load_file(landing, table, source, key) for key in todo)
    return {"files": len(todo), "rows": rows}


def main() -> int:
    landing, catalog = S3Landing(), get_catalog()
    for source in SOURCES:
        result = load_new_files(landing, catalog, source)
        print(f"bronze.{source.table:<18} {result['files']:>3} new files, {result['rows']:>6} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
