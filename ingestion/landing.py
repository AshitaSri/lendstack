"""The landing zone: raw data exactly as it arrived, stored as files in S3 (RustFS locally).

Bucket `landing`. Nothing is cleaned or changed here; that happens later (bronze, silver).
Keeping the raw answer means we can always rebuild everything downstream from it.

Two implementations with the same two methods (put_json / get_json):
- S3Landing: the real one, talks to RustFS (later AWS S3) with boto3
- MemoryLanding: a pretend one for tests, just a Python dict
"""

import json
import os

import boto3
from botocore.exceptions import ClientError

BUCKET = "landing"


class S3Landing:
    def __init__(self, bucket: str = BUCKET, client=None):
        self.bucket = bucket
        self.s3 = client or boto3.client(
            "s3",
            endpoint_url=os.environ.get("S3_ENDPOINT", "http://localhost:9000"),
            aws_access_key_id=os.environ["RUSTFS_ACCESS_KEY"],
            aws_secret_access_key=os.environ["RUSTFS_SECRET_KEY"],
            region_name="us-east-1",
        )
        self._ensure_bucket()

    def _ensure_bucket(self) -> None:
        try:
            self.s3.head_bucket(Bucket=self.bucket)
        except ClientError:
            self.s3.create_bucket(Bucket=self.bucket)

    def put_json(self, key: str, data: dict) -> None:
        body = json.dumps(data, indent=1, sort_keys=True).encode()
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=body, ContentType="application/json")

    def get_json(self, key: str) -> dict | None:
        try:
            response = self.s3.get_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None
            raise
        return json.loads(response["Body"].read())

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream"):
        """Store a file exactly as received (e.g. a CSV from the payment processor)."""
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def get_bytes(self, key: str) -> bytes | None:
        try:
            return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None
            raise

    def list_keys(self, prefix: str = "") -> list[str]:
        pages = self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix)
        return sorted(obj["Key"] for page in pages for obj in page.get("Contents", []))


class MemoryLanding:
    """A pretend landing zone for tests: same methods, kept in a dict."""

    def __init__(self):
        self.files: dict[str, dict] = {}

    def put_json(self, key: str, data: dict) -> None:
        self.files[key] = json.loads(json.dumps(data))  # store a copy, like a real file

    def get_json(self, key: str) -> dict | None:
        return self.files.get(key)

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream"):
        self.files[key] = bytes(data)

    def get_bytes(self, key: str) -> bytes | None:
        return self.files.get(key)

    def list_keys(self, prefix: str = "") -> list[str]:
        return sorted(k for k in self.files if k.startswith(prefix))
